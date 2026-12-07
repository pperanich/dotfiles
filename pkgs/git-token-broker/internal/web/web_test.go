package web

import (
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/forge"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/peercred"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/store"
)

func setupWebAuthServer(t *testing.T, withTOTP bool) (*Server, *store.Store, *time.Time) {
	t.Helper()
	dir := t.TempDir()
	csrfFile := filepath.Join(dir, "csrf")
	sessFile := filepath.Join(dir, "sess")
	pwFile := filepath.Join(dir, "pw")
	_ = os.WriteFile(csrfFile, []byte("0123456789abcdef0123456789abcdef"), 0o600)
	_ = os.WriteFile(sessFile, []byte("fedcba9876543210fedcba9876543210"), 0o600)
	hash, err := HashPassword("correct-horse-battery-staple")
	if err != nil {
		t.Fatal(err)
	}
	_ = os.WriteFile(pwFile, []byte(hash+"\n"), 0o600)

	totpFile := ""
	if withTOTP {
		totpFile = filepath.Join(dir, "totp")
		// RFC 6238 / Base32 160-bit test secret ("12345678901234567890").
		_ = os.WriteFile(totpFile, []byte("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ\n"), 0o600)
	}

	botPass := filepath.Join(dir, "bot")
	_ = os.WriteFile(botPass, []byte("pw"), 0o600)
	cfg := &config.Config{
		RequestSocket:  filepath.Join(dir, "req.sock"),
		AdminSocket:    filepath.Join(dir, "adm.sock"),
		WebSocket:      filepath.Join(dir, "web.sock"),
		WebAllowedUIDs: []uint32{239},
		RequesterUID:   502,
		PublicURL:      "https://git-broker.example.test",
		StateDir:       dir,
		CSRFSecretFile: csrfFile,
		WebAuth: &config.WebAuthConfig{
			Enabled:           true,
			Username:          "operator",
			PasswordHashFile:  pwFile,
			SessionSecretFile: sessFile,
			TOTPSecretFile:    totpFile,
			SessionTTLSec:     3600,
			IdleTTLSec:        600,
		},
		Gitea: &config.GiteaConfig{
			Enabled:            true,
			BaseURL:            "https://gitea.example.test",
			BotUsername:        "hermes-bot",
			BotPasswordFile:    botPass,
			AllowedRepos:       []string{"pperanich/dotfiles"},
			AllowedPermissions: map[string][]string{"contents": {"read", "write"}},
		},
	}
	if err := cfg.NormalizeAndValidate(); err != nil {
		t.Fatal(err)
	}
	gp, err := forge.NewGitea(*cfg.Gitea)
	if err != nil {
		t.Fatal(err)
	}
	st, err := store.New(cfg, forge.NewRegistry(gp))
	if err != nil {
		t.Fatal(err)
	}
	srv, err := New(cfg, st)
	if err != nil {
		t.Fatal(err)
	}
	now := time.Date(2026, 12, 6, 22, 0, 0, 0, time.UTC)
	srv.auth.now = func() time.Time { return now }
	return srv, st, &now
}

func doAsCaddy(h http.Handler, r *http.Request) *httptest.ResponseRecorder {
	r = r.WithContext(peercred.WithUIDForTest(r.Context(), 239))
	r.Header.Set("X-Forwarded-For", "10.0.0.42")
	rr := httptest.NewRecorder()
	h.ServeHTTP(rr, r)
	return rr
}

