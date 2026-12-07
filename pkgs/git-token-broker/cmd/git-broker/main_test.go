package main

import (
	"encoding/base64"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/store"
)

func TestCredentialHelperExactProtocolAndHostMatch(t *testing.T) {
	helperPath, err := writeCredentialHelper()
	if err != nil {
		t.Fatalf("writeCredentialHelper: %v", err)
	}
	defer os.Remove(helperPath)

	runHelper := func(arg, stdin string) (string, error) {
		c := exec.Command(helperPath, arg)
		c.Stdin = strings.NewReader(stdin)
		c.Env = append(os.Environ(),
			"GIT_BROKER_ALLOWED_PROTO=https",
			"GIT_BROKER_ALLOWED_HOST=github.com",
			"GIT_BROKER_USER=x-access-token",
			"GIT_BROKER_TOKEN=ghs_secret_123",
		)
		out, err := c.CombinedOutput()
		return string(out), err
	}

	// Exact protocol + host succeeds.
	out, err := runHelper("get", "protocol=https\nhost=github.com\n\n")
	if err != nil {
		t.Fatalf("expected match to succeed, got %v (%q)", err, out)
	}
	if !strings.Contains(out, "username=x-access-token\n") || !strings.Contains(out, "password=ghs_secret_123\n") {
		t.Fatalf("unexpected helper output: %q", out)
	}

	// Substring/spoofed hosts and wrong protocol MUST be rejected without printing token.
	for _, badInput := range []string{
		"protocol=https\nhost=github.com.evil.example\n\n",
		"protocol=https\nhost=evil.example\npath=github.com/x\n\n",
		"protocol=http\nhost=github.com\n\n",
		"protocol=https\nhost=sub.github.com\n\n",
		"protocol=https\n\n",
	} {
		out, err := runHelper("get", badInput)
		if err == nil {
			t.Errorf("expected helper to reject %q, got output %q", badInput, out)
		}
		if strings.Contains(out, "ghs_secret_123") {
			t.Errorf("token leaked on rejected input %q", badInput)
		}
	}

	// Non-get operations (store/erase) are no-ops and never print token.
	out, err = runHelper("store", "protocol=https\nhost=github.com\n\n")
	if err != nil || out != "" {
		t.Fatalf("expected store no-op, got err=%v out=%q", err, out)
	}
}

func TestOSC7501FormattingAndSanitization(t *testing.T) {
	seq := formatOSC7501Blocked("abc123", "pperanich/feed-me", "https://git-broker.example/requests/abc123")
	prefix := "\x1b]7501;state=blocked:kind=permission:app=git-broker:id=git-broker/abc123:msg="
	if !strings.HasPrefix(seq, prefix) || !strings.HasSuffix(seq, "\x1b\\") {
		t.Fatalf("unexpected OSC 7501 blocked frame: %q", seq)
	}
	b64 := strings.TrimSuffix(strings.TrimPrefix(seq, prefix), "\x1b\\")
	decoded, err := base64.StdEncoding.DecodeString(b64)
	if err != nil {
		t.Fatalf("invalid base64 payload %q: %v", b64, err)
	}
	wantMsg := "Approve pperanich/feed-me (abc123): https://git-broker.example/requests/abc123"
	if string(decoded) != wantMsg {
		t.Fatalf("got msg %q, want %q", string(decoded), wantMsg)
	}

	// Control characters and colon injection in ID/URL cannot escape OSC framing.
	dirty := formatOSC7501Blocked("id:bad\x1b/x", "org/repo\n\x07", "https://example.test/r/1\r\n")
	if strings.Count(dirty, "\x1b") != 2 {
		t.Fatalf("expected exactly two ESC bytes in frame, got %q", dirty)
	}
	if !strings.Contains(dirty, ":id=git-broker/idbadx:msg=") {
		t.Fatalf("expected sanitized id in %q", dirty)
	}

	clearSeq := formatOSC7501Clear("abc123")
	if clearSeq != "\x1b]7501;state=clear:id=git-broker/abc123\x1b\\" {
		t.Fatalf("unexpected clear frame: %q", clearSeq)
	}
}

