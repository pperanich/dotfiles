package api_test

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/api"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/forge"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/peercred"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/store"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/web"
)

type fakeForge struct {
	name           string
	mu             sync.Mutex
	minted         int
	failNextMint   atomic.Bool
	failNextRevoke atomic.Bool
	revoked        []string
	mintDelay      time.Duration
}

func (f *fakeForge) Name() string { return f.name }

func (f *fakeForge) Mint(_ context.Context, reqID, _ string, _ map[string]string, ttl time.Duration) (forge.MintedToken, error) {
	if f.mintDelay > 0 {
		time.Sleep(f.mintDelay)
	}
	if f.failNextMint.Swap(false) {
		return forge.MintedToken{}, errors.New("upstream mint failure")
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	f.minted++
	tok := "secret_tok_" + reqID
	return forge.MintedToken{
		Token:        tok,
		Username:     "x-access-token",
		ExpiresAt:    time.Now().UTC().Add(ttl),
		RevokeHandle: "handle-" + reqID,
	}, nil
}

func (f *fakeForge) Revoke(_ context.Context, handle string) error {
	if f.failNextRevoke.Swap(false) {
		return errors.New("transient upstream error")
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	f.revoked = append(f.revoked, handle)
	return nil
}

func unixClient(sock string) *http.Client {
	return &http.Client{
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				return (&net.Dialer{}).DialContext(ctx, "unix", sock)
			},
		},
	}
}

func shortSockDir(t *testing.T) string {
	t.Helper()
	// Avoid t.TempDir() embedding long test names past macOS's 104-byte sun_path limit in Nix sandboxes.
	dir, err := os.MkdirTemp("", "gtb")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	return dir
}

func newTestFixture(t *testing.T) (*config.Config, *store.Store, *fakeForge, *web.Server) {
	t.Helper()
	dir := t.TempDir()
	sockDir := shortSockDir(t)
	csrfPath := filepath.Join(dir, "csrf")
	if err := os.WriteFile(csrfPath, []byte("0123456789abcdef0123456789abcdef"), 0o600); err != nil {
		t.Fatal(err)
	}
	myUID := uint32(os.Getuid())
	if myUID == 0 {
		myUID = 502
	}
	cfg := &config.Config{
		RequestSocket:  filepath.Join(sockDir, "r.s"),
		AdminSocket:    filepath.Join(sockDir, "a.s"),
		WebSocket:      filepath.Join(sockDir, "w.s"),
		WebAllowedUIDs: []uint32{0},
		PublicURL:      "https://git-broker.example.test",
		StateDir:       filepath.Join(dir, "state"),
		RequesterUID:   myUID,
		AdminUIDs:      []uint32{myUID},
		CSRFSecretFile: csrfPath,
		DefaultTTLSec:  600,
		MaxTTLSec:      1800,
		GitHub: &config.GitHubConfig{
			Enabled:        true,
			AppID:          "1",
			InstallationID: 1,
			PrivateKeyFile: "/dev/null",
			AllowedRepos:   []string{"pperanich/feed-me"},
			AllowedPermissions: map[string][]string{
				"contents":      {"read", "write"},
				"pull_requests": {"read", "write"},
			},
		},
	}
	if err := cfg.NormalizeAndValidate(); err != nil {
		t.Fatalf("normalize config: %v", err)
	}
	gh := &fakeForge{name: "github"}
	st, err := store.New(cfg, forge.NewRegistry(gh))
	if err != nil {
		t.Fatalf("store.New: %v", err)
	}
	ws, err := web.New(cfg, st)
	if err != nil {
		t.Fatalf("web.New: %v", err)
	}
	return cfg, st, gh, ws
}