func TestWebSessionAuthLifecycleAndTOTP(t *testing.T) {
	srv, st, now := setupWebAuthServer(t, true)
	h := srv.Handler()

	// Create a pending request from an mTLS principal to check badge rendering.
	created, err := st.CreateForPrincipal("gitea", "pperanich/dotfiles", map[string]string{"contents": "write"}, 300, "push fix", "main", "mtls:pp-wsl1/hermes", 0, nil)
	if err != nil {
		t.Fatal(err)
	}

	// Unauthenticated GET / redirects to /login; /healthz stays 200.
	rr := doAsCaddy(h, httptest.NewRequest(http.MethodGet, "/", nil))
	if rr.Code != http.StatusSeeOther || rr.Header().Get("Location") != "/login?next=%2F" {
		t.Fatalf("expected redirect to /login, got %d loc=%q", rr.Code, rr.Header().Get("Location"))
	}
	rr = doAsCaddy(h, httptest.NewRequest(http.MethodGet, "/healthz", nil))
	if rr.Code != http.StatusOK {
		t.Fatalf("expected /healthz 200, got %d", rr.Code)
	}

	// Wrong password returns 401.
	postLogin := func(user, pw, totp, next string) *httptest.ResponseRecorder {
		form := url.Values{"username": {user}, "password": {pw}, "totp": {totp}, "next": {next}}
		req := httptest.NewRequest(http.MethodPost, "/login", strings.NewReader(form.Encode()))
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		req.Header.Set("Origin", "https://git-broker.example.test")
		req.Header.Set("Sec-Fetch-Site", "same-origin")
		return doAsCaddy(h, req)
	}
	rr = postLogin("operator", "wrong", "000000", "/")
	if rr.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 on wrong password, got %d", rr.Code)
	}

	// Valid password + valid TOTP logs in and issues hardened __Host- cookie; open redirect sanitized.
	code := computeTOTP(srv.auth.totpSecret, now.Unix()/totpPeriodSec)
	rr = postLogin("operator", "correct-horse-battery-staple", code, "https://evil.example/")
	if rr.Code != http.StatusSeeOther || rr.Header().Get("Location") != "/" {
		t.Fatalf("expected 303 to /, got %d loc=%q", rr.Code, rr.Header().Get("Location"))
	}
	cookies := rr.Result().Cookies()
	if len(cookies) != 1 {
		t.Fatalf("expected 1 session cookie, got %d", len(cookies))
	}
	sessCookie := cookies[0]
	if sessCookie.Name != "__Host-gitbroker_session" || !sessCookie.HttpOnly || !sessCookie.Secure || sessCookie.SameSite != http.SameSiteStrictMode {
		t.Fatalf("cookie missing security flags: %+v", sessCookie)
	}

	// Replaying the same TOTP step fails with 401.
	rr = postLogin("operator", "correct-horse-battery-staple", code, "/")
	if rr.Code != http.StatusUnauthorized {
		t.Fatalf("expected TOTP replay to return 401, got %d", rr.Code)
	}

	// Authenticated GET / shows requester_id badge and Cache-Control: no-store.
	req := httptest.NewRequest(http.MethodGet, "/", nil)
	req.AddCookie(sessCookie)
	rr = doAsCaddy(h, req)
	if rr.Code != http.StatusOK || !strings.Contains(rr.Body.String(), "mtls:pp-wsl1/hermes") {
		t.Fatalf("expected 200 with requester_id badge, got %d", rr.Code)
	}
	if rr.Header().Get("Cache-Control") != "no-store" {
		t.Fatalf("expected Cache-Control: no-store, got %q", rr.Header().Get("Cache-Control"))
	}

	// CSRF token from another session is rejected.
	badCSRF := srv.csrfToken("other-session", "reject", created.ID)
	form := url.Values{"csrf": {badCSRF}, "reason": {"nope"}}
	req = httptest.NewRequest(http.MethodPost, "/requests/"+created.ID+"/reject", strings.NewReader(form.Encode()))
	req.AddCookie(sessCookie)
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.Header.Set("Origin", "https://git-broker.example.test")
	rr = doAsCaddy(h, req)
	if rr.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for cross-session CSRF token, got %d", rr.Code)
	}

	// Idle timeout invalidates session.
	*now = now.Add(11 * time.Minute)
	req = httptest.NewRequest(http.MethodGet, "/", nil)
	req.AddCookie(sessCookie)
	rr = doAsCaddy(h, req)
	if rr.Code != http.StatusSeeOther {
		t.Fatalf("expected idle session redirect, got %d", rr.Code)
	}

	// Login again and verify explicit POST /logout revokes the session immediately.
	code2 := computeTOTP(srv.auth.totpSecret, now.Unix()/totpPeriodSec)
	rr = postLogin("operator", "correct-horse-battery-staple", code2, "/")
	if rr.Code != http.StatusSeeOther {
		t.Fatalf("expected second login 303, got %d", rr.Code)
	}
	sessCookie2 := rr.Result().Cookies()[0]
	sid2, _ := srv.auth.parseCookie(sessCookie2.Value)
	logoutForm := url.Values{"csrf": {srv.csrfToken(sid2, "logout", "session")}}
	req = httptest.NewRequest(http.MethodPost, "/logout", strings.NewReader(logoutForm.Encode()))
	req.AddCookie(sessCookie2)
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.Header.Set("Origin", "https://git-broker.example.test")
	rr = doAsCaddy(h, req)
	if rr.Code != http.StatusSeeOther {
		t.Fatalf("expected logout 303, got %d", rr.Code)
	}
	req = httptest.NewRequest(http.MethodGet, "/", nil)
	req.AddCookie(sessCookie2)
	rr = doAsCaddy(h, req)
	if rr.Code != http.StatusSeeOther {
		t.Fatalf("expected logged-out cookie to redirect, got %d", rr.Code)
	}
}

