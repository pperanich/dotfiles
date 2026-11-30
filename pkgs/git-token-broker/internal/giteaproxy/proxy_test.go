package giteaproxy

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestGiteaProxyScopeAndPermissionEnforcement(t *testing.T) {
	var lastAuthUser, lastAuthPass, lastPath string
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		lastAuthUser, lastAuthPass, _ = r.BasicAuth()
		lastPath = r.URL.Path
		w.Header().Add("Set-Cookie", "i_like_gitea=secret_session; HttpOnly")
		if r.URL.Path == "/pperanich/feed-me.git/info/refs" {
			switch r.URL.Query().Get("redir") {
			case "same":
				http.Redirect(w, r, "http://"+r.Host+"/pperanich/feed-me.git/info/refs?service=git-upload-pack", http.StatusFound)
				return
			case "evil":
				http.Redirect(w, r, "https://evil.example.test/steal", http.StatusFound)
				return
			case "protorel":
				w.Header().Set("Location", "//evil.example.test/steal")
				w.WriteHeader(http.StatusFound)
				return
			}
		}
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("ok"))
	}))
	defer upstream.Close()

	leases := map[string]Lease{
		"gtb_write": {
			Repo:        "pperanich/feed-me",
			Permissions: map[string]string{"contents": "write", "pull_requests": "write"},
			ExpiresAt:   time.Now().Add(time.Hour),
		},
		"gtb_pr_only": {
			Repo:        "pperanich/feed-me",
			Permissions: map[string]string{"pull_requests": "write"},
			ExpiresAt:   time.Now().Add(time.Hour),
		},
	}

	proxy, err := New(upstream.URL, "http://127.0.0.1:9486", "hermes-bot", "upstream-pass", func(tok string) (Lease, bool) {
		l, ok := leases[tok]
		return l, ok
	})
	if err != nil {
		t.Fatalf("New proxy: %v", err)
	}

	do := func(method, target, tok string) *httptest.ResponseRecorder {
		rec := httptest.NewRecorder()
		req := httptest.NewRequest(method, target, nil)
		if tok != "" {
			req.SetBasicAuth("git-broker", tok)
		}
		proxy.ServeHTTP(rec, req)
		return rec
	}

	// 1. Missing auth challenges with WWW-Authenticate: Basic for Git Smart HTTP.
	rec := do(http.MethodGet, "/pperanich/feed-me.git/info/refs?service=git-receive-pack", "")
	if rec.Code != http.StatusUnauthorized || !strings.Contains(rec.Header().Get("WWW-Authenticate"), "Basic") {
		t.Fatalf("expected 401 Basic challenge, got %d %q", rec.Code, rec.Header().Get("WWW-Authenticate"))
	}

	// 2. Approved repo + contents:write succeeds, injects upstream bot creds, and strips Set-Cookie.
	rec = do(http.MethodPost, "/pperanich/feed-me.git/git-receive-pack", "gtb_write")
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 on approved push, got %d: %s", rec.Code, rec.Body.String())
	}
	if lastAuthUser != "hermes-bot" || lastAuthPass != "upstream-pass" || lastPath != "/pperanich/feed-me.git/git-receive-pack" {
		t.Fatalf("upstream saw unexpected auth/path: %q:%q %q", lastAuthUser, lastAuthPass, lastPath)
	}
	if rec.Header().Get("Set-Cookie") != "" {
		t.Fatalf("expected Set-Cookie stripped from proxied response, got %q", rec.Header().Get("Set-Cookie"))
	}

	// 3. Cross-repo, traversal, non-allowlisted mutations (merge/update without contents:write), LFS, and duplicate service params are blocked.
	for _, forbidden := range []struct {
		method, path, tok string
	}{
		{http.MethodPost, "/pperanich/dotfiles.git/git-receive-pack", "gtb_write"},
		{http.MethodGet, "/pperanich/dotfiles.git/info/refs?service=git-upload-pack", "gtb_write"},
		{http.MethodPost, "/pperanich/feed-me.git/../dotfiles.git/git-receive-pack", "gtb_write"},
		{http.MethodPost, "/pperanich/feed-me.git/%2e%2e/dotfiles.git/git-receive-pack", "gtb_write"},
		{http.MethodGet, "/pperanich/feed-me.git/info/refs?service=git-upload-pack&service=git-receive-pack", "gtb_write"},
		{http.MethodPost, "/pperanich/feed-me.git/info/lfs/objects/batch", "gtb_write"},
		{http.MethodGet, "/user/login", "gtb_write"},
		{http.MethodGet, "/api/v1/user", "gtb_write"},
		{http.MethodGet, "/api/v1/repos/pperanich/dotfiles/pulls", "gtb_write"},
		// pull_requests:write alone MUST NOT allow git push, PR merge, or PR branch update!
		{http.MethodGet, "/pperanich/feed-me.git/info/refs?service=git-receive-pack", "gtb_pr_only"},
		{http.MethodPost, "/pperanich/feed-me.git/git-receive-pack", "gtb_pr_only"},
		{http.MethodPost, "/api/v1/repos/pperanich/feed-me/pulls/7/merge", "gtb_pr_only"},
		{http.MethodPost, "/api/v1/repos/pperanich/feed-me/pulls/7/update", "gtb_pr_only"},
		// Even with contents:write + pull_requests:write, broker leases NEVER merge PRs!
		{http.MethodPost, "/api/v1/repos/pperanich/feed-me/pulls/7/merge", "gtb_write"},
		{http.MethodPost, "/api/v1/repos/pperanich/feed-me/issues", "gtb_pr_only"},
	} {
		rec = do(forbidden.method, forbidden.path, forbidden.tok)
		if rec.Code != http.StatusForbidden {
			t.Errorf("expected 403 for %s %s (%s), got %d", forbidden.method, forbidden.path, forbidden.tok, rec.Code)
		}
	}

	// 4. Explicit allowed PR mutations succeed (create PR, edit PR, review PR; update PR only with contents:write).
	for _, allowed := range []struct {
		method, path, tok string
	}{
		{http.MethodPost, "/api/v1/repos/pperanich/feed-me/pulls", "gtb_pr_only"},
		{http.MethodPatch, "/api/v1/repos/pperanich/feed-me/pulls/7", "gtb_pr_only"},
		{http.MethodPost, "/api/v1/repos/pperanich/feed-me/pulls/7/reviews", "gtb_pr_only"},
		{http.MethodPost, "/api/v1/repos/pperanich/feed-me/pulls/7/update", "gtb_write"},
	} {
		rec = do(allowed.method, allowed.path, allowed.tok)
		if rec.Code != http.StatusOK {
			t.Errorf("expected 200 for %s %s (%s), got %d: %s", allowed.method, allowed.path, allowed.tok, rec.Code, rec.Body.String())
		}
	}

	// 5. Same-host redirect rewritten to proxy origin; external & protocol-relative redirects blocked.
	rec = do(http.MethodGet, "/pperanich/feed-me.git/info/refs?service=git-upload-pack&redir=same", "gtb_write")
	if rec.Code != http.StatusFound || !strings.HasPrefix(rec.Header().Get("Location"), "http://127.0.0.1:9486/") {
		t.Fatalf("expected rewritten proxy redirect, got %d %q", rec.Code, rec.Header().Get("Location"))
	}
	for _, badRedir := range []string{"evil", "protorel"} {
		rec = do(http.MethodGet, "/pperanich/feed-me.git/info/refs?service=git-upload-pack&redir="+badRedir, "gtb_write")
		if rec.Code != http.StatusBadGateway {
			t.Fatalf("expected 502 blocking %s redirect, got %d", badRedir, rec.Code)
		}
	}

	// 6. Instant cutoff when lease is revoked.
	delete(leases, "gtb_write")
	rec = do(http.MethodPost, "/pperanich/feed-me.git/git-receive-pack", "gtb_write")
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 immediately after revocation, got %d", rec.Code)
	}
}
