package config

import (
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net"
	"net/url"
	"os"
	"regexp"
	"slices"
	"strings"
)

var repoSegmentPattern = regexp.MustCompile(`^[A-Za-z0-9_.-]+$`)

type Config struct {
	RequestSocket  string            `json:"request_socket,omitempty"`
	AdminSocket    string            `json:"admin_socket"`
	WebSocket      string            `json:"web_socket"`
	WebAllowedUIDs []uint32          `json:"web_allowed_uids,omitempty"`
	PublicURL      string            `json:"public_url"`
	StateDir       string            `json:"state_dir"`
	RequesterUID   uint32            `json:"requester_uid,omitempty"`
	AdminUIDs      []uint32          `json:"admin_uids"`
	CSRFSecretFile string            `json:"csrf_secret_file"`
	DefaultTTLSec  int               `json:"default_ttl_seconds"`
	MaxTTLSec      int               `json:"max_ttl_seconds"`
	RemoteMTLS     *RemoteMTLSConfig `json:"remote_mtls,omitempty"`
	WebAuth        *WebAuthConfig    `json:"web_auth,omitempty"`
	GitHub         *GitHubConfig     `json:"github,omitempty"`
	Gitea          *GiteaConfig      `json:"gitea,omitempty"`
}

type RemoteMTLSConfig struct {
	Enabled             bool                       `json:"enabled"`
	RequestListen       string                     `json:"request_listen"`
	GiteaProxyListen    string                     `json:"gitea_proxy_listen,omitempty"`
	GiteaProxyPublicURL string                     `json:"gitea_proxy_public_url,omitempty"`
	CAFile              string                     `json:"ca_file"`
	CertFile            string                     `json:"cert_file"`
	KeyFile             string                     `json:"key_file"`
	Principals          map[string]PrincipalConfig `json:"principals"`
}

type PrincipalConfig struct {
	Enabled            bool     `json:"enabled"`
	AllowedRepos       []string `json:"allowed_repos,omitempty"`
	AutoApproveRead    *bool    `json:"auto_approve_read,omitempty"`
	AutoApproveWrite   *bool    `json:"auto_approve_write,omitempty"`
	CanListAllMetadata bool     `json:"can_list_all_metadata,omitempty"`
	AllowedCertSHA256  []string `json:"allowed_cert_sha256,omitempty"`
}

type WebAuthConfig struct {
	Enabled           bool   `json:"enabled"`
	Username          string `json:"username,omitempty"`
	PasswordHashFile  string `json:"password_hash_file"`
	SessionSecretFile string `json:"session_secret_file"`
	TOTPSecretFile    string `json:"totp_secret_file,omitempty"`
	SessionTTLSec     int    `json:"session_ttl_seconds,omitempty"`
	IdleTTLSec        int    `json:"idle_ttl_seconds,omitempty"`
}

func LocalRequesterID(uid uint32) string {
	return fmt.Sprintf("local:uid:%d", uid)
}

func MTLSRequesterID(cn string) string {
	return "mtls:" + cn
}

type GitHubConfig struct {
	Enabled            bool                `json:"enabled"`
	APIBase            string              `json:"api_base,omitempty"`
	AppID              string              `json:"app_id"`
	InstallationID     int64               `json:"installation_id"`
	RepoInstallations  map[string]int64    `json:"repo_installations,omitempty"`
	PrivateKeyFile     string              `json:"private_key_file"`
	AllowedRepos       []string            `json:"allowed_repos"`
	AllowedPermissions map[string][]string `json:"allowed_permissions"`
	AutoApproveRead    bool                `json:"auto_approve_read,omitempty"`
}

type GiteaConfig struct {
	Enabled                     bool                `json:"enabled"`
	BaseURL                     string              `json:"base_url"`
	ProxyListen                 string              `json:"proxy_listen"`
	AllowInsecureHTTP           bool                `json:"allow_insecure_http,omitempty"`
	BotUsername                 string              `json:"bot_username"`
	BotPasswordFile             string              `json:"bot_password_file"`
	AllowedRepos                []string            `json:"allowed_repos"`
	AllowedPermissions          map[string][]string `json:"allowed_permissions"`
	AutoApproveRead             bool                `json:"auto_approve_read,omitempty"`
	ProtectedBranches           []string            `json:"protected_branches,omitempty"`
	IntegrationBranches         []string            `json:"integration_branches,omitempty"`
	AutoMergeRepos              []string            `json:"auto_merge_repos,omitempty"`
	AutoApproveBranchPush       bool                `json:"auto_approve_branch_push,omitempty"`
	AutoApprovePullRequests     bool                `json:"auto_approve_pull_requests,omitempty"`
	AutoApproveDenyBranchDelete *bool               `json:"auto_approve_deny_branch_delete,omitempty"`
}

