package mtls

import (
	"context"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"fmt"
	"net/http"
	"os"
	"slices"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
)

// Caller represents an authenticated requester identity (Unix UID or mTLS client CN).
type Caller struct {
	ID     string
	CN     string
	Remote bool
	Policy config.PrincipalConfig
}

type callerKey struct{}

func WithCaller(ctx context.Context, c Caller) context.Context {
	return context.WithValue(ctx, callerKey{}, c)
}

func CallerFromContext(ctx context.Context) (Caller, bool) {
	c, ok := ctx.Value(callerKey{}).(Caller)
	return c, ok
}

func loadCAPool(caFile string) (*x509.CertPool, error) {
	pemData, err := os.ReadFile(caFile)
	if err != nil {
		return nil, fmt.Errorf("read CA file: %w", err)
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(pemData) {
		return nil, fmt.Errorf("no valid PEM certificates in CA file %q", caFile)
	}
	return pool, nil
}

// ServerTLSConfig builds a TLS 1.3 configuration requiring verified client certificates.
func ServerTLSConfig(caFile, certFile, keyFile string) (*tls.Config, error) {
	pool, err := loadCAPool(caFile)
	if err != nil {
		return nil, err
	}
	cert, err := tls.LoadX509KeyPair(certFile, keyFile)
	if err != nil {
		return nil, fmt.Errorf("load server keypair: %w", err)
	}
	return &tls.Config{
		MinVersion:   tls.VersionTLS13,
		Certificates: []tls.Certificate{cert},
		ClientAuth:   tls.RequireAndVerifyClientCert,
		ClientCAs:    pool,
	}, nil
}

// ClientTLSConfig builds a TLS 1.3 client configuration presenting a worker certificate.
func ClientTLSConfig(caFile, certFile, keyFile string) (*tls.Config, error) {
	pool, err := loadCAPool(caFile)
	if err != nil {
		return nil, err
	}
	cert, err := tls.LoadX509KeyPair(certFile, keyFile)
	if err != nil {
		return nil, fmt.Errorf("load client keypair: %w", err)
	}
	return &tls.Config{
		MinVersion:   tls.VersionTLS13,
		RootCAs:      pool,
		Certificates: []tls.Certificate{cert},
	}, nil
}

// Middleware binds verified client certificate CNs to configured principal policies.
func Middleware(principals map[string]config.PrincipalConfig, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.TLS == nil || len(r.TLS.VerifiedChains) == 0 || len(r.TLS.VerifiedChains[0]) == 0 {
			http.Error(w, "client certificate required", http.StatusForbidden)
			return
		}
		leaf := r.TLS.VerifiedChains[0][0]
		cn := leaf.Subject.CommonName
		policy, ok := principals[cn]
		if !ok || !policy.Enabled {
			http.Error(w, "unauthorized client principal", http.StatusForbidden)
			return
		}
		if len(policy.AllowedCertSHA256) > 0 {
			sum := sha256.Sum256(leaf.Raw)
			fp := hex.EncodeToString(sum[:])
			if !slices.Contains(policy.AllowedCertSHA256, fp) {
				http.Error(w, "client certificate fingerprint not allowed", http.StatusForbidden)
				return
			}
		}
		caller := Caller{
			ID:     config.MTLSRequesterID(cn),
			CN:     cn,
			Remote: true,
			Policy: policy,
		}
		next.ServeHTTP(w, r.WithContext(WithCaller(r.Context(), caller)))
	})
}