func TestBrokerPolicyChunkedBodyRedemptionAndReaperRetry(t *testing.T) {
	cfg, st, gh, _ := newTestFixture(t)

	reqLn, err := net.Listen("unix", cfg.RequestSocket)
	if err != nil {
		t.Fatal(err)
	}
	defer reqLn.Close()
	reqSrv := &http.Server{ConnContext: peercred.ConnContext, Handler: api.NewRequesterHandler(cfg, st)}
	defer reqSrv.Close()
	go func() { _ = reqSrv.Serve(peercred.WrapListener(reqLn)) }()

	admLn, err := net.Listen("unix", cfg.AdminSocket)
	if err != nil {
		t.Fatal(err)
	}
	defer admLn.Close()
	admSrv := &http.Server{ConnContext: peercred.ConnContext, Handler: api.NewAdminHandler(cfg, st)}
	defer admSrv.Close()
	go func() { _ = admSrv.Serve(peercred.WrapListener(admLn)) }()

	reqClient := unixClient(cfg.RequestSocket)
	admClient := unixClient(cfg.AdminSocket)

	// 1. Policy ceiling rejects non-allowlisted repo, traversal, and disallowed permission.
	for _, payload := range []string{
		`{"forge":"github","repo":"pperanich/other","permissions":{"contents":"write"},"reason":"nope"}`,
		`{"forge":"github","repo":"../feed-me","permissions":{"contents":"write"},"reason":"nope"}`,
		`{"forge":"github","repo":"pperanich/feed-me","permissions":{"administration":"write"},"reason":"nope"}`,
	} {
		resp, err := reqClient.Post("http://unix/v1/requests", "application/json", strings.NewReader(payload))
		if err != nil {
			t.Fatal(err)
		}
		_ = resp.Body.Close()
		if resp.StatusCode != http.StatusBadRequest {
			t.Fatalf("expected 400 for %s, got %d", payload, resp.StatusCode)
		}
	}

	// 2. Create request with contents:read + pull_requests:write.
	goodBody := `{"forge":"github","repo":"pperanich/feed-me","permissions":{"contents":"read","pull_requests":"write"},"ttl_seconds":900,"reason":"Open PR"}`
	resp, err := reqClient.Post("http://unix/v1/requests", "application/json", strings.NewReader(goodBody))
	if err != nil {
		t.Fatal(err)
	}
	var created struct {
		Request store.Request `json:"request"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&created); err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	id := created.Request.ID

	// 3. Reject widening (read->write, unrequested perm, TTL>requested, explicit empty perms).
	for _, badApprove := range []string{
		`{"permissions":{"contents":"write"}}`,
		`{"permissions":{"issues":"read"}}`,
		`{"permissions":{"contents":"read"},"ttl_seconds":1200}`,
		`{"permissions":{}}`,
	} {
		resp, err = admClient.Post("http://unix/v1/requests/"+id+"/approve", "application/json", strings.NewReader(badApprove))
		if err != nil {
			t.Fatal(err)
		}
		_ = resp.Body.Close()
		if resp.StatusCode != http.StatusBadRequest {
			t.Fatalf("expected 400 for %s, got %d", badApprove, resp.StatusCode)
		}
	}

	// 4. Chunked HTTP body (ContentLength == -1) MUST apply narrowed permissions & TTL, never fail open!
	pr, pw := io.Pipe()
	go func() {
		_, _ = pw.Write([]byte(`{"permissions":{"contents":"read"},"ttl_seconds":300,"note":"chunked narrow"}`))
		_ = pw.Close()
	}()
	chunkedReq, err := http.NewRequest(http.MethodPost, "http://unix/v1/requests/"+id+"/approve", pr)
	if err != nil {
		t.Fatal(err)
	}
	chunkedReq.Header.Set("Content-Type", "application/json")
	resp, err = admClient.Do(chunkedReq)
	if err != nil {
		t.Fatal(err)
	}
	var approved struct {
		Request store.Request `json:"request"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&approved); err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 on chunked narrow approve, got %d", resp.StatusCode)
	}
	if approved.Request.ApprovedTTLSec != 300 || len(approved.Request.ApprovedPermissions) != 1 || approved.Request.ApprovedPermissions["contents"] != "read" {
		t.Fatalf("chunked approval failed open: %+v", approved.Request)
	}

	// 5. Token is never written to requests.json or audit.jsonl on disk.
	for _, name := range []string{"requests.json", "audit.jsonl"} {
		data, err := os.ReadFile(filepath.Join(cfg.StateDir, name))
		if err != nil {
			t.Fatalf("read %s: %v", name, err)
		}
		if bytes.Contains(data, []byte("secret_tok_")) {
			t.Fatalf("plaintext token leaked into %s", name)
		}
	}

	// 6. First redeem returns token; second redeem returns empty string.
	resp, err = reqClient.Get("http://unix/v1/requests/" + id + "?redeem=1")
	if err != nil {
		t.Fatal(err)
	}
	var first store.RedeemResult
	_ = json.NewDecoder(resp.Body).Decode(&first)
	_ = resp.Body.Close()
	if first.Token != "secret_tok_"+id {
		t.Fatalf("expected minted token on first redeem, got %q", first.Token)
	}

	resp, err = reqClient.Get("http://unix/v1/requests/" + id + "?redeem=1")
	if err != nil {
		t.Fatal(err)
	}
	var second store.RedeemResult
	_ = json.NewDecoder(resp.Body).Decode(&second)
	_ = resp.Body.Close()
	if second.Token != "" || !second.Request.TokenRedeemed {
		t.Fatalf("expected empty token on second redeem, got %+v", second)
	}

	// 7. ReapExpired retries failed upstream Revoke without dropping the handle.
	gh.failNextRevoke.Store(true)
	st.SetNowForTest(func() time.Time { return time.Now().UTC().Add(10 * time.Minute) })
	st.ReapExpired(context.Background())
	if st.PendingRevokeCount() != 1 {
		t.Fatalf("expected handle retained in pendingRevokes after transient error, got %d", st.PendingRevokeCount())
	}
	st.ReapExpired(context.Background())
	if st.PendingRevokeCount() != 0 {
		t.Fatalf("expected retry to succeed and clear pendingRevokes, got %d", st.PendingRevokeCount())
	}
	if len(gh.revoked) != 1 || gh.revoked[0] != "handle-"+id {
		t.Fatalf("expected upstream revoke handle-%s, got %#v", id, gh.revoked)
	}
}