func (g *GiteaConfig) DenyBranchDeleteEnabled() bool {
	if g == nil || g.AutoApproveDenyBranchDelete == nil {
		return true
	}
	return *g.AutoApproveDenyBranchDelete
}

func (g *GiteaConfig) ProtectedRefList() []string {
	if g == nil || len(g.ProtectedBranches) == 0 {
		return nil
	}
	refs := make([]string, 0, len(g.ProtectedBranches))
	for _, b := range g.ProtectedBranches {
		refs = append(refs, "refs/heads/"+b)
	}
	return refs
}

// PushProtectedBranches returns protected branches plus integration branches so direct pushes to dev are blocked.
func (g *GiteaConfig) PushProtectedBranches() []string {
	if g == nil {
		return nil
	}
	out := make([]string, 0, len(g.ProtectedBranches)+len(g.IntegrationBranches))
	seen := make(map[string]bool, len(g.ProtectedBranches)+len(g.IntegrationBranches))
	for _, list := range [][]string{g.ProtectedBranches, g.IntegrationBranches} {
		for _, b := range list {
			k := strings.ToLower(b)
			if !seen[k] {
				seen[k] = true
				out = append(out, b)
			}
		}
	}
	return out
}

// AutoMergeBaseBranchesForRepo returns integration base branches eligible for guarded PR auto-merge on repo.
func (g *GiteaConfig) AutoMergeBaseBranchesForRepo(repo string) []string {
	if g == nil || len(g.IntegrationBranches) == 0 || !slices.Contains(g.AutoMergeRepos, repo) {
		return nil
	}
	return slices.Clone(g.IntegrationBranches)
}

type AutoApproveKind string

const (
	AutoApproveNone     AutoApproveKind = ""
	AutoApproveRead     AutoApproveKind = "read"
	AutoApproveBranchPR AutoApproveKind = "branch-pr"
)

func Load(path string) (*Config, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read config: %w", err)
	}
	var cfg Config
	if err := json.Unmarshal(data, &cfg); err != nil {
		return nil, fmt.Errorf("parse config: %w", err)
	}
	if err := cfg.NormalizeAndValidate(); err != nil {
		return nil, err
	}
	return &cfg, nil
}

func IsValidRepo(repo string) bool {
	parts := strings.Split(repo, "/")
	if len(parts) != 2 {
		return false
	}
	for _, seg := range parts {
		if seg == "" || seg == "." || seg == ".." || !repoSegmentPattern.MatchString(seg) {
			return false
		}
	}
	return true
}

