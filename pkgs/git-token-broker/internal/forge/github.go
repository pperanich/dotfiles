package forge

import (
	"bytes"
	"context"
	"crypto"
	"crypto/rand"
	"crypto/rsa"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"encoding/pem"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
)

type GitHub struct {
	cfg    config.GitHubConfig
	key    *rsa.PrivateKey
	client *http.Client
	now    func() time.Time
}

func NewGitHub(cfg config.GitHubConfig) (*GitHub, error) {
	raw, err := os.ReadFile(cfg.PrivateKeyFile)
	if err != nil {
		return nil, fmt.Errorf("read github app key: %w", err)
	}
	key, err := parseRSAPrivateKey(raw)
	if err != nil {
		return nil, fmt.Errorf("parse github app key: %w", err)
	}
	if cfg.APIBase == "" {
		cfg.APIBase = "https://api.github.com"
	}
	return &GitHub{
		cfg:    cfg,
		key:    key,
		client: &http.Client{Timeout: 15 * time.Second},
		now:    time.Now,
	}, nil
}

func parseRSAPrivateKey(pemBytes []byte) (*rsa.PrivateKey, error) {
	block, _ := pem.Decode(pemBytes)
	if block == nil {
		return nil, fmt.Errorf("no PEM block found")
	}
	if k, err := x509.ParsePKCS1PrivateKey(block.Bytes); err == nil {
		return k, nil
	}
	parsed, err := x509.ParsePKCS8PrivateKey(block.Bytes)
	if err != nil {
		return nil, err
	}
	rsaKey, ok := parsed.(*rsa.PrivateKey)
	if !ok {
		return nil, fmt.Errorf("expected RSA private key, got %T", parsed)
	}
	return rsaKey, nil
}

func (g *GitHub) Name() string { return "github" }

func (g *GitHub) signAppJWT() (string, error) {
	now := g.now().UTC()
	header := base64.RawURLEncoding.EncodeToString([]byte(`{"alg":"RS256","typ":"JWT"}`))
	payloadBytes, err := json.Marshal(map[string]any{
		"iat": now.Add(-60 * time.Second).Unix(),
		"exp": now.Add(9 * time.Minute).Unix(),
		"iss": g.cfg.AppID,
	})
	if err != nil {
		return "", err
	}
	payload := base64.RawURLEncoding.EncodeToString(payloadBytes)
	signingInput := header + "." + payload
	sum := sha256.Sum256([]byte(signingInput))
	sig, err := rsa.SignPKCS1v15(rand.Reader, g.key, crypto.SHA256, sum[:])
	if err != nil {
		return "", fmt.Errorf("sign github jwt: %w", err)
	}
	return signingInput + "." + base64.RawURLEncoding.EncodeToString(sig), nil
}

func (g *GitHub) installationFor(repo string) (int64, error) {
	if id, ok := g.cfg.RepoInstallations[repo]; ok && id > 0 {
		return id, nil
	}
	if g.cfg.InstallationID > 0 {
		return g.cfg.InstallationID, nil
	}
	return 0, fmt.Errorf("no GitHub installation_id configured for %q", repo)
}

func (g *GitHub) Mint(ctx context.Context, _ string, repo string, perms map[string]string, ttl time.Duration) (MintedToken, error) {
	installID, err := g.installationFor(repo)
	if err != nil {
		return MintedToken{}, err
	}
	parts := strings.SplitN(repo, "/", 2)
	if len(parts) != 2 {
		return MintedToken{}, fmt.Errorf("invalid github repo %q", repo)
	}
	jwt, err := g.signAppJWT()
	if err != nil {
		return MintedToken{}, err
	}

	body, err := json.Marshal(map[string]any{
		"repositories": []string{parts[1]},
		"permissions":  perms,
	})
	if err != nil {
		return MintedToken{}, err
	}

	url := fmt.Sprintf("%s/app/installations/%d/access_tokens", g.cfg.APIBase, installID)
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(body))
	if err != nil {
		return MintedToken{}, err
	}
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("Authorization", "Bearer "+jwt)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-GitHub-Api-Version", "2022-11-28")

	resp, err := g.client.Do(req)
	if err != nil {
		return MintedToken{}, fmt.Errorf("github access_tokens request: %w", err)
	}
	defer resp.Body.Close()

	respBody, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return MintedToken{}, err
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return MintedToken{}, fmt.Errorf("github access_tokens status %d: %s", resp.StatusCode, strings.TrimSpace(string(respBody)))
	}

	var parsed struct {
		Token     string    `json:"token"`
		ExpiresAt time.Time `json:"expires_at"`
	}
	if err := json.Unmarshal(respBody, &parsed); err != nil {
		return MintedToken{}, fmt.Errorf("decode github response: %w", err)
	}
	if parsed.Token == "" {
		return MintedToken{}, fmt.Errorf("github returned empty installation token")
	}

	targetExp := g.now().UTC().Add(ttl)
	if !parsed.ExpiresAt.IsZero() && parsed.ExpiresAt.Before(targetExp) {
		targetExp = parsed.ExpiresAt.UTC()
	}
	return MintedToken{
		Token:        parsed.Token,
		Username:     "x-access-token",
		ExpiresAt:    targetExp,
		RevokeHandle: parsed.Token,
	}, nil
}

func (g *GitHub) Revoke(ctx context.Context, handle string) error {
	if handle == "" {
		return nil
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodDelete, g.cfg.APIBase+"/installation/token", nil)
	if err != nil {
		return err
	}
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("Authorization", "Bearer "+handle)
	req.Header.Set("X-GitHub-Api-Version", "2022-11-28")

	resp, err := g.client.Do(req)
	if err != nil {
		return fmt.Errorf("github revoke token: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusNoContent || resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusNotFound {
		return nil
	}
	msg, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
	return fmt.Errorf("github revoke status %d: %s", resp.StatusCode, strings.TrimSpace(string(msg)))
}
