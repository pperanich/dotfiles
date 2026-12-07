package mtls_test

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"math/big"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/api"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/forge"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/giteaproxy"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/mtls"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/store"
)

type testPKI struct {
	dir    string
	caCert *x509.Certificate
	caKey  *ecdsa.PrivateKey
	caFile string
}

func newTestPKI(t *testing.T, cn string) *testPKI {
	t.Helper()
	dir := t.TempDir()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	tmpl := &x509.Certificate{
		SerialNumber:          big.NewInt(1),
		Subject:               pkix.Name{CommonName: cn},
		NotBefore:             time.Now().Add(-time.Hour),
		NotAfter:              time.Now().Add(24 * time.Hour),
		KeyUsage:              x509.KeyUsageCertSign | x509.KeyUsageCRLSign,
		BasicConstraintsValid: true,
		IsCA:                  true,
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	cert, err := x509.ParseCertificate(der)
	if err != nil {
		t.Fatal(err)
	}
	caFile := filepath.Join(dir, "ca.crt")
	writePEM(t, caFile, "CERTIFICATE", der)
	return &testPKI{dir: dir, caCert: cert, caKey: key, caFile: caFile}
}

func (p *testPKI) issue(t *testing.T, name, cn string, server bool) (certFile, keyFile, shaHex string) {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	serial, _ := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 62))
	tmpl := &x509.Certificate{
		SerialNumber: serial,
		Subject:      pkix.Name{CommonName: cn},
		NotBefore:    time.Now().Add(-time.Hour),
		NotAfter:     time.Now().Add(24 * time.Hour),
		KeyUsage:     x509.KeyUsageDigitalSignature,
	}
	if server {
		tmpl.ExtKeyUsage = []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}
		tmpl.IPAddresses = []net.IP{net.ParseIP("127.0.0.1")}
	} else {
		tmpl.ExtKeyUsage = []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth}
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, p.caCert, &key.PublicKey, p.caKey)
	if err != nil {
		t.Fatal(err)
	}
	keyDER, err := x509.MarshalECPrivateKey(key)
	if err != nil {
		t.Fatal(err)
	}
	certFile = filepath.Join(p.dir, name+".crt")
	keyFile = filepath.Join(p.dir, name+".key")
	writePEM(t, certFile, "CERTIFICATE", der)
	writePEM(t, keyFile, "EC PRIVATE KEY", keyDER)
	sum := sha256.Sum256(der)
	return certFile, keyFile, hex.EncodeToString(sum[:])
}

func writePEM(t *testing.T, path, typ string, der []byte) {
	t.Helper()
	data := pem.EncodeToMemory(&pem.Block{Type: typ, Bytes: der})
	if err := os.WriteFile(path, data, 0o600); err != nil {
		t.Fatal(err)
	}
}

func startMTLSServer(t *testing.T, tlsCfg *tls.Config, h http.Handler) (string, func()) {
	t.Helper()
	raw, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	ln := tls.NewListener(raw, tlsCfg)
	srv := &http.Server{Handler: h}
	go func() { _ = srv.Serve(ln) }()
	return "https://" + raw.Addr().String(), func() { _ = srv.Close() }
}

func newClient(t *testing.T, ca, cert, key string) *http.Client {
	t.Helper()
	tc, err := mtls.ClientTLSConfig(ca, cert, key)
	if err != nil {
		t.Fatal(err)
	}
	return &http.Client{Transport: &http.Transport{TLSClientConfig: tc}, Timeout: 5 * time.Second}
}

