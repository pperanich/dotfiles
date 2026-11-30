package web

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"html/template"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/peercred"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/store"
)

var statusBanners = map[string]string{
	"approved": "Approved and minted scoped token.",
	"rejected": "Rejected with feedback.",
	"revoked":  "Lease revoked.",
}

type Server struct {
	cfg           *config.Config
	store         *store.Store
	csrfSecret    []byte
	allowedOrigin string
	tmpl          *template.Template
}

func New(cfg *config.Config, st *store.Store) (*Server, error) {
	raw, err := os.ReadFile(cfg.CSRFSecretFile)
	if err != nil {
		return nil, fmt.Errorf("read csrf secret: %w", err)
	}
	secret := strings.TrimSpace(string(raw))
	if len(secret) < 16 {
		return nil, fmt.Errorf("csrf secret must be at least 16 bytes")
	}
	var allowedOrigin string
	if cfg.PublicURL != "" {
		u, err := url.Parse(cfg.PublicURL)
		if err != nil || u.Scheme == "" || u.Host == "" {
			return nil, fmt.Errorf("invalid public_url %q", cfg.PublicURL)
		}
		allowedOrigin = strings.ToLower(u.Scheme + "://" + u.Host)
	}
	t, err := template.New("ui").Funcs(template.FuncMap{
		"fmtTime": func(ts time.Time) string { return ts.UTC().Format("2006-01-02 15:04:05 UTC") },
		"fmtTTL":  func(sec int) string { return (time.Duration(sec) * time.Second).String() },
	}).Parse(pageTemplate)
	if err != nil {
		return nil, err
	}
	return &Server{
		cfg:           cfg,
		store:         st,
		csrfSecret:    []byte(secret),
		allowedOrigin: allowedOrigin,
		tmpl:          t,
	}, nil
}

func (s *Server) csrfToken(action, id string) string {
	mac := hmac.New(sha256.New, s.csrfSecret)
	mac.Write([]byte(action + ":" + id))
	return hex.EncodeToString(mac.Sum(nil))
}

func (s *Server) verifyCSRF(action, id, provided string) bool {
	if provided == "" {
		return false
	}
	expected := s.csrfToken(action, id)
	return hmac.Equal([]byte(expected), []byte(provided))
}

func (s *Server) verifySameOrigin(r *http.Request) bool {
	if sfs := strings.ToLower(strings.TrimSpace(r.Header.Get("Sec-Fetch-Site"))); sfs != "" {
		if sfs != "same-origin" && sfs != "none" {
			return false
		}
	}
	if origin := strings.ToLower(strings.TrimSpace(r.Header.Get("Origin"))); origin != "" && s.allowedOrigin != "" {
		if origin != s.allowedOrigin {
			return false
		}
	}
	return true
}

func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("ok\n"))
	})
	mux.HandleFunc("/", s.handleIndex)
	mux.HandleFunc("/requests/", s.handleRequest)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// Enforce peer UID on the Unix socket so hermes can never reach the review UI directly.
		uid, ok := peercred.FromContext(r.Context())
		if !ok || !s.cfg.IsWebAllowedUID(uid) {
			http.Error(w, "forbidden peer UID", http.StatusForbidden)
			return
		}
		w.Header().Set("X-Frame-Options", "DENY")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Referrer-Policy", "no-referrer")
		w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'")
		mux.ServeHTTP(w, r)
	})
}

type viewItem struct {
	Req          store.Request
	ApproveCSRF  string
	RejectCSRF   string
	RevokeCSRF   string
	TTLOptions   []int
	RemainingStr string
}

type pageData struct {
	Title    string
	Banner   string
	ErrorMsg string
	Focused  *viewItem
	Pending  []viewItem
	Active   []viewItem
	History  []viewItem
}

func (s *Server) toView(r store.Request) viewItem {
	ttlOpts := []int{300, 600, 900, 1800, 3600}
	var filtered []int
	for _, opt := range ttlOpts {
		if opt <= r.RequestedTTLSec && opt <= s.cfg.MaxTTLSec {
			filtered = append(filtered, opt)
		}
	}
	if len(filtered) == 0 || filtered[len(filtered)-1] != r.RequestedTTLSec {
		filtered = append(filtered, r.RequestedTTLSec)
	}
	rem := ""
	if r.Status == store.StatusApproved && r.ExpiresAt != nil {
		d := time.Until(*r.ExpiresAt).Truncate(time.Second)
		if d < 0 {
			d = 0
		}
		rem = d.String()
	}
	return viewItem{
		Req:          r,
		ApproveCSRF:  s.csrfToken("approve", r.ID),
		RejectCSRF:   s.csrfToken("reject", r.ID),
		RevokeCSRF:   s.csrfToken("revoke", r.ID),
		TTLOptions:   filtered,
		RemainingStr: rem,
	}
}

