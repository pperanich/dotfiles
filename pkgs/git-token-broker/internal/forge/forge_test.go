package forge

import (
	"context"
	"crypto/rand"
	"crypto/rsa"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
)

func TestGitHubMintAndRevoke(t *testing.T) {
	priv, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatalf("generate rsa key: %v", err)
	}
	keyPath := filepath.Join(t.TempDir(), "app.pem")
	pemData := pem.EncodeToMemory(&pem.Block{
		Type:  "RSA PRIVATE KEY",
		Bytes: x509.MarshalPKCS1PrivateKey(priv),
	})
	if err := os.WriteFile(keyPath, pemData, 0o600); err != nil {
		t.Fatalf("write key: %v", err)
	}

	var revoked atomic.Bool
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodPost && r.URL.Path == "/app/installations/42/access_tokens":
			if !strings.HasPrefix(r.Header.Get("Authorization"), "Bearer ") {
				t.Errorf("expected bearer JWT, got %q", r.Header.Get("Authorization"))
			}
			var body struct {
				Repositories []string          `json:"repositories"`
				Permissions  map[string]string `json:"permissions"`
			}
			if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
				t.Errorf("decode body: %v", err)
			}
			if len(body.Repositories) != 1 || body.Repositories[0] != "feed-me" {
				t.Errorf("unexpected repos: %#v", body.Repositories)
			}
			if body.Permissions["contents"] != "write" {
				t.Errorf("unexpected permissions: %#v", body.Permissions)
			}
			w.WriteHeader(http.StatusCreated)
			_ = json.NewEncoder(w).Encode(map[string]any{
				"token":      "ghs_test_token_123",
				"expires_at": time.Now().UTC().Add(time.Hour).Format(time.RFC3339),
			})
		case r.Method == http.MethodDelete && r.URL.Path == "/installation/token":
			if r.Header.Get("Authorization") != "Bearer ghs_test_token_123" {
				t.Errorf("unexpected revoke auth: %q", r.Header.Get("Authorization"))
			}
			revoked.Store(true)
			w.WriteHeader(http.StatusNoContent)
		default:
			t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	gh, err := NewGitHub(config.GitHubConfig{
		Enabled:        true,
		APIBase:        srv.URL,
		AppID:          "12345",
		InstallationID: 42,
		PrivateKeyFile: keyPath,
	})
	if err != nil {
		t.Fatalf("NewGitHub: %v", err)
	}

	tok, err := gh.Mint(context.Background(), "req1", "pperanich/feed-me", map[string]string{"contents": "write"}, 10*time.Minute)
	if err != nil {
		t.Fatalf("Mint: %v", err)
	}
	if tok.Token != "ghs_test_token_123" || tok.Username != "x-access-token" {
		t.Fatalf("unexpected minted token: %+v", tok)
	}
	if time.Until(tok.ExpiresAt) > 11*time.Minute {
		t.Fatalf("expected TTL capped to 10m, got %v", tok.ExpiresAt)
	}
	if err := gh.Revoke(context.Background(), tok.RevokeHandle); err != nil {
		t.Fatalf("Revoke: %v", err)
	}
	if !revoked.Load() {
		t.Fatal("expected revoke call")
	}
}

func TestGiteaMintsBrokerLocalTokenOnly(t *testing.T) {
	passPath := filepath.Join(t.TempDir(), "gitea.pass")
	if err := os.WriteFile(passPath, []byte("upstream-bot-secret\n"), 0o600); err != nil {
		t.Fatalf("write pass: %v", err)
	}

	gt, err := NewGitea(config.GiteaConfig{
		Enabled:         true,
		BaseURL:         "https://gitea.example.test",
		BotUsername:     "hermes-bot",
		BotPasswordFile: passPath,
	})
	if err != nil {
		t.Fatalf("NewGitea: %v", err)
	}

	tok, err := gt.Mint(context.Background(), "abc", "pperanich/feed-me", map[string]string{"contents": "write"}, 5*time.Minute)
	if err != nil {
		t.Fatalf("Mint: %v", err)
	}
	if !strings.HasPrefix(tok.Token, "gtb_") || len(tok.Token) < 60 {
		t.Fatalf("expected random broker-local gtb_ token, got %q", tok.Token)
	}
	if strings.Contains(tok.Token, "upstream-bot-secret") {
		t.Fatal("upstream bot credential must never be handed to requester")
	}
	if tok.Username != "git-broker" || tok.RevokeHandle != "" {
		t.Fatalf("unexpected broker-local token metadata: %+v", tok)
	}
}
