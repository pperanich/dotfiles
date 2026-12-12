package giteaproxy

import (
	"fmt"
	"io"
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"
	"regexp"
	"strings"
	"time"
)

const maxAPIBodyBytes = 1 << 20

var numericSegment = regexp.MustCompile(`^[0-9]+$`)

// Lease represents an active, unexpired Gitea broker grant bound to one repository and permission set.
type Lease struct {
	Repo                  string
	Permissions           map[string]string
	ExpiresAt             time.Time
	RequesterID           string
	BranchGuard           bool
	ProtectedRefs         []string
	AutoMergeBaseBranches []string
	DenyBranchDelete      bool
}

// LookupFunc resolves a broker-local proxy token to its currently active Lease.
type LookupFunc func(rawToken string) (Lease, bool)

// CallerFunc extracts the verified requester ID for binding mTLS proxy requests to their lease.
type CallerFunc func(r *http.Request) (string, bool)

type Proxy struct {
	upstream       *url.URL
	proxyOrigin    *url.URL
	botUser        string
	botPass        string
	lookup         LookupFunc
	callerID       CallerFunc
	rp             *httputil.ReverseProxy
	artifactClient *http.Client
}

// SetCallerFunc enforces that each request's verified principal owns the presented lease token.
func (p *Proxy) SetCallerFunc(fn CallerFunc) {
	p.callerID = fn
}

func New(upstreamBase, proxyOrigin, botUser, botPass string, lookup LookupFunc) (*Proxy, error) {
	up, err := url.Parse(strings.TrimRight(upstreamBase, "/"))
	if err != nil || up.Scheme == "" || up.Host == "" {
		return nil, fmt.Errorf("invalid gitea upstream URL %q", upstreamBase)
	}
	po, err := url.Parse(strings.TrimRight(proxyOrigin, "/"))
	if err != nil || po.Scheme == "" || po.Host == "" {
		return nil, fmt.Errorf("invalid gitea proxy origin %q", proxyOrigin)
	}
	p := &Proxy{
		upstream:    up,
		proxyOrigin: po,
		botUser:     botUser,
		botPass:     botPass,
		lookup:      lookup,
		artifactClient: &http.Client{
			Timeout: 5 * time.Minute,
			CheckRedirect: func(*http.Request, []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
	}
	p.rp = &httputil.ReverseProxy{
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(up)
			pr.Out.Host = up.Host
			pr.Out.Header.Del("Cookie")
			pr.Out.Header.Del("Authorization")
			pr.Out.Header.Del("X-HTTP-Method-Override")
			pr.Out.Header.Del("X-Method-Override")
			pr.Out.SetBasicAuth(p.botUser, p.botPass)
		},
		ModifyResponse: p.modifyResponse,
	}
	return p, nil
}

func (p *Proxy) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	token, present := extractToken(r)
	if !present {
		w.Header().Set("WWW-Authenticate", `Basic realm="git-token-broker"`)
		http.Error(w, "authentication required", http.StatusUnauthorized)
		return
	}
	lease, ok := p.lookup(token)
	if !ok {
		w.Header().Set("WWW-Authenticate", `Basic realm="git-token-broker"`)
		http.Error(w, "invalid, revoked, or expired broker lease", http.StatusUnauthorized)
		return
	}
	if p.callerID != nil {
		caller, ok := p.callerID(r)
		if !ok || lease.RequesterID == "" || lease.RequesterID != caller {
			http.Error(w, "broker lease belongs to a different principal", http.StatusForbidden)
			return
		}
	}
	isAPI, isReceivePack, err := authorizeRequest(r, lease)
	if err != nil {
		log.Printf("giteaproxy: denied %s %s caller=%s repo=%s: %v", r.Method, r.URL.Path, lease.RequesterID, lease.Repo, err)
		http.Error(w, err.Error(), http.StatusForbidden)
		return
	}
	if isReceivePack && lease.BranchGuard {
		if err := inspectReceivePack(r, lease); err != nil {
			log.Printf("giteaproxy: denied %s %s caller=%s repo=%s: %v", r.Method, r.URL.Path, lease.RequesterID, lease.Repo, err)
			http.Error(w, err.Error(), http.StatusForbidden)
			return
		}
	}
	if isAPI && isArtifactZipPath(r.URL.Path, lease.Repo) {
		p.serveArtifactZip(w, r)
		return
	}
	if isAPI && r.Method == http.MethodPost {
		if prNum, ok := isPullMergePath(r.URL.Path, lease.Repo); ok {
			p.serveIntegrationMerge(w, r, lease, prNum)
			return
		}
	}
	if isAPI && r.Body != nil {
		r.Body = http.MaxBytesReader(w, r.Body, maxAPIBodyBytes)
	}
	p.rp.ServeHTTP(w, r)
}

