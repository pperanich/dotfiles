package forge

import (
	"context"
	"fmt"
	"time"
)

// MintedToken holds an upstream short-lived credential or broker-local proxy token.
type MintedToken struct {
	Token        string
	Username     string
	ExpiresAt    time.Time
	RevokeHandle string
}

type Provider interface {
	Name() string
	Mint(ctx context.Context, reqID, repo string, perms map[string]string, ttl time.Duration) (MintedToken, error)
	Revoke(ctx context.Context, handle string) error
}

type Registry struct {
	providers map[string]Provider
}

func NewRegistry(providers ...Provider) *Registry {
	r := &Registry{providers: make(map[string]Provider, len(providers))}
	for _, p := range providers {
		if p != nil {
			r.providers[p.Name()] = p
		}
	}
	return r
}

func (r *Registry) Get(name string) (Provider, error) {
	p, ok := r.providers[name]
	if !ok {
		return nil, fmt.Errorf("forge %q is not configured", name)
	}
	return p, nil
}