func TestWebSecurityBoundaries(t *testing.T) {
	cfg, st, _, ws := newTestFixture(t)
	handler := ws.Handler()

	req, err := st.Create("github", "pperanich/feed-me", map[string]string{"contents": "write"}, 600, "Push", "", cfg.RequesterUID)
	if err != nil {
		t.Fatal(err)
	}

	// 1. Requester UID (hermes) is FORBIDDEN on web.sock (prevents self-approval!).
	rec := httptest.NewRecorder()
	httpReq := httptest.NewRequest(http.MethodGet, "/requests/"+req.ID, nil)
	httpReq = httpReq.WithContext(peercred.WithUIDForTest(httpReq.Context(), cfg.RequesterUID))
	handler.ServeHTTP(rec, httpReq)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for requester UID on web UI, got %d", rec.Code)
	}

	// 2. Allowed Caddy UID (0) can GET page, and arbitrary ?msg= does NOT render as banner.
	rec = httptest.NewRecorder()
	httpReq = httptest.NewRequest(http.MethodGet, "/requests/"+req.ID+"?msg=SPOOFED_BANNER", nil)
	httpReq = httpReq.WithContext(peercred.WithUIDForTest(httpReq.Context(), 0))
	handler.ServeHTTP(rec, httpReq)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 for allowed UID 0, got %d", rec.Code)
	}
	if strings.Contains(rec.Body.String(), "SPOOFED_BANNER") {
		t.Fatal("arbitrary ?msg= query parameter spoofed a banner")
	}

	// Extract CSRF token for approve from rendered HTML.
	re := regexp.MustCompile(`name="csrf" value="([0-9a-f]+)"`)
	m := re.FindStringSubmatch(rec.Body.String())
	if len(m) < 2 {
		t.Fatal("could not find csrf token in rendered form")
	}
	csrf := m[1]

	// 3. Query-string CSRF is rejected.
	rec = httptest.NewRecorder()
	httpReq = httptest.NewRequest(http.MethodPost, "/requests/"+req.ID+"/approve?csrf="+csrf,
		strings.NewReader(url.Values{"perm_contents": {"read"}, "ttl_seconds": {"300"}}.Encode()))
	httpReq.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	httpReq = httpReq.WithContext(peercred.WithUIDForTest(httpReq.Context(), 0))
	handler.ServeHTTP(rec, httpReq)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for query-string CSRF, got %d", rec.Code)
	}

	// 4. Cross-site Sec-Fetch-Site and foreign Origin are rejected.
	for _, hdr := range [][2]string{
		{"Sec-Fetch-Site", "cross-site"},
		{"Origin", "https://evil.example.test"},
	} {
		rec = httptest.NewRecorder()
		form := url.Values{"csrf": {csrf}, "perm_contents": {"read"}, "ttl_seconds": {"300"}}
		httpReq = httptest.NewRequest(http.MethodPost, "/requests/"+req.ID+"/approve", strings.NewReader(form.Encode()))
		httpReq.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		httpReq.Header.Set(hdr[0], hdr[1])
		httpReq = httpReq.WithContext(peercred.WithUIDForTest(httpReq.Context(), 0))
		handler.ServeHTTP(rec, httpReq)
		if rec.Code != http.StatusForbidden {
			t.Fatalf("expected 403 for %s: %s, got %d", hdr[0], hdr[1], rec.Code)
		}
	}

	// 5. Setting all permissions to omit ("none") MUST fail closed (400), NOT mint full permissions!
	rec = httptest.NewRecorder()
	form := url.Values{"csrf": {csrf}, "perm_contents": {"none"}, "ttl_seconds": {"300"}}
	httpReq = httptest.NewRequest(http.MethodPost, "/requests/"+req.ID+"/approve", strings.NewReader(form.Encode()))
	httpReq.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	httpReq.Header.Set("Origin", cfg.PublicURL)
	httpReq.Header.Set("Sec-Fetch-Site", "same-origin")
	httpReq = httpReq.WithContext(peercred.WithUIDForTest(httpReq.Context(), 0))
	handler.ServeHTTP(rec, httpReq)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 when all permissions omitted, got %d", rec.Code)
	}
	stillPending, _ := st.Get(req.ID)
	if stillPending.Status != store.StatusPending {
		t.Fatalf("omitting all permissions failed open: status is %s", stillPending.Status)
	}

	// 6. Invalid ttl_seconds fails closed (400).
	rec = httptest.NewRecorder()
	form = url.Values{"csrf": {csrf}, "perm_contents": {"read"}, "ttl_seconds": {"not-a-number"}}
	httpReq = httptest.NewRequest(http.MethodPost, "/requests/"+req.ID+"/approve", strings.NewReader(form.Encode()))
	httpReq.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	httpReq = httpReq.WithContext(peercred.WithUIDForTest(httpReq.Context(), 0))
	handler.ServeHTTP(rec, httpReq)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for invalid ttl_seconds, got %d", rec.Code)
	}
}