// serveArtifactZip follows at most one same-origin upstream redirect so signed blob URLs stay private.
func (p *Proxy) serveArtifactZip(w http.ResponseWriter, r *http.Request) {
	firstURL := p.upstream.ResolveReference(&url.URL{Path: r.URL.Path, RawQuery: r.URL.RawQuery})
	req1, err := http.NewRequestWithContext(r.Context(), r.Method, firstURL.String(), nil)
	if err != nil {
		http.Error(w, "invalid artifact request", http.StatusBadRequest)
		return
	}
	req1.SetBasicAuth(p.botUser, p.botPass)
	if acc := r.Header.Get("Accept"); acc != "" {
		req1.Header.Set("Accept", acc)
	}
	resp, err := p.artifactClient.Do(req1)
	if err != nil {
		http.Error(w, "upstream artifact request failed", http.StatusBadGateway)
		return
	}
	if isRedirectStatus(resp.StatusCode) {
		loc := resp.Header.Get("Location")
		_ = resp.Body.Close()
		target, err := p.resolveSameOriginRedirect(loc)
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadGateway)
			return
		}
		req2, err := http.NewRequestWithContext(r.Context(), r.Method, target.String(), nil)
		if err != nil {
			http.Error(w, "invalid artifact redirect", http.StatusBadGateway)
			return
		}
		req2.SetBasicAuth(p.botUser, p.botPass)
		resp, err = p.artifactClient.Do(req2)
		if err != nil {
			http.Error(w, "upstream artifact download failed", http.StatusBadGateway)
			return
		}
		if isRedirectStatus(resp.StatusCode) {
			_ = resp.Body.Close()
			http.Error(w, "upstream artifact redirect chain blocked", http.StatusBadGateway)
			return
		}
	}
	defer resp.Body.Close()
	for _, hdr := range []string{"Content-Type", "Content-Length", "Content-Disposition", "ETag", "Last-Modified"} {
		if v := resp.Header.Get(hdr); v != "" {
			w.Header().Set(hdr, v)
		}
	}
	w.WriteHeader(resp.StatusCode)
	if r.Method != http.MethodHead {
		_, _ = io.Copy(w, resp.Body)
	}
}

func isRedirectStatus(code int) bool {
	return code == http.StatusMovedPermanently || code == http.StatusFound ||
		code == http.StatusSeeOther || code == http.StatusTemporaryRedirect || code == http.StatusPermanentRedirect
}

func (p *Proxy) resolveSameOriginRedirect(loc string) (*url.URL, error) {
	if loc == "" {
		return nil, fmt.Errorf("missing upstream artifact redirect location")
	}
	parsed, err := url.Parse(loc)
	if err != nil {
		return nil, fmt.Errorf("invalid upstream artifact redirect location")
	}
	if !parsed.IsAbs() && parsed.Host == "" {
		return p.upstream.ResolveReference(parsed), nil
	}
	if strings.EqualFold(parsed.Scheme, p.upstream.Scheme) && strings.EqualFold(parsed.Host, p.upstream.Host) {
		return parsed, nil
	}
	return nil, fmt.Errorf("blocked upstream artifact redirect to external host %q", parsed.Host)
}

func (p *Proxy) modifyResponse(resp *http.Response) error {
	// Never leak upstream Gitea session or CSRF cookies to hermes.
	resp.Header.Del("Set-Cookie")

	loc := resp.Header.Get("Location")
	if loc == "" {
		return nil
	}
	parsed, err := url.Parse(loc)
	if err != nil {
		return fmt.Errorf("invalid upstream redirect location")
	}
	// Only pure relative paths (empty scheme AND empty host) pass through untouched;
	// protocol-relative redirects (//evil.example/...) carry a non-empty Host and are blocked.
	if !parsed.IsAbs() && parsed.Host == "" {
		return nil
	}
	if strings.EqualFold(parsed.Scheme, p.upstream.Scheme) && strings.EqualFold(parsed.Host, p.upstream.Host) {
		parsed.Scheme = p.proxyOrigin.Scheme
		parsed.Host = p.proxyOrigin.Host
		resp.Header.Set("Location", parsed.String())
		return nil
	}
	resp.Header.Del("Location")
	return fmt.Errorf("blocked upstream redirect to external host %q", parsed.Host)
}