func TestMTLSPrincipalIsolationAndGiteaProxy(t *testing.T) {
	pki := newTestPKI(t, "broker-ca")
	roguePKI := newTestPKI(t, "rogue-ca")

	srvCert, srvKey, _ := pki.issue(t, "server", "broker", true)
	ms1Cert, ms1Key, ms1FP := pki.issue(t, "ms1", "pp-ms1/hermes", false)
	wslCert, wslKey, _ := pki.issue(t, "wsl1", "pp-wsl1/hermes", false)
	disCert, disKey, _ := pki.issue(t, "disabled", "pp-old/hermes", false)
	badFPCert, badFPKey, _ := pki.issue(t, "ms1-other", "pp-ms1/hermes", false)
	rogueCert, rogueKey, _ := roguePKI.issue(t, "rogue", "pp-ms1/hermes", false)

	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		user, pass, ok := r.BasicAuth()
		if !ok || user != "hermes-bot" || pass != "bot-secret" {
			http.Error(w, "bad upstream auth", http.StatusUnauthorized)
			return
		}
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("upstream-ok"))
	}))
	defer upstream.Close()

	botPassFile := filepath.Join(t.TempDir(), "bot-pass")
	if err := os.WriteFile(botPassFile, []byte("bot-secret\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	stateDir := t.TempDir()
	// Seed a legacy requests.json entry without requester_id to verify backfill.
	legacy := `[{"id":"legacy01","forge":"gitea","repo":"pperanich/dotfiles","requested_permissions":{"contents":"read"},"requested_ttl_seconds":300,"reason":"old","status":"revoked","created_at":"2026-01-01T00:00:00Z","token_redeemed":false,"requester_uid":502}]`
	if err := os.WriteFile(filepath.Join(stateDir, "requests.json"), []byte(legacy), 0o600); err != nil {
		t.Fatal(err)
	}

	autoFalse := false
	cfg := &config.Config{
		AdminSocket: filepath.Join(t.TempDir(), "admin.sock"),
		StateDir:    stateDir,
		PublicURL:   "https://git-broker.example.test",
		Gitea: &config.GiteaConfig{
			Enabled:           true,
			BaseURL:           upstream.URL,
			AllowInsecureHTTP: true,
			BotUsername:       "hermes-bot",
			BotPasswordFile:   botPassFile,
			AllowedRepos:      []string{"pperanich/dotfiles", "pperanich/feed-me"},
			AllowedPermissions: map[string][]string{
				"contents": {"read", "write"},
			},
			AutoApproveRead: true,
		},
		RemoteMTLS: &config.RemoteMTLSConfig{
			Enabled:             true,
			RequestListen:       "127.0.0.1:9488",
			GiteaProxyListen:    "127.0.0.1:9489",
			GiteaProxyPublicURL: "https://127.0.0.1:9489",
			CAFile:              pki.caFile,
			CertFile:            srvCert,
			KeyFile:             srvKey,
			Principals: map[string]config.PrincipalConfig{
				"pp-ms1/hermes": {
					Enabled:            true,
					CanListAllMetadata: true,
					AllowedCertSHA256:  []string{ms1FP},
				},
				"pp-wsl1/hermes": {
					Enabled:         true,
					AllowedRepos:    []string{"pperanich/feed-me"},
					AutoApproveRead: &autoFalse,
				},
				"pp-old/hermes": {
					Enabled: false,
				},
			},
		},
	}
	if err := cfg.NormalizeAndValidate(); err != nil {
		t.Fatalf("NormalizeAndValidate: %v", err)
	}

	giteaProv, err := forge.NewGitea(*cfg.Gitea)
	if err != nil {
		t.Fatal(err)
	}
	st, err := store.New(cfg, forge.NewRegistry(giteaProv))
	if err != nil {
		t.Fatal(err)
	}

	// Verify legacy requester_id backfill.
	leg, err := st.Get("legacy01")
	if err != nil || leg.RequesterID != "local:uid:502" {
		t.Fatalf("expected backfilled local:uid:502, got %+v err=%v", leg, err)
	}

	srvTLS, err := mtls.ServerTLSConfig(pki.caFile, srvCert, srvKey)
	if err != nil {
		t.Fatal(err)
	}

	apiBase, stopAPI := startMTLSServer(t, srvTLS, mtls.Middleware(cfg.RemoteMTLS.Principals, api.NewRequesterHandler(cfg, st)))
	defer stopAPI()

	rgp, err := giteaproxy.New(upstream.URL, "https://127.0.0.1:9489", "hermes-bot", "bot-secret", st.LookupProxyLease)
	if err != nil {
		t.Fatal(err)
	}
	rgp.SetCallerFunc(func(r *http.Request) (string, bool) {
		c, ok := mtls.CallerFromContext(r.Context())
		return c.ID, ok
	})
	proxyBase, stopProxy := startMTLSServer(t, srvTLS, mtls.Middleware(cfg.RemoteMTLS.Principals, rgp))
	defer stopProxy()

	// 1. Untrusted CA and missing cert fail TLS handshake.
	noCertClient := &http.Client{Transport: &http.Transport{TLSClientConfig: &tls.Config{InsecureSkipVerify: true}}}
	if _, err := noCertClient.Get(apiBase + "/v1/requests"); err == nil {
		t.Fatal("expected TLS error without client certificate")
	}
	rogueClient := newClient(t, pki.caFile, rogueCert, rogueKey)
	if _, err := rogueClient.Get(apiBase + "/v1/requests"); err == nil {
		t.Fatal("expected TLS error with rogue CA client certificate")
	}

	// 2. Disabled CN and wrong SHA-256 fingerprint return 403.
	disClient := newClient(t, pki.caFile, disCert, disKey)
	resp, err := disClient.Get(apiBase + "/v1/requests")
	if err != nil || resp.StatusCode != http.StatusForbidden {
		t.Fatalf("expected 403 for disabled CN, got resp=%v err=%v", resp, err)
	}
	_ = resp.Body.Close()

	badFPClient := newClient(t, pki.caFile, badFPCert, badFPKey)
	resp, err = badFPClient.Get(apiBase + "/v1/requests")
	if err != nil || resp.StatusCode != http.StatusForbidden {
		t.Fatalf("expected 403 for unpinned cert SHA-256, got resp=%v err=%v", resp, err)
	}
	_ = resp.Body.Close()

	ms1Client := newClient(t, pki.caFile, ms1Cert, ms1Key)
	wslClient := newClient(t, pki.caFile, wslCert, wslKey)

	// 3. Per-principal repo narrowing blocks pp-wsl1 from requesting pperanich/dotfiles.
	resp, err = wslClient.Post(apiBase+"/v1/requests", "application/json",
		bytes.NewBufferString(`{"forge":"gitea","repo":"pperanich/dotfiles","permissions":{"contents":"read"},"ttl_seconds":300,"reason":"probe"}`))
	if err != nil || resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for repo outside principal allowlist, got %v err=%v", resp, err)
	}
	_ = resp.Body.Close()

	// 4. Per-principal auto_approve_read=false keeps pp-wsl1 read request pending.
	resp, err = wslClient.Post(apiBase+"/v1/requests", "application/json",
		bytes.NewBufferString(`{"forge":"gitea","repo":"pperanich/feed-me","permissions":{"contents":"read"},"ttl_seconds":300,"reason":"read"}`))
	if err != nil || resp.StatusCode != http.StatusCreated {
		t.Fatalf("expected 201 for wsl1 feed-me request, got %v err=%v", resp, err)
	}
	var wslCreated struct {
		Request store.Request `json:"request"`
	}
	_ = json.NewDecoder(resp.Body).Decode(&wslCreated)
	_ = resp.Body.Close()
	if wslCreated.Request.Status != store.StatusPending || wslCreated.Request.RequesterID != "mtls:pp-wsl1/hermes" {
		t.Fatalf("unexpected wsl1 request: %+v", wslCreated.Request)
	}

	// 5. pp-ms1 read request auto-approves and returns remote HTTPS gitea_proxy_url.
	resp, err = ms1Client.Post(apiBase+"/v1/requests", "application/json",
		bytes.NewBufferString(`{"forge":"gitea","repo":"pperanich/feed-me","permissions":{"contents":"read"},"ttl_seconds":300,"reason":"fetch"}`))
	if err != nil || resp.StatusCode != http.StatusCreated {
		t.Fatalf("expected 201 for ms1 request, got %v err=%v", resp, err)
	}
	var ms1Created struct {
		Request store.Request `json:"request"`
	}
	_ = json.NewDecoder(resp.Body).Decode(&ms1Created)
	_ = resp.Body.Close()
	if ms1Created.Request.Status != store.StatusApproved {
		t.Fatalf("expected auto-approved ms1 read request, got %s", ms1Created.Request.Status)
	}

	// 6. Cross-principal isolation: wsl1 cannot get/redeem or revoke ms1's lease.
	resp, err = wslClient.Get(apiBase + "/v1/requests/" + ms1Created.Request.ID + "?redeem=1")
	if err != nil || resp.StatusCode != http.StatusForbidden {
		t.Fatalf("expected 403 on cross-principal redeem, got %v err=%v", resp, err)
	}
	_ = resp.Body.Close()

	resp, err = wslClient.Post(apiBase+"/v1/requests/"+ms1Created.Request.ID+"/revoke", "application/json", nil)
	if err != nil || resp.StatusCode != http.StatusForbidden {
		t.Fatalf("expected 403 on cross-principal revoke, got %v err=%v", resp, err)
	}
	_ = resp.Body.Close()

	// 7. Coordinator (can_list_all_metadata=true) sees wsl1's pending metadata but cannot redeem it.
	resp, err = ms1Client.Get(apiBase + "/v1/requests?status=pending")
	if err != nil || resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 on ms1 list, got %v err=%v", resp, err)
	}
	var listResp struct {
		Requests []struct {
			Request store.Request `json:"request"`
		} `json:"requests"`
	}
	_ = json.NewDecoder(resp.Body).Decode(&listResp)
	_ = resp.Body.Close()
	if len(listResp.Requests) != 1 || listResp.Requests[0].Request.ID != wslCreated.Request.ID {
		t.Fatalf("expected coordinator to see wsl1 pending metadata, got %+v", listResp.Requests)
	}
	if _, err := st.Approve(context.Background(), wslCreated.Request.ID, nil, 300, "ok", "test"); err != nil {
		t.Fatal(err)
	}
	resp, err = ms1Client.Get(apiBase + "/v1/requests/" + wslCreated.Request.ID + "?redeem=1")
	if err != nil || resp.StatusCode != http.StatusForbidden {
		t.Fatalf("coordinator must not redeem wsl1 lease, got %v err=%v", resp, err)
	}
	_ = resp.Body.Close()

	// 8. wsl1 listing stays strictly self-only.
	resp, err = wslClient.Get(apiBase + "/v1/requests")
	if err != nil || resp.StatusCode != http.StatusOK {
		t.Fatal(err)
	}
	listResp.Requests = nil
	_ = json.NewDecoder(resp.Body).Decode(&listResp)
	_ = resp.Body.Close()
	if len(listResp.Requests) != 1 || listResp.Requests[0].Request.RequesterID != "mtls:pp-wsl1/hermes" {
		t.Fatalf("expected only wsl1 requests, got %+v", listResp.Requests)
	}

	// 9. Redeem ms1 lease -> verify remote proxy accepts ms1 cert and rejects wsl1 cert presenting ms1's token!
	resp, err = ms1Client.Get(apiBase + "/v1/requests/" + ms1Created.Request.ID + "?redeem=1")
	if err != nil || resp.StatusCode != http.StatusOK {
		t.Fatal(err)
	}
	var redeemed store.RedeemResult
	_ = json.NewDecoder(resp.Body).Decode(&redeemed)
	_ = resp.Body.Close()
	if redeemed.GiteaProxyURL != "https://127.0.0.1:9489" || redeemed.Token == "" {
		t.Fatalf("unexpected redeem result: %+v", redeemed)
	}

	gitReq, _ := http.NewRequest(http.MethodGet, proxyBase+"/pperanich/feed-me.git/info/refs?service=git-upload-pack", nil)
	gitReq.SetBasicAuth("x-access-token", redeemed.Token)
	resp, err = ms1Client.Do(gitReq)
	if err != nil || resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 on remote proxy with owning cert, got %v err=%v", resp, err)
	}
	_ = resp.Body.Close()

	stolenReq, _ := http.NewRequest(http.MethodGet, proxyBase+"/pperanich/feed-me.git/info/refs?service=git-upload-pack", nil)
	stolenReq.SetBasicAuth("x-access-token", redeemed.Token)
	resp, err = wslClient.Do(stolenReq)
	if err != nil || resp.StatusCode != http.StatusForbidden {
		t.Fatalf("expected 403 when different worker presents stolen lease token, got %v err=%v", resp, err)
	}
	_ = resp.Body.Close()
}