func TestStoreConcurrencyWaitersCapsAndShutdownRevoke(t *testing.T) {
	cfg, st, gh, _ := newTestFixture(t)
	gh.mintDelay = 25 * time.Millisecond

	req, err := st.Create("github", "pperanich/feed-me", map[string]string{"contents": "write"}, 600, "Race", "", cfg.RequesterUID)
	if err != nil {
		t.Fatal(err)
	}

	// 1. Multiple WaitAndRedeem timeouts keep O(1) waiter channel.
	for range 10 {
		_, _ = st.WaitAndRedeem(context.Background(), req.ID, time.Millisecond, true)
	}
	if st.WaiterCount(req.ID) != 1 {
		t.Fatalf("expected O(1) waiter channel, got %d", st.WaiterCount(req.ID))
	}

	// 2. Concurrent Approve calls mint at most once.
	var wg sync.WaitGroup
	var okCount atomic.Int32
	for range 5 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, err := st.Approve(context.Background(), req.ID, map[string]string{"contents": "read"}, 300, "", "op"); err == nil {
				okCount.Add(1)
			}
		}()
	}
	wg.Wait()
	if okCount.Load() != 1 || gh.minted != 1 {
		t.Fatalf("expected exactly 1 approval/mint, got approvals=%d mints=%d", okCount.Load(), gh.minted)
	}

	// 3. Expired token cannot be redeemed before reaper runs.
	st.SetNowForTest(func() time.Time { return time.Now().UTC().Add(10 * time.Minute) })
	res, err := st.WaitAndRedeem(context.Background(), req.ID, 0, true)
	if err != nil {
		t.Fatal(err)
	}
	if res.Token != "" {
		t.Fatalf("expired token should not be redeemable, got %q", res.Token)
	}

	// 4. Explicit Revoke marks StatusRevoked immediately even if upstream fails and queues retry.
	st.SetNowForTest(time.Now)
	reqRev, err := st.Create("github", "pperanich/feed-me", map[string]string{"contents": "write"}, 600, "ExplicitRevoke", "", cfg.RequesterUID)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := st.Approve(context.Background(), reqRev.ID, nil, 600, "", "op"); err != nil {
		t.Fatal(err)
	}
	gh.failNextRevoke.Store(true)
	if _, err := st.Revoke(context.Background(), reqRev.ID, "op"); err == nil {
		t.Fatal("expected error when upstream revoke fails transiently")
	}
	revState, _ := st.Get(reqRev.ID)
	if revState.Status != store.StatusRevoked || st.PendingRevokeCount() != 1 {
		t.Fatalf("expected immediate StatusRevoked + queued retry, got status=%s pending=%d", revState.Status, st.PendingRevokeCount())
	}
	st.ReapExpired(context.Background())
	if st.PendingRevokeCount() != 0 {
		t.Fatalf("expected queued explicit revoke to clear on retry, got %d", st.PendingRevokeCount())
	}

	// 5. RevokeAllActive revokes active leases on graceful shutdown and CloseAllWaiters unblocks long-polls.
	req2, err := st.Create("github", "pperanich/feed-me", map[string]string{"contents": "write"}, 600, "Shutdown", "", cfg.RequesterUID)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := st.Approve(context.Background(), req2.ID, nil, 600, "", "op"); err != nil {
		t.Fatal(err)
	}
	st.CloseAllWaiters()
	st.RevokeAllActive(context.Background())
	after, _ := st.Get(req2.ID)
	if after.Status != store.StatusRevoked {
		t.Fatalf("expected revoked after RevokeAllActive, got %s", after.Status)
	}

	// 6. Non-loopback gitea.proxy_listen is rejected by config validation.
	badCfg := *cfg
	badCfg.Gitea = &config.GiteaConfig{
		Enabled:         true,
		BaseURL:         "https://gitea.example.test",
		ProxyListen:     "0.0.0.0:9486",
		BotUsername:     "hermes-bot",
		BotPasswordFile: "/dev/null",
		AllowedRepos:    []string{"pperanich/feed-me"},
	}
	if err := badCfg.NormalizeAndValidate(); err == nil {
		t.Fatal("expected non-loopback proxy_listen to be rejected")
	}

	// 7. Pending request cap (16) blocks flooding.
	for i := range 16 {
		if _, err := st.Create("github", "pperanich/feed-me", map[string]string{"contents": "read"}, 600, "Flood", "", cfg.RequesterUID); err != nil {
			t.Fatalf("unexpected error on request %d: %v", i+1, err)
		}
	}
	if _, err := st.Create("github", "pperanich/feed-me", map[string]string{"contents": "read"}, 600, "Overflow", "", cfg.RequesterUID); !errors.Is(err, store.ErrRateLimited) {
		t.Fatalf("expected ErrRateLimited on 17th pending request, got %v", err)
	}
}