func extractToken(r *http.Request) (string, bool) {
	if _, pass, ok := r.BasicAuth(); ok && pass != "" {
		return pass, true
	}
	auth := strings.TrimSpace(r.Header.Get("Authorization"))
	if auth == "" {
		return "", false
	}
	for _, prefix := range []string{"Bearer ", "token "} {
		if len(auth) > len(prefix) && strings.EqualFold(auth[:len(prefix)], prefix) {
			tok := strings.TrimSpace(auth[len(prefix):])
			return tok, tok != ""
		}
	}
	return "", false
}

func hasRawTraversal(rawPath string) bool {
	lower := strings.ToLower(rawPath)
	for _, bad := range []string{"..", "%2e", "%2f", "%5c", "\\", "//", "\x00"} {
		if strings.Contains(lower, bad) {
			return true
		}
	}
	return false
}

func hasRead(perms map[string]string, key string) bool {
	v := perms[key]
	return v == "read" || v == "write"
}

func hasWrite(perms map[string]string, key string) bool {
	return perms[key] == "write"
}

// authorizeRequest validates path, query, and method against lease scope; returns (isAPI, isReceivePack, err).
func authorizeRequest(r *http.Request, lease Lease) (bool, bool, error) {
	rawPath := r.URL.EscapedPath()
	if hasRawTraversal(rawPath) || hasRawTraversal(r.URL.Path) {
		return false, false, fmt.Errorf("disallowed path encoding or traversal")
	}
	path := r.URL.Path
	gitPrefixDot := "/" + lease.Repo + ".git/"
	gitPrefixPlain := "/" + lease.Repo + "/"
	apiRepo := "/api/v1/repos/" + lease.Repo

	// 1. Git Smart HTTP strictly scoped to the approved repository (with or without .git suffix).
	var sub string
	isGitPath := false
	if strings.HasPrefix(path, gitPrefixDot) {
		sub = strings.TrimPrefix(path, gitPrefixDot)
		isGitPath = true
	} else if strings.HasPrefix(path, gitPrefixPlain) {
		sub = strings.TrimPrefix(path, gitPrefixPlain)
		isGitPath = true
	}
	if isGitPath {
		switch sub {
		case "info/refs":
			if r.Method != http.MethodGet && r.Method != http.MethodHead {
				return false, false, fmt.Errorf("method %s not allowed on info/refs", r.Method)
			}
			q, err := url.ParseQuery(r.URL.RawQuery)
			if err != nil {
				return false, false, fmt.Errorf("malformed query on info/refs")
			}
			services := q["service"]
			if len(services) != 1 {
				return false, false, fmt.Errorf("expected exactly one service query parameter")
			}
			switch services[0] {
			case "git-upload-pack":
				if !hasRead(lease.Permissions, "contents") {
					return false, false, fmt.Errorf("lease lacks contents:read for git-upload-pack")
				}
				return false, false, nil
			case "git-receive-pack":
				if !hasWrite(lease.Permissions, "contents") {
					return false, false, fmt.Errorf("lease lacks contents:write for git-receive-pack")
				}
				return false, false, nil
			default:
				return false, false, fmt.Errorf("unsupported git service %q", services[0])
			}
		case "git-upload-pack":
			if r.Method != http.MethodPost {
				return false, false, fmt.Errorf("method %s not allowed on git-upload-pack", r.Method)
			}
			if !hasRead(lease.Permissions, "contents") {
				return false, false, fmt.Errorf("lease lacks contents:read for git-upload-pack")
			}
			return false, false, nil
		case "git-receive-pack":
			if r.Method != http.MethodPost {
				return false, false, fmt.Errorf("method %s not allowed on git-receive-pack", r.Method)
			}
			if !hasWrite(lease.Permissions, "contents") {
				return false, false, fmt.Errorf("lease lacks contents:write for git-receive-pack")
			}
			return false, true, nil
		default:
			return false, false, fmt.Errorf("disallowed git path %q", sub)
		}
	}

	// 2. Repo-scoped Gitea REST API with explicit subpath/method allowlists.
	if path == apiRepo {
		if r.Method == http.MethodGet || r.Method == http.MethodHead {
			return true, false, nil
		}
		return true, false, fmt.Errorf("write access to repository metadata is forbidden")
	}

	if path == apiRepo+"/pulls" || strings.HasPrefix(path, apiRepo+"/pulls/") {
		return true, false, authorizePullsAPI(r.Method, strings.TrimPrefix(path, apiRepo+"/pulls"), lease)
	}

	if path == apiRepo+"/issues" || strings.HasPrefix(path, apiRepo+"/issues/") {
		return true, false, authorizeIssuesAPI(r.Method, strings.TrimPrefix(path, apiRepo+"/issues"), lease.Permissions)
	}

	if strings.HasPrefix(path, apiRepo+"/actions/") {
		return true, false, authorizeActionsAPI(r.Method, strings.TrimPrefix(path, apiRepo+"/actions"), lease.Permissions)
	}

	if strings.HasPrefix(path, apiRepo+"/statuses/") {
		return true, false, authorizeStatusesAPI(r.Method, strings.TrimPrefix(path, apiRepo+"/statuses"), lease.Permissions)
	}

	if path == apiRepo+"/commits" || strings.HasPrefix(path, apiRepo+"/commits/") {
		return true, false, authorizeCommitsAPI(r.Method, strings.TrimPrefix(path, apiRepo+"/commits"), lease.Permissions)
	}

	if strings.HasPrefix(path, apiRepo+"/git/commits/") {
		return true, false, authorizeGitCommitsAPI(r.Method, strings.TrimPrefix(path, apiRepo+"/git/commits"), lease.Permissions)
	}

	return false, false, fmt.Errorf("path %q outside approved repo %q scope", path, lease.Repo)
}