func (s *Server) render(w http.ResponseWriter, status int, data pageData) {
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.WriteHeader(status)
	_ = s.tmpl.Execute(w, data)
}

func (s *Server) renderError(w http.ResponseWriter, status int, id, msg string) {
	var focused *viewItem
	if id != "" {
		if req, err := s.store.Get(id); err == nil {
			v := s.toView(*req)
			focused = &v
		}
	}
	s.render(w, status, pageData{Title: "Error", ErrorMsg: msg, Focused: focused})
}

func (s *Server) handleIndex(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path != "/" {
		http.NotFound(w, r)
		return
	}
	data := pageData{
		Title:  "Git Token Broker",
		Banner: statusBanners[r.URL.Query().Get("status")],
	}
	for _, req := range s.store.List() {
		item := s.toView(req)
		switch req.Status {
		case store.StatusPending:
			data.Pending = append(data.Pending, item)
		case store.StatusApproved:
			data.Active = append(data.Active, item)
		default:
			if len(data.History) < 25 {
				data.History = append(data.History, item)
			}
		}
	}
	s.render(w, http.StatusOK, data)
}

func (s *Server) handleRequest(w http.ResponseWriter, r *http.Request) {
	tail := strings.TrimPrefix(r.URL.Path, "/requests/")
	parts := strings.Split(tail, "/")
	id := parts[0]
	if id == "" {
		http.NotFound(w, r)
		return
	}
	if len(parts) == 1 && r.Method == http.MethodGet {
		req, err := s.store.Get(id)
		if err != nil {
			http.NotFound(w, r)
			return
		}
		item := s.toView(*req)
		s.render(w, http.StatusOK, pageData{
			Title:   "Review Request " + id,
			Banner:  statusBanners[r.URL.Query().Get("status")],
			Focused: &item,
		})
		return
	}
	if len(parts) != 2 || r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	if !s.verifySameOrigin(r) {
		http.Error(w, "cross-origin POST blocked", http.StatusForbidden)
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 1<<16)
	if err := r.ParseForm(); err != nil {
		s.renderError(w, http.StatusBadRequest, id, "Invalid or oversized form submission.")
		return
	}
	action := parts[1]
	// Read CSRF strictly from POST body, never URL query parameters.
	if !s.verifyCSRF(action, id, r.PostFormValue("csrf")) {
		http.Error(w, "invalid CSRF token", http.StatusForbidden)
		return
	}

	switch action {
	case "approve":
		approvedPerms := map[string]string{}
		for key, vals := range r.PostForm {
			if strings.HasPrefix(key, "perm_") && len(vals) > 0 && vals[0] != "" && vals[0] != "none" {
				approvedPerms[strings.TrimPrefix(key, "perm_")] = vals[0]
			}
		}
		if len(approvedPerms) == 0 {
			s.renderError(w, http.StatusBadRequest, id, "Select at least one permission or reject the request.")
			return
		}
		ttlSec, err := strconv.Atoi(strings.TrimSpace(r.PostFormValue("ttl_seconds")))
		if err != nil || ttlSec <= 0 {
			s.renderError(w, http.StatusBadRequest, id, "Invalid TTL selection.")
			return
		}
		note := strings.TrimSpace(r.PostFormValue("note"))
		if _, err := s.store.Approve(r.Context(), id, approvedPerms, ttlSec, note, "web-ui"); err != nil {
			s.renderError(w, http.StatusBadRequest, id, err.Error())
			return
		}
		http.Redirect(w, r, "/requests/"+url.PathEscape(id)+"?status=approved", http.StatusSeeOther)
	case "reject":
		reason := strings.TrimSpace(r.PostFormValue("reason"))
		if _, err := s.store.Reject(id, reason, "web-ui"); err != nil {
			s.renderError(w, http.StatusBadRequest, id, err.Error())
			return
		}
		http.Redirect(w, r, "/requests/"+url.PathEscape(id)+"?status=rejected", http.StatusSeeOther)
	case "revoke":
		if _, err := s.store.Revoke(r.Context(), id, "web-ui"); err != nil {
			s.renderError(w, http.StatusBadRequest, id, err.Error())
			return
		}
		http.Redirect(w, r, "/?status=revoked", http.StatusSeeOther)
	default:
		http.NotFound(w, r)
	}
}

