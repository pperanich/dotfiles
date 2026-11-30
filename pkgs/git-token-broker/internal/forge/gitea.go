package forge

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
)

// Gitea issues broker-local proxy bearer tokens rather than account-wide Gitea PATs.
// Upstream bot credentials never leave _git-broker and are injected strictly per-lease by giteaproxy.
type Gitea struct {
	cfg      config.GiteaConfig
	password string
	now      func() time.Time
}

func NewGitea(cfg config.GiteaConfig) (*Gitea, error) {
	raw, err := os.ReadFile(cfg.BotPasswordFile)
	if err != nil {
		return nil, fmt.Errorf("read gitea bot password: %w", err)
	}
	pass := strings.TrimSpace(string(raw))
	if pass == "" {
		return nil, fmt.Errorf("gitea bot password file is empty")
	}
	return &Gitea{
		cfg:      cfg,
		password: pass,
		now:      time.Now,
	}, nil
}

func (g *Gitea) Name() string        { return "gitea" }
func (g *Gitea) BaseURL() string     { return g.cfg.BaseURL }
func (g *Gitea) BotUsername() string { return g.cfg.BotUsername }
func (g *Gitea) BotPassword() string { return g.password }

func (g *Gitea) Mint(_ context.Context, _, _ string, _ map[string]string, ttl time.Duration) (MintedToken, error) {
	raw := make([]byte, 32)
	if _, err := rand.Read(raw); err != nil {
		return MintedToken{}, fmt.Errorf("generate gitea proxy token: %w", err)
	}
	return MintedToken{
		Token:        "gtb_" + hex.EncodeToString(raw),
		Username:     "git-broker",
		ExpiresAt:    g.now().UTC().Add(ttl),
		RevokeHandle: "",
	}, nil
}

func (g *Gitea) Revoke(_ context.Context, _ string) error {
	// Lease enforcement and instant cutoff live in memory inside giteaproxy/store.
	return nil
}