func authorizePullsAPI(method, tail string, lease Lease) error {
	perms := lease.Permissions
	if method == http.MethodGet || method == http.MethodHead {
		if !hasRead(perms, "pull_requests") {
			return fmt.Errorf("lease lacks pull_requests:read")
		}
		return nil
	}
	if !hasWrite(perms, "pull_requests") {
		return fmt.Errorf("lease lacks pull_requests:write")
	}
	// Explicit write allowlist: never allow /pulls/{n}/merge; require contents:write for /update.
	if tail == "" {
		if method == http.MethodPost {
			return nil
		}
		return fmt.Errorf("method %s not allowed on /pulls", method)
	}
	segs := strings.Split(strings.TrimPrefix(tail, "/"), "/")
	if len(segs) == 1 && numericSegment.MatchString(segs[0]) {
		if method == http.MethodPatch {
			return nil
		}
		return fmt.Errorf("method %s not allowed on /pulls/{n}", method)
	}
	if len(segs) == 2 && numericSegment.MatchString(segs[0]) {
		switch segs[1] {
		case "reviews":
			if method == http.MethodPost {
				return nil
			}
		case "requested_reviewers":
			if method == http.MethodPost || method == http.MethodDelete {
				return nil
			}
		case "update":
			if method == http.MethodPost {
				if lease.BranchGuard {
					return fmt.Errorf("updating a PR branch via API is forbidden on branch-guarded leases; rebase locally and push")
				}
				if !hasWrite(perms, "contents") {
					return fmt.Errorf("updating a PR branch requires contents:write")
				}
				return nil
			}
		case "merge":
			if method == http.MethodPost && len(lease.AutoMergeBaseBranches) > 0 {
				return nil
			}
			return fmt.Errorf("merging pull requests via broker lease is forbidden")
		}
	}
	return fmt.Errorf("disallowed pull request mutation %s /pulls%s", method, tail)
}

func authorizeIssuesAPI(method, tail string, perms map[string]string) error {
	if method == http.MethodGet || method == http.MethodHead {
		if !hasRead(perms, "issues") {
			return fmt.Errorf("lease lacks issues:read")
		}
		return nil
	}
	if !hasWrite(perms, "issues") {
		return fmt.Errorf("lease lacks issues:write")
	}
	if tail == "" {
		if method == http.MethodPost {
			return nil
		}
		return fmt.Errorf("method %s not allowed on /issues", method)
	}
	segs := strings.Split(strings.TrimPrefix(tail, "/"), "/")
	if len(segs) == 1 && numericSegment.MatchString(segs[0]) && method == http.MethodPatch {
		return nil
	}
	if len(segs) == 2 && numericSegment.MatchString(segs[0]) {
		switch segs[1] {
		case "comments", "labels":
			if method == http.MethodPost {
				return nil
			}
		}
	}
	return fmt.Errorf("disallowed issue mutation %s /issues%s", method, tail)
}