func TestWebLoginRateLimit(t *testing.T) {
	srv, _, _ := setupWebAuthServer(t, false)
	h := srv.Handler()
	for i := 0; i < loginRateMaxFails; i++ {
		form := url.Values{"username": {"operator"}, "password": {"bad"}}
		req := httptest.NewRequest(http.MethodPost, "/login", strings.NewReader(form.Encode()))
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		req.Header.Set("Origin", "https://git-broker.example.test")
		rr := doAsCaddy(h, req)
		if rr.Code != http.StatusUnauthorized {
			t.Fatalf("attempt %d: expected 401, got %d", i, rr.Code)
		}
	}
	form := url.Values{"username": {"operator"}, "password": {"correct-horse-battery-staple"}}
	req := httptest.NewRequest(http.MethodPost, "/login", strings.NewReader(form.Encode()))
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.Header.Set("Origin", "https://git-broker.example.test")
	rr := doAsCaddy(h, req)
	if rr.Code != http.StatusTooManyRequests {
		t.Fatalf("expected 429 after burst, got %d", rr.Code)
	}
}

func TestSafeNextPath(t *testing.T) {
	cases := map[string]string{
		"":                    "/",
		"/":                   "/",
		"/requests/abc123":    "/requests/abc123",
		"//evil.example":      "/",
		"https://evil.com/x":  "/",
		"/foo\r\nSet-Cookie:": "/",
	}
	for in, want := range cases {
		if got := safeNextPath(in); got != want {
			t.Errorf("safeNextPath(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestVerifySameOriginNullWithFetchMetadata(t *testing.T) {
	srv, _, _ := setupWebAuthServer(t, false)
	cases := []struct {
		name   string
		origin string
		sfs    string
		want   bool
	}{
		{"matching origin", "https://git-broker.example.test", "same-origin", true},
		{"null origin same-origin fetch", "null", "same-origin", true},
		{"null origin cross-site fetch", "null", "cross-site", false},
		{"null origin missing fetch metadata", "null", "", false},
		{"null origin none fetch metadata", "null", "none", false},
		{"evil origin same-origin header", "https://evil.example", "same-origin", false},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			req := httptest.NewRequest(http.MethodPost, "/login", nil)
			if tc.origin != "" {
				req.Header.Set("Origin", tc.origin)
			}
			if tc.sfs != "" {
				req.Header.Set("Sec-Fetch-Site", tc.sfs)
			}
			if got := srv.verifySameOrigin(req); got != tc.want {
				t.Fatalf("verifySameOrigin(origin=%q, sfs=%q) = %v, want %v", tc.origin, tc.sfs, got, tc.want)
			}
		})
	}
}