func TestRunWithTokenExportsGiteaProxyURLAndRevokes(t *testing.T) {
	sockDir, err := os.MkdirTemp("", "gtb")
	if err != nil {
		t.Fatal(err)
	}
	defer os.RemoveAll(sockDir)
	sockPath := filepath.Join(sockDir, "r.s")
	ln, err := net.Listen("unix", sockPath)
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	var revoked atomic.Bool
	srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost && r.URL.Path == "/v1/requests/req99/revoke" {
			revoked.Store(true)
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte(`{"request":{"id":"req99","status":"revoked"}}`))
			return
		}
		w.WriteHeader(http.StatusNotFound)
	})}
	defer srv.Close()
	go func() { _ = srv.Serve(ln) }()

	t.Setenv("GIT_BROKER_REQUEST_URL", "")
	t.Setenv("GIT_BROKER_REQUEST_SOCKET", sockPath)
	outFile := filepath.Join(t.TempDir(), "env.txt")
	res := store.RedeemResult{
		Request: store.Request{
			ID:            "req99",
			Forge:         "gitea",
			Repo:          "pperanich/dotfiles",
			TokenUsername: "x-token",
		},
		Token:         "gtb_ephemeral_token",
		GiteaOrigin:   "https://gitea.example.test",
		GiteaProxyURL: "http://127.0.0.1:9486/",
	}
	cmd := []string{"/bin/sh", "-c", `printf '%s|%s' "$GIT_BROKER_GITEA_PROXY_URL" "$GIT_BROKER_TOKEN" > "$1"`, "--", outFile}
	if err := runWithToken(res, cmd, nil); err != nil {
		t.Fatalf("runWithToken: %v", err)
	}
	got, err := os.ReadFile(outFile)
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != "http://127.0.0.1:9486|gtb_ephemeral_token" {
		t.Fatalf("unexpected child env output: %q", string(got))
	}
	if !revoked.Load() {
		t.Fatal("expected runWithToken to auto-revoke lease on child exit")
	}
}

func TestBuildGitConfigPairsScopedMTLS(t *testing.T) {
	tf := &tlsFiles{ca: "/sops/ca.crt", cert: "/sops/c.crt", key: "/sops/c.key"}
	res := store.RedeemResult{
		Request:       store.Request{Forge: "gitea"},
		GiteaOrigin:   "https://gitea.example.test",
		GiteaProxyURL: "https://100.64.0.3:9489",
	}
	pairs := buildGitConfigPairs(res, "https://100.64.0.3:9489", "/tmp/helper", tf)
	found := map[string]string{}
	for _, p := range pairs {
		found[p[0]] = p[1]
	}
	if found["http.https://100.64.0.3:9489.sslCAInfo"] != "/sops/ca.crt" ||
		found["http.https://100.64.0.3:9489.sslCert"] != "/sops/c.crt" ||
		found["http.https://100.64.0.3:9489.sslKey"] != "/sops/c.key" {
		t.Fatalf("missing origin-scoped TLS config pairs: %v", pairs)
	}
	if _, hasGlobal := found["http.sslCAInfo"]; hasGlobal {
		t.Fatalf("must not set global http.sslCAInfo: %v", pairs)
	}

	// GitHub leases never get the private broker CA attached.
	ghPairs := buildGitConfigPairs(store.RedeemResult{Request: store.Request{Forge: "github"}}, "https://github.com", "/tmp/helper", tf)
	for _, p := range ghPairs {
		if strings.Contains(p[0], "ssl") {
			t.Fatalf("unexpected TLS override on github lease: %v", ghPairs)
		}
	}
}

func TestRequesterTransportRejectsInsecureURLOrMissingTLS(t *testing.T) {
	t.Setenv("GIT_BROKER_REQUEST_URL", "http://100.64.0.3:9488")
	if _, _, _, err := requesterTransport(0); err == nil {
		t.Fatal("expected error for non-https GIT_BROKER_REQUEST_URL")
	}
	t.Setenv("GIT_BROKER_REQUEST_URL", "https://100.64.0.3:9488")
	t.Setenv("GIT_BROKER_TLS_CA", "")
	t.Setenv("GIT_BROKER_TLS_CERT", "")
	t.Setenv("GIT_BROKER_TLS_KEY", "")
	if _, _, _, err := requesterTransport(0); err == nil {
		t.Fatal("expected error when TLS file env vars are missing")
	}
}