func (c *Config) NormalizeAndValidate() error {
	remoteEnabled := c.RemoteMTLS != nil && c.RemoteMTLS.Enabled
	if c.RequestSocket == "" && !remoteEnabled {
		return fmt.Errorf("request_socket or remote_mtls.enabled is required")
	}
	if c.RequestSocket != "" && c.RequesterUID == 0 {
		return fmt.Errorf("requester_uid must be a non-root UID when request_socket is set")
	}
	if c.DefaultTTLSec <= 0 {
		c.DefaultTTLSec = 900
	}
	if c.MaxTTLSec <= 0 {
		c.MaxTTLSec = 3600
	}
	if c.DefaultTTLSec > c.MaxTTLSec {
		return fmt.Errorf("default_ttl_seconds (%d) exceeds max_ttl_seconds (%d)", c.DefaultTTLSec, c.MaxTTLSec)
	}
	if c.StateDir == "" {
		return fmt.Errorf("state_dir is required")
	}
	if c.PublicURL != "" {
		c.PublicURL = strings.TrimRight(c.PublicURL, "/")
	}
	if c.WebSocket != "" && len(c.WebAllowedUIDs) == 0 {
		// Default to root (Caddy) only; never allow requester UID on web.sock.
		c.WebAllowedUIDs = []uint32{0}
	}
	if c.RequesterUID != 0 && slices.Contains(c.WebAllowedUIDs, c.RequesterUID) {
		return fmt.Errorf("web_allowed_uids must not include requester_uid (%d)", c.RequesterUID)
	}
	if c.GitHub != nil && c.GitHub.Enabled {
		if c.GitHub.APIBase == "" {
			c.GitHub.APIBase = "https://api.github.com"
		}
		c.GitHub.APIBase = strings.TrimRight(c.GitHub.APIBase, "/")
		if c.GitHub.AppID == "" || c.GitHub.PrivateKeyFile == "" {
			return fmt.Errorf("github requires app_id and private_key_file")
		}
		if c.GitHub.InstallationID == 0 && len(c.GitHub.RepoInstallations) == 0 {
			return fmt.Errorf("github requires installation_id or repo_installations")
		}
		for _, r := range c.GitHub.AllowedRepos {
			if !IsValidRepo(r) {
				return fmt.Errorf("invalid github allowed_repo %q", r)
			}
		}
	}
	if c.Gitea != nil && c.Gitea.Enabled {
		c.Gitea.BaseURL = strings.TrimRight(c.Gitea.BaseURL, "/")
		if c.Gitea.BaseURL == "" || c.Gitea.BotUsername == "" || c.Gitea.BotPasswordFile == "" {
			return fmt.Errorf("gitea requires base_url, bot_username, and bot_password_file")
		}
		if !c.Gitea.AllowInsecureHTTP && !strings.HasPrefix(c.Gitea.BaseURL, "https://") {
			return fmt.Errorf("gitea base_url must use https://")
		}
		if c.Gitea.ProxyListen == "" && c.RequestSocket != "" {
			c.Gitea.ProxyListen = "127.0.0.1:9486"
		}
		if c.Gitea.ProxyListen != "" {
			host, _, err := net.SplitHostPort(c.Gitea.ProxyListen)
			if err != nil {
				return fmt.Errorf("invalid gitea proxy_listen %q: %w", c.Gitea.ProxyListen, err)
			}
			ip := net.ParseIP(host)
			if ip == nil || !ip.IsLoopback() {
				return fmt.Errorf("gitea proxy_listen %q must bind a loopback IP", c.Gitea.ProxyListen)
			}
		}
		for _, r := range c.Gitea.AllowedRepos {
			if !IsValidRepo(r) {
				return fmt.Errorf("invalid gitea allowed_repo %q", r)
			}
		}
		normProt, err := normalizeBranchNames("protected_branches", c.Gitea.ProtectedBranches)
		if err != nil {
			return err
		}
		c.Gitea.ProtectedBranches = normProt
		normInt, err := normalizeBranchNames("integration_branches", c.Gitea.IntegrationBranches)
		if err != nil {
			return err
		}
		c.Gitea.IntegrationBranches = normInt
		for _, ib := range c.Gitea.IntegrationBranches {
			for _, pb := range c.Gitea.ProtectedBranches {
				if strings.EqualFold(ib, pb) {
					return fmt.Errorf("gitea integration_branches entry %q overlaps protected_branches", ib)
				}
			}
		}
		for _, r := range c.Gitea.AutoMergeRepos {
			if !IsValidRepo(r) {
				return fmt.Errorf("invalid gitea auto_merge_repos entry %q", r)
			}
			if !slices.Contains(c.Gitea.AllowedRepos, r) {
				return fmt.Errorf("gitea auto_merge_repos entry %q is not in allowed_repos", r)
			}
		}
		if len(c.Gitea.AutoMergeRepos) > 0 && len(c.Gitea.IntegrationBranches) == 0 {
			return fmt.Errorf("gitea.auto_merge_repos requires at least one integration_branches entry")
		}
		if c.Gitea.AutoApproveBranchPush && len(c.Gitea.ProtectedBranches) == 0 {
			return fmt.Errorf("gitea.auto_approve_branch_push requires at least one protected branch")
		}
		if c.Gitea.AutoApproveDenyBranchDelete == nil {
			deny := true
			c.Gitea.AutoApproveDenyBranchDelete = &deny
		}
	}
	if remoteEnabled {
		if err := c.validateRemoteMTLS(); err != nil {
			return err
		}
	}
	if c.WebAuth != nil && c.WebAuth.Enabled {
		if err := c.validateWebAuth(); err != nil {
			return err
		}
	}
	return nil
}