func TestRequesterListAndAutoApproveRead(t *testing.T) {
	cfg, st, gh, _ := newTestFixture(t)
	cfg.GitHub.AutoApproveRead = true

	reqLn, err := net.Listen("unix", cfg.RequestSocket)
	if err != nil {
		t.Fatal(err)
	}
	defer reqLn.Close()
	reqSrv := &http.Server{ConnContext: peercred.ConnContext, Handler: api.NewRequesterHandler(cfg, st)}
	defer reqSrv.Close()
	go func() { _ = reqSrv.Serve(peercred.WrapListener(reqLn)) }()

	reqClient := unixClient(cfg.RequestSocket)

	// Read-only request on allowlisted repo is auto-approved immediately.
	resp, err := reqClient.Post("http://unix/v1/requests", "application/json",
		strings.NewReader(`{"forge":"github","repo":"pperanich/feed-me","permissions":{"contents":"read"},"ttl_seconds":300,"reason":"fetch"}`))
	if err != nil {
		t.Fatal(err)
	}
	if resp.StatusCode != http.StatusCreated {
		t.Fatalf("expected 201 for read-only auto-approve, got %d", resp.StatusCode)
	}
	var readCreated struct {
		Request   store.Request `json:"request"`
		ReviewURL string        `json:"review_url"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&readCreated); err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if readCreated.Request.Status != store.StatusApproved || readCreated.Request.DecidedBy != "policy:auto-approve-read" {
		t.Fatalf("expected auto-approved read lease, got status=%s decided_by=%s", readCreated.Request.Status, readCreated.Request.DecidedBy)
	}

	// Mixed read+write request MUST remain pending human approval.
	resp, err = reqClient.Post("http://unix/v1/requests", "application/json",
		strings.NewReader(`{"forge":"github","repo":"pperanich/feed-me","permissions":{"contents":"read","pull_requests":"write"},"ttl_seconds":300,"reason":"open pr"}`))
	if err != nil {
		t.Fatal(err)
	}
	var writeCreated struct {
		Request   store.Request `json:"request"`
		ReviewURL string        `json:"review_url"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&writeCreated); err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if writeCreated.Request.Status != store.StatusPending {
		t.Fatalf("expected mixed write request to stay pending, got %s", writeCreated.Request.Status)
	}

	// Mint failure during auto-approve rejects cleanly (502) and does not leave a pending request behind.
	gh.failNextMint.Store(true)
	resp, err = reqClient.Post("http://unix/v1/requests", "application/json",
		strings.NewReader(`{"forge":"github","repo":"pperanich/feed-me","permissions":{"contents":"read"},"ttl_seconds":300,"reason":"transient"}`))
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusBadGateway {
		t.Fatalf("expected 502 on auto-approve mint failure, got %d", resp.StatusCode)
	}

	// Seed a request from a different UID to verify GET /v1/requests enforces UID scoping.
	if _, err := st.Create("github", "pperanich/feed-me", map[string]string{"contents": "write"}, 300, "other uid", "", cfg.RequesterUID+99); err != nil {
		t.Fatal(err)
	}

	// GET /v1/requests?status=pending returns only the caller's pending request with review_url and zero secret tokens.
	resp, err = reqClient.Get("http://unix/v1/requests?status=pending&limit=10")
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := io.ReadAll(resp.Body)
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 on GET /v1/requests, got %d: %s", resp.StatusCode, string(raw))
	}
	if strings.Contains(string(raw), "secret_tok_") {
		t.Fatalf("plaintext token leaked in requester list response")
	}
	var listed struct {
		Requests []struct {
			Request   store.Request `json:"request"`
			ReviewURL string        `json:"review_url"`
		} `json:"requests"`
	}
	if err := json.Unmarshal(raw, &listed); err != nil {
		t.Fatal(err)
	}
	if len(listed.Requests) != 1 || listed.Requests[0].Request.ID != writeCreated.Request.ID {
		t.Fatalf("expected only caller pending request %s, got %+v", writeCreated.Request.ID, listed.Requests)
	}
	if listed.Requests[0].ReviewURL != "https://git-broker.example.test/requests/"+writeCreated.Request.ID {
		t.Fatalf("unexpected review_url: %q", listed.Requests[0].ReviewURL)
	}

	// Invalid status/limit fail closed with 400.
	for _, bad := range []string{"?status=bogus", "?limit=0", "?limit=999", "?limit=abc"} {
		resp, err := reqClient.Get("http://unix/v1/requests" + bad)
		if err != nil {
			t.Fatal(err)
		}
		_ = resp.Body.Close()
		if resp.StatusCode != http.StatusBadRequest {
			t.Fatalf("expected 400 for %s, got %d", bad, resp.StatusCode)
		}
	}

	// Redeem the auto-approved read lease once, confirming single-use redemption still holds.
	resp, err = reqClient.Get("http://unix/v1/requests/" + readCreated.Request.ID + "?wait=0s&redeem=1")
	if err != nil {
		t.Fatal(err)
	}
	var redeemed store.RedeemResult
	_ = json.NewDecoder(resp.Body).Decode(&redeemed)
	_ = resp.Body.Close()
	if redeemed.Token == "" {
		t.Fatal("expected token on first redemption of auto-approved read request")
	}
}

