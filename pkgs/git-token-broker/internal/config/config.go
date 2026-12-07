package config

import (
	"encoding/json"
	"fmt"
	"net"
	"os"
	"regexp"
	"slices"
	"strings"
)

var repoSegmentPattern = regexp.MustCompile(`^[A-Za-z0-9_.-]+$`)

type Config struct {
	RequestSocket  string        `json:"request_socket"`
	AdminSocket    string        `json:"admin_socket"`
	WebSocket      string        `json:"web_socket"`
	WebAllowedUIDs []uint32      `json:"web_allowed_uids,omitempty"`
	PublicURL      string        `json:"public_url"`
	StateDir       string        `json:"state_dir"`
	RequesterUID   uint32        `json:"requester_uid"`
	AdminUIDs      []uint32      `json:"admin_uids"`
	CSRFSecretFile string        `json:"csrf_secret_file"`
	DefaultTTLSec  int           `json:"default_ttl_seconds"`
	MaxTTLSec      int           `json:"max_ttl_seconds"`
	GitHub         *GitHubConfig `json:"github,omitempty"`
	Gitea          *GiteaConfig  `json:"gitea,omitempty"`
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
	Enabled            bool                `json:"enabled"`
	BaseURL            string              `json:"base_url"`
	ProxyListen        string              `json:"proxy_listen"`
	AllowInsecureHTTP  bool                `json:"allow_insecure_http,omitempty"`
	BotUsername        string              `json:"bot_username"`
	BotPasswordFile    string              `json:"bot_password_file"`
	AllowedRepos       []string            `json:"allowed_repos"`
	AllowedPermissions map[string][]string `json:"allowed_permissions"`
	AutoApproveRead    bool                `json:"auto_approve_read,omitempty"`
}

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
	if c.RequesterUID == 0 {
		return fmt.Errorf("requester_uid must be a non-root UID")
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
		// Default to root (Caddy LaunchDaemon) only; never allow requester UID on web.sock.
		c.WebAllowedUIDs = []uint32{0}
	}
	if slices.Contains(c.WebAllowedUIDs, c.RequesterUID) {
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
		if c.Gitea.ProxyListen == "" {
			c.Gitea.ProxyListen = "127.0.0.1:9486"
		}
		host, _, err := net.SplitHostPort(c.Gitea.ProxyListen)
		if err != nil {
			return fmt.Errorf("invalid gitea proxy_listen %q: %w", c.Gitea.ProxyListen, err)
		}
		ip := net.ParseIP(host)
		if ip == nil || !ip.IsLoopback() {
			return fmt.Errorf("gitea proxy_listen %q must bind a loopback IP", c.Gitea.ProxyListen)
		}
		for _, r := range c.Gitea.AllowedRepos {
			if !IsValidRepo(r) {
				return fmt.Errorf("invalid gitea allowed_repo %q", r)
			}
		}
	}
	return nil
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
	_, err := c.ValidateRequest(forgeName, repo, perms, c.DefaultTTLSec)
	return err == nil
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