func validateExplicitBindAddr(label, addr string) error {
	host, port, err := net.SplitHostPort(addr)
	if err != nil || port == "" {
		return fmt.Errorf("invalid %s %q", label, addr)
	}
	ip := net.ParseIP(host)
	if ip == nil || ip.IsUnspecified() {
		return fmt.Errorf("%s %q must bind an explicit non-wildcard IP", label, addr)
	}
	return nil
}

func (c *Config) validateRemoteMTLS() error {
	rm := c.RemoteMTLS
	if err := validateExplicitBindAddr("remote_mtls.request_listen", rm.RequestListen); err != nil {
		return err
	}
	if rm.CAFile == "" || rm.CertFile == "" || rm.KeyFile == "" {
		return fmt.Errorf("remote_mtls requires ca_file, cert_file, and key_file")
	}
	if c.Gitea != nil && c.Gitea.Enabled {
		if err := validateExplicitBindAddr("remote_mtls.gitea_proxy_listen", rm.GiteaProxyListen); err != nil {
			return err
		}
		if rm.GiteaProxyListen == rm.RequestListen {
			return fmt.Errorf("remote_mtls.gitea_proxy_listen must differ from request_listen")
		}
		rm.GiteaProxyPublicURL = strings.TrimRight(strings.TrimSpace(rm.GiteaProxyPublicURL), "/")
		u, err := url.Parse(rm.GiteaProxyPublicURL)
		if err != nil || u.Scheme != "https" || u.Host == "" {
			return fmt.Errorf("remote_mtls.gitea_proxy_public_url %q must be an https:// origin", rm.GiteaProxyPublicURL)
		}
	}
	for cn, p := range rm.Principals {
		if strings.TrimSpace(cn) == "" {
			return fmt.Errorf("remote_mtls principal CN cannot be empty")
		}
		for _, repo := range p.AllowedRepos {
			if !IsValidRepo(repo) {
				return fmt.Errorf("invalid allowed_repo %q for principal %q", repo, cn)
			}
			inGH := c.GitHub != nil && c.GitHub.Enabled && slices.Contains(c.GitHub.AllowedRepos, repo)
			inGT := c.Gitea != nil && c.Gitea.Enabled && slices.Contains(c.Gitea.AllowedRepos, repo)
			if !inGH && !inGT {
				return fmt.Errorf("principal %q allowed_repo %q is not in any enabled forge allowlist", cn, repo)
			}
		}
		norm := make([]string, 0, len(p.AllowedCertSHA256))
		for _, raw := range p.AllowedCertSHA256 {
			cleaned := strings.ToLower(strings.ReplaceAll(strings.TrimSpace(raw), ":", ""))
			if len(cleaned) != 64 {
				return fmt.Errorf("invalid sha256 fingerprint %q for principal %q", raw, cn)
			}
			if _, err := hex.DecodeString(cleaned); err != nil {
				return fmt.Errorf("invalid sha256 fingerprint %q for principal %q: %w", raw, cn, err)
			}
			norm = append(norm, cleaned)
		}
		p.AllowedCertSHA256 = norm
		rm.Principals[cn] = p
	}
	return nil
}

func (c *Config) validateWebAuth() error {
	wa := c.WebAuth
	if strings.TrimSpace(wa.Username) == "" {
		wa.Username = "operator"
	}
	if wa.PasswordHashFile == "" || wa.SessionSecretFile == "" {
		return fmt.Errorf("web_auth requires password_hash_file and session_secret_file")
	}
	if wa.SessionTTLSec <= 0 {
		wa.SessionTTLSec = 12 * 3600
	}
	if wa.SessionTTLSec < 300 || wa.SessionTTLSec > 7*24*3600 {
		return fmt.Errorf("web_auth.session_ttl_seconds %d out of range [300, 604800]", wa.SessionTTLSec)
	}
	if wa.IdleTTLSec <= 0 {
		wa.IdleTTLSec = 2 * 3600
	}
	if wa.IdleTTLSec < 60 || wa.IdleTTLSec > wa.SessionTTLSec {
		return fmt.Errorf("web_auth.idle_ttl_seconds %d out of range [60, %d]", wa.IdleTTLSec, wa.SessionTTLSec)
	}
	return nil
}