func TestGiteaBranchAndPRAutoApprovePolicy(t *testing.T) {
	dir := t.TempDir()
	sockDir := shortSockDir(t)
	csrfPath := filepath.Join(dir, "csrf")
	if err := os.WriteFile(csrfPath, []byte("0123456789abcdef0123456789abcdef"), 0o600); err != nil {
		t.Fatal(err)
	}
	myUID := uint32(os.Getuid())
	if myUID == 0 {
		myUID = 502
	}

	// AutoApproveBranchPush without protected branches must fail config validation.
	invalidCfg := &config.Config{
		RequestSocket:  filepath.Join(sockDir, "bad.s"),
		AdminSocket:    filepath.Join(sockDir, "bada.s"),
		StateDir:       filepath.Join(dir, "badstate"),
		RequesterUID:   myUID,
		AdminUIDs:      []uint32{myUID},
		CSRFSecretFile: csrfPath,
		Gitea: &config.GiteaConfig{
			Enabled:               true,
			BaseURL:               "https://gitea.example.test",
			BotUsername:           "hermes-bot",
			BotPasswordFile:       "/dev/null",
			AllowedRepos:          []string{"pperanich/feed-me"},
			AutoApproveBranchPush: true,
		},
	}
	if err := invalidCfg.NormalizeAndValidate(); err == nil {
		t.Fatal("expected auto_approve_branch_push without protected_branches to fail validation")
	}

	cfg := &config.Config{
		RequestSocket:  filepath.Join(sockDir, "r.s"),
		AdminSocket:    filepath.Join(sockDir, "a.s"),
		PublicURL:      "https://git-broker.example.test",
		StateDir:       filepath.Join(dir, "state"),
		RequesterUID:   myUID,
		AdminUIDs:      []uint32{myUID},
		CSRFSecretFile: csrfPath,
		DefaultTTLSec:  600,
		MaxTTLSec:      1800,
		GitHub: &config.GitHubConfig{
			Enabled:        true,
			AppID:          "1",
			InstallationID: 1,
			PrivateKeyFile: "/dev/null",
			AllowedRepos:   []string{"pperanich/dotfiles"},
			AllowedPermissions: map[string][]string{
				"contents":      {"read", "write"},
				"pull_requests": {"read", "write"},
			},
		},
		Gitea: &config.GiteaConfig{
			Enabled:                 true,
			BaseURL:                 "https://gitea.example.test",
			BotUsername:             "hermes-bot",
			BotPasswordFile:         "/dev/null",
			AllowedRepos:            []string{"pperanich/feed-me"},
			AutoApproveRead:         true,
			ProtectedBranches:       []string{"main", "refs/heads/master"},
			AutoApproveBranchPush:   true,
			AutoApprovePullRequests: true,
			AllowedPermissions: map[string][]string{
				"contents":      {"read", "write"},
				"pull_requests": {"read", "write"},
				"issues":        {"read", "write"},
				"actions":       {"read"},
				"statuses":      {"read"},
			},
		},
	}
	if err := cfg.NormalizeAndValidate(); err != nil {
		t.Fatalf("normalize config: %v", err)
	}

	gh := &fakeForge{name: "github"}
	gt := &fakeForge{name: "gitea"}
	st, err := store.New(cfg, forge.NewRegistry(gh, gt))
	if err != nil {
		t.Fatalf("store.New: %v", err)
	}

	reqLn, err := net.Listen("unix", cfg.RequestSocket)
	if err != nil {
		t.Fatal(err)
	}
	defer reqLn.Close()
	reqSrv := &http.Server{ConnContext: peercred.ConnContext, Handler: api.NewRequesterHandler(cfg, st)}
	defer reqSrv.Close()
	go func() { _ = reqSrv.Serve(peercred.WrapListener(reqLn)) }()

	reqClient := unixClient(cfg.RequestSocket)
	postReq := func(payload string) store.Request {
		t.Helper()
		resp, err := reqClient.Post("http://unix/v1/requests", "application/json", strings.NewReader(payload))
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusCreated {
			raw, _ := io.ReadAll(resp.Body)
			t.Fatalf("expected 201 for %s, got %d: %s", payload, resp.StatusCode, string(raw))
		}
		var out struct {
			Request store.Request `json:"request"`
		}
		if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
			t.Fatal(err)
		}
		return out.Request
	}

	// 1. Read-only CI lease auto-approves under read policy without branch guard.
	ciReq := postReq(`{"forge":"gitea","repo":"pperanich/feed-me","permissions":{"actions":"read","statuses":"read"},"reason":"ci logs"}`)
	if ciReq.Status != store.StatusApproved || ciReq.DecidedBy != "policy:auto-approve-read" || ciReq.BranchGuard {
		t.Fatalf("unexpected ci read decision: %+v", ciReq)
	}

	// 2. Non-main push + PR + CI read auto-approves with BranchGuard + DenyBranchDelete enabled.
	brReq := postReq(`{"forge":"gitea","repo":"pperanich/feed-me","permissions":{"contents":"write","pull_requests":"write","actions":"read"},"branch_hint":"feat/ci-fix","reason":"push and pr"}`)
	if brReq.Status != store.StatusApproved || brReq.DecidedBy != "policy:auto-approve-branch-pr" || !brReq.BranchGuard || !brReq.DenyBranchDelete {
		t.Fatalf("unexpected branch/PR auto-approve decision: %+v", brReq)
	}
	res, err := st.WaitAndRedeem(context.Background(), brReq.ID, 0, true)
	if err != nil || res.Token == "" {
		t.Fatalf("redeem guarded lease: err=%v tok=%q", err, res.Token)
	}
	lease, ok := st.LookupProxyLease(res.Token)
	if !ok || !lease.BranchGuard || !lease.DenyBranchDelete || len(lease.ProtectedRefs) != 2 {
		t.Fatalf("unexpected proxy lease guard metadata: ok=%v lease=%+v", ok, lease)
	}

	// 3. Protected branch hints, tag hints, HEAD, issues:write, and GitHub stay pending.
	for _, payload := range []string{
		`{"forge":"gitea","repo":"pperanich/feed-me","permissions":{"contents":"write"},"branch_hint":"main","reason":"push main"}`,
		`{"forge":"gitea","repo":"pperanich/feed-me","permissions":{"contents":"write"},"branch_hint":"refs/heads/main","reason":"push main ref"}`,
		`{"forge":"gitea","repo":"pperanich/feed-me","permissions":{"contents":"write"},"branch_hint":"MAIN","reason":"push MAIN"}`,
		`{"forge":"gitea","repo":"pperanich/feed-me","permissions":{"contents":"write"},"branch_hint":"master","reason":"push master"}`,
		`{"forge":"gitea","repo":"pperanich/feed-me","permissions":{"contents":"write"},"branch_hint":"refs/tags/v1.0.0","reason":"push tag"}`,
		`{"forge":"gitea","repo":"pperanich/feed-me","permissions":{"contents":"write"},"branch_hint":"HEAD","reason":"push HEAD"}`,
		`{"forge":"gitea","repo":"pperanich/feed-me","permissions":{"issues":"write"},"branch_hint":"feat/x","reason":"comment issue"}`,
		`{"forge":"github","repo":"pperanich/dotfiles","permissions":{"contents":"write"},"branch_hint":"feat/x","reason":"github push"}`,
	} {
		r := postReq(payload)
		if r.Status != store.StatusPending {
			t.Errorf("expected pending for %s, got %s (%s)", payload, r.Status, r.DecidedBy)
		}
	}

	// 4. Principal override auto_approve_write=false keeps Gitea write pending.
	falseVal := false
	p := &config.PrincipalConfig{Enabled: true, AutoApproveWrite: &falseVal}
	if kind := cfg.AutoApprovePolicyForPrincipal("gitea", "pperanich/feed-me", map[string]string{"contents": "write"}, "feat/x", p); kind != config.AutoApproveNone {
		t.Fatalf("expected AutoApproveNone when principal auto_approve_write=false, got %q", kind)
	}

	// 5. Explicit human approval clears BranchGuard so an approved --branch main request can execute.
	mainReq := postReq(`{"forge":"gitea","repo":"pperanich/feed-me","permissions":{"contents":"write"},"branch_hint":"main","reason":"approved main fix"}`)
	approvedMain, err := st.Approve(context.Background(), mainReq.ID, nil, 300, "operator approved", "admin-cli")
	if err != nil {
		t.Fatalf("human approve main: %v", err)
	}
	if approvedMain.BranchGuard {
		t.Fatalf("expected human approval to leave BranchGuard false, got %+v", approvedMain)
	}
	mainRedeem, err := st.WaitAndRedeem(context.Background(), mainReq.ID, 0, true)
	if err != nil || mainRedeem.Token == "" {
		t.Fatalf("redeem main lease: err=%v", err)
	}
	mainLease, ok := st.LookupProxyLease(mainRedeem.Token)
	if !ok || mainLease.BranchGuard {
		t.Fatalf("expected unguarded proxy lease after human approval: ok=%v lease=%+v", ok, mainLease)
	}
}