const pageTemplate = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{.Title}}</title>
<style>
  :root { color-scheme: dark; --bg:#0f1117; --card:#181c26; --border:#2b3245; --fg:#e6edf3; --muted:#9aa4b8; --ok:#3fb950; --warn:#d29922; --bad:#f85149; --accent:#58a6ff; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background:var(--bg); color:var(--fg); max-width:880px; margin:2rem auto; padding:0 1rem; line-height:1.5; }
  a { color:var(--accent); text-decoration:none; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:1rem 1.25rem; margin:1rem 0; }
  .badge { display:inline-block; padding:.15rem .5rem; border-radius:999px; font-size:.8rem; font-weight:600; text-transform:uppercase; }
  .pending { background:#3a2f0b; color:var(--warn); }
  .approved { background:#122e1a; color:var(--ok); }
  .rejected, .revoked, .expired { background:#331517; color:var(--bad); }
  .meta { color:var(--muted); font-size:.9rem; }
  .row { display:flex; gap:.75rem; flex-wrap:wrap; align-items:center; margin:.5rem 0; }
  input, select, textarea, button { background:#10141e; color:var(--fg); border:1px solid var(--border); border-radius:6px; padding:.45rem .65rem; font:inherit; }
  button { cursor:pointer; font-weight:600; }
  button.approve { background:#1f6feb; border-color:#388bfd; }
  button.reject, button.revoke { background:#9e2a2b; border-color:#f85149; }
  .banner { background:#122e1a; border:1px solid var(--ok); padding:.65rem 1rem; border-radius:8px; margin-bottom:1rem; }
  .error { background:#331517; border:1px solid var(--bad); padding:.65rem 1rem; border-radius:8px; margin-bottom:1rem; }
  code { background:#10141e; padding:.1rem .35rem; border-radius:4px; }
</style>
</head>
<body>
<header class="row" style="justify-content:space-between">
  <h1 style="margin:0"><a href="/">Git Token Broker</a></h1>
  <span class="meta">Human-approved scoped credentials</span>
</header>
{{if .Banner}}<div class="banner">{{.Banner}}</div>{{end}}
{{if .ErrorMsg}}<div class="error">{{.ErrorMsg}}</div>{{end}}

{{if .Focused}}
  {{$item := .Focused}}
  <p><a href="/">&larr; All requests</a></p>
  <div class="card">
    <div class="row" style="justify-content:space-between">
      <strong>{{$item.Req.Forge}} / {{$item.Req.Repo}}</strong>
      <span class="badge {{$item.Req.Status}}">{{$item.Req.Status}}</span>
    </div>
    <p>{{$item.Req.Reason}}</p>
    <p class="meta">ID: <code>{{$item.Req.ID}}</code>{{if $item.Req.BranchHint}} &middot; Branch: <code>{{$item.Req.BranchHint}}</code>{{end}} &middot; Created {{fmtTime $item.Req.CreatedAt}}</p>
    {{if eq $item.Req.Status "pending"}}
      <form method="post" action="/requests/{{$item.Req.ID}}/approve" class="card">
        <input type="hidden" name="csrf" value="{{$item.ApproveCSRF}}">
        <strong>Approve or Narrow Grant</strong>
        {{range $k, $v := $item.Req.RequestedPermissions}}
          <div class="row">
            <label style="min-width:140px"><code>{{$k}}</code> (requested: {{$v}})</label>
            <select name="perm_{{$k}}">
              {{if eq $v "write"}}<option value="write" selected>write</option>{{end}}
              <option value="read"{{if eq $v "read"}} selected{{end}}>read</option>
              <option value="none">omit</option>
            </select>
          </div>
        {{end}}
        <div class="row">
          <label>TTL:</label>
          <select name="ttl_seconds">
            {{range $item.TTLOptions}}<option value="{{.}}"{{if eq . $item.Req.RequestedTTLSec}} selected{{end}}>{{fmtTTL .}}</option>{{end}}
          </select>
          <input type="text" name="note" placeholder="Optional note for Hermes" style="flex:1">
          <button class="approve" type="submit">Approve &amp; Mint Token</button>
        </div>
      </form>
      <form method="post" action="/requests/{{$item.Req.ID}}/reject" class="row">
        <input type="hidden" name="csrf" value="{{$item.RejectCSRF}}">
        <input type="text" name="reason" required placeholder="Feedback for Hermes (e.g. split PR, push to feature branch)" style="flex:1">
        <button class="reject" type="submit">Reject with Feedback</button>
      </form>
    {{else if eq $item.Req.Status "approved"}}
      <p class="meta">
        Approved: {{range $k, $v := $item.Req.ApprovedPermissions}}<code>{{$k}}:{{$v}}</code> {{end}}
        &middot; Expires in {{$item.RemainingStr}} &middot; Redeemed: {{$item.Req.TokenRedeemed}} &middot; Fingerprint: <code>{{$item.Req.TokenFingerprint}}</code>
      </p>
      {{if $item.Req.Feedback}}<p><strong>Note:</strong> {{$item.Req.Feedback}}</p>{{end}}
      <form method="post" action="/requests/{{$item.Req.ID}}/revoke">
        <input type="hidden" name="csrf" value="{{$item.RevokeCSRF}}">
        <button class="revoke" type="submit">Revoke Now</button>
      </form>
    {{else}}
      {{if $item.Req.Feedback}}<p><strong>Feedback:</strong> {{$item.Req.Feedback}}</p>{{end}}
    {{end}}
  </div>
{{else}}
  <h2>Pending Approval ({{len .Pending}})</h2>
  {{if not .Pending}}<p class="meta">No pending requests.</p>{{end}}
  {{range .Pending}}
    <div class="card">
      <div class="row" style="justify-content:space-between">
        <a href="/requests/{{.Req.ID}}"><strong>{{.Req.Forge}} / {{.Req.Repo}}</strong></a>
        <span class="badge pending">pending</span>
      </div>
      <p>{{.Req.Reason}}</p>
      <p class="meta">
        Permissions: {{range $k, $v := .Req.RequestedPermissions}}<code>{{$k}}:{{$v}}</code> {{end}}
        &middot; TTL: {{fmtTTL .Req.RequestedTTLSec}}
        {{if .Req.BranchHint}}&middot; Branch: <code>{{.Req.BranchHint}}</code>{{end}}
      </p>
      <p><a href="/requests/{{.Req.ID}}">Review / Approve / Narrow / Reject &rarr;</a></p>
    </div>
  {{end}}

  <h2>Active Leases ({{len .Active}})</h2>
  {{if not .Active}}<p class="meta">No active leases.</p>{{end}}
  {{range .Active}}
    <div class="card row" style="justify-content:space-between">
      <div>
        <a href="/requests/{{.Req.ID}}"><strong>{{.Req.Forge}} / {{.Req.Repo}}</strong></a>
        <div class="meta">Remaining: {{.RemainingStr}} &middot; Redeemed: {{.Req.TokenRedeemed}} &middot; {{range $k, $v := .Req.ApprovedPermissions}}<code>{{$k}}:{{$v}}</code> {{end}}</div>
      </div>
      <form method="post" action="/requests/{{.Req.ID}}/revoke">
        <input type="hidden" name="csrf" value="{{.RevokeCSRF}}">
        <button class="revoke" type="submit">Revoke</button>
      </form>
    </div>
  {{end}}

  <h2>Recent Decisions</h2>
  {{if not .History}}<p class="meta">No history yet.</p>{{end}}
  {{range .History}}
    <div class="card">
      <div class="row" style="justify-content:space-between">
        <a href="/requests/{{.Req.ID}}"><strong>{{.Req.Forge}} / {{.Req.Repo}}</strong></a>
        <span class="badge {{.Req.Status}}">{{.Req.Status}}</span>
      </div>
      <div class="meta">{{.Req.Reason}}{{if .Req.Feedback}} &mdash; <em>{{.Req.Feedback}}</em>{{end}}</div>
    </div>
  {{end}}
{{end}}
</body>
</html>`