func (c *Config) RemoteGiteaProxyURL() string {
	if c.Gitea == nil || !c.Gitea.Enabled || c.RemoteMTLS == nil || !c.RemoteMTLS.Enabled {
		return ""
	}
	return c.RemoteMTLS.GiteaProxyPublicURL
}

func (c *Config) GiteaProxyURL() string {
	if c.Gitea == nil || !c.Gitea.Enabled || c.Gitea.ProxyListen == "" {
		return ""
	}
	return "http://" + c.Gitea.ProxyListen
}

func (c *Config) IsAdminUID(uid uint32) bool {
	if uid == 0 {
		return true
	}
	return slices.Contains(c.AdminUIDs, uid)
}

func (c *Config) IsWebAllowedUID(uid uint32) bool {
	return slices.Contains(c.WebAllowedUIDs, uid)
}

func (c *Config) ValidateRequest(forgeName, repo string, perms map[string]string, ttlSec int) (int, error) {
	return c.ValidateRequestForPrincipal(forgeName, repo, perms, ttlSec, nil)
}

func (c *Config) ValidateRequestForPrincipal(forgeName, repo string, perms map[string]string, ttlSec int, p *PrincipalConfig) (int, error) {
	if !IsValidRepo(repo) {
		return 0, fmt.Errorf("invalid repo %q: expected owner/name", repo)
	}
	if len(perms) == 0 {
		return 0, fmt.Errorf("at least one permission is required")
	}
	if ttlSec == 0 {
		ttlSec = c.DefaultTTLSec
	}
	if ttlSec < 60 || ttlSec > c.MaxTTLSec {
		return 0, fmt.Errorf("ttl_seconds %d out of range [60, %d]", ttlSec, c.MaxTTLSec)
	}

	var allowedRepos []string
	var allowedPerms map[string][]string
	switch forgeName {
	case "github":
		if c.GitHub == nil || !c.GitHub.Enabled {
			return 0, fmt.Errorf("forge %q is not enabled", forgeName)
		}
		allowedRepos = c.GitHub.AllowedRepos
		allowedPerms = c.GitHub.AllowedPermissions
	case "gitea":
		if c.Gitea == nil || !c.Gitea.Enabled {
			return 0, fmt.Errorf("forge %q is not enabled", forgeName)
		}
		allowedRepos = c.Gitea.AllowedRepos
		allowedPerms = c.Gitea.AllowedPermissions
	default:
		return 0, fmt.Errorf("unsupported forge %q", forgeName)
	}

	if !slices.Contains(allowedRepos, repo) {
		return 0, fmt.Errorf("repo %q is not allowlisted for forge %q", repo, forgeName)
	}
	if p != nil && len(p.AllowedRepos) > 0 && !slices.Contains(p.AllowedRepos, repo) {
		return 0, fmt.Errorf("repo %q is not allowlisted for this principal", repo)
	}
	for perm, level := range perms {
		levels, ok := allowedPerms[perm]
		if !ok || !slices.Contains(levels, level) {
			return 0, fmt.Errorf("permission %s:%s exceeds policy ceiling for forge %q", perm, level, forgeName)
		}
	}
	return ttlSec, nil
}

// CanAutoApproveRead reports whether a request is strictly read-only on a forge with auto_approve_read enabled.
func (c *Config) CanAutoApproveRead(forgeName, repo string, perms map[string]string) bool {
	return c.CanAutoApproveReadForPrincipal(forgeName, repo, perms, nil)
}

func (c *Config) CanAutoApproveReadForPrincipal(forgeName, repo string, perms map[string]string, p *PrincipalConfig) bool {
	if p != nil && p.AutoApproveRead != nil && !*p.AutoApproveRead {
		return false
	}
	if len(perms) == 0 {
		return false
	}
	for _, level := range perms {
		if level != "read" {
			return false
		}
	}
	switch forgeName {
	case "github":
		if c.GitHub == nil || !c.GitHub.Enabled || !c.GitHub.AutoApproveRead {
			return false
		}
	case "gitea":
		if c.Gitea == nil || !c.Gitea.Enabled || !c.Gitea.AutoApproveRead {
			return false
		}
	default:
		return false
	}
	_, err := c.ValidateRequestForPrincipal(forgeName, repo, perms, c.DefaultTTLSec, p)
	return err == nil
}

// AutoApprovePolicyForPrincipal classifies whether a request qualifies for read or guarded Gitea branch/PR auto-approval.
func (c *Config) AutoApprovePolicyForPrincipal(forgeName, repo string, perms map[string]string, branchHint string, p *PrincipalConfig) AutoApproveKind {
	if c.CanAutoApproveReadForPrincipal(forgeName, repo, perms, p) {
		return AutoApproveRead
	}
	if forgeName != "gitea" || c.Gitea == nil || !c.Gitea.Enabled || len(perms) == 0 {
		return AutoApproveNone
	}
	if p != nil && p.AutoApproveWrite != nil && !*p.AutoApproveWrite {
		return AutoApproveNone
	}
	if _, err := c.ValidateRequestForPrincipal(forgeName, repo, perms, c.DefaultTTLSec, p); err != nil {
		return AutoApproveNone
	}
	hasWrite := false
	for perm, level := range perms {
		switch level {
		case "read":
			if !c.Gitea.AutoApproveRead || (p != nil && p.AutoApproveRead != nil && !*p.AutoApproveRead) {
				return AutoApproveNone
			}
		case "write":
			hasWrite = true
			switch perm {
			case "contents":
				if !c.Gitea.AutoApproveBranchPush || len(c.Gitea.ProtectedBranches) == 0 {
					return AutoApproveNone
				}
				if isHumanGatedBranchHint(branchHint, c.Gitea.PushProtectedBranches()) {
					return AutoApproveNone
				}
			case "pull_requests":
				if !c.Gitea.AutoApprovePullRequests {
					return AutoApproveNone
				}
			default:
				return AutoApproveNone
			}
		default:
			return AutoApproveNone
		}
	}
	if !hasWrite {
		return AutoApproveNone
	}
	return AutoApproveBranchPR
}

func normalizeBranchNames(field string, raw []string) ([]string, error) {
	out := make([]string, 0, len(raw))
	seen := make(map[string]bool, len(raw))
	for _, item := range raw {
		b := strings.TrimSpace(item)
		b = strings.TrimPrefix(b, "refs/heads/")
		if b == "" || strings.HasPrefix(b, "refs/") || strings.HasPrefix(b, "/") || strings.HasSuffix(b, "/") ||
			strings.Contains(b, "..") || strings.Contains(b, "//") || strings.ContainsAny(b, " \t\r\n*?[~^:\\\x00\x7f") {
			return nil, fmt.Errorf("invalid gitea %s entry %q", field, item)
		}
		key := strings.ToLower(b)
		if !seen[key] {
			seen[key] = true
			out = append(out, b)
		}
	}
	return out, nil
}

func isHumanGatedBranchHint(hint string, protected []string) bool {
	trimmed := strings.TrimSpace(hint)
	if trimmed == "" {
		return false
	}
	if strings.EqualFold(trimmed, "HEAD") {
		return true
	}
	if strings.HasPrefix(trimmed, "refs/") && !strings.HasPrefix(trimmed, "refs/heads/") {
		return true
	}
	name := strings.TrimPrefix(trimmed, "refs/heads/")
	for _, prot := range protected {
		if strings.EqualFold(name, prot) {
			return true
		}
	}
	return false
}

// ValidateNarrow ensures operator approval never widens beyond requested or policy ceilings.
func (c *Config) ValidateNarrow(forgeName, repo string, requestedPerms, approvedPerms map[string]string, requestedTTL, approvedTTL int) (int, error) {
	if len(approvedPerms) == 0 {
		return 0, fmt.Errorf("approved permissions cannot be empty")
	}
	if approvedTTL == 0 {
		approvedTTL = requestedTTL
	}
	ttl, err := c.ValidateRequest(forgeName, repo, approvedPerms, approvedTTL)
	if err != nil {
		return 0, err
	}
	if ttl > requestedTTL {
		return 0, fmt.Errorf("approved ttl (%d) cannot exceed requested ttl (%d)", ttl, requestedTTL)
	}
	for perm, level := range approvedPerms {
		reqLevel, ok := requestedPerms[perm]
		if !ok {
			return 0, fmt.Errorf("approved permission %q was not requested", perm)
		}
		if level != reqLevel && !(reqLevel == "write" && level == "read") {
			return 0, fmt.Errorf("approved permission %s:%s widens requested %s:%s", perm, level, perm, reqLevel)
		}
	}
	return ttl, nil
}
