package store

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/forge"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/giteaproxy"
)

type Status string

const (
	StatusPending  Status = "pending"
	StatusApproved Status = "approved"
	StatusRejected Status = "rejected"
	StatusRevoked  Status = "revoked"
	StatusExpired  Status = "expired"

	maxPendingRequests = 16
	maxCreatesPerMin   = 20
	maxTerminalHistory = 200
	maxAuditFileBytes  = 5 << 20
)

var (
	ErrNotFound     = errors.New("request not found")
	ErrForbidden    = errors.New("request belongs to another principal")
	ErrInvalidState = errors.New("request is not in a valid state for this operation")
	ErrRateLimited  = errors.New("too many pending or recent requests")
)

type Request struct {
	ID                   string            `json:"id"`
	Forge                string            `json:"forge"`
	Repo                 string            `json:"repo"`
	RequestedPermissions map[string]string `json:"requested_permissions"`
	ApprovedPermissions  map[string]string `json:"approved_permissions,omitempty"`
	RequestedTTLSec      int               `json:"requested_ttl_seconds"`
	ApprovedTTLSec       int               `json:"approved_ttl_seconds,omitempty"`
	Reason               string            `json:"reason"`
	BranchHint           string            `json:"branch_hint,omitempty"`
	Status               Status            `json:"status"`
	CreatedAt            time.Time         `json:"created_at"`
	DecidedAt            *time.Time        `json:"decided_at,omitempty"`
	ExpiresAt            *time.Time        `json:"expires_at,omitempty"`
	RevokedAt            *time.Time        `json:"revoked_at,omitempty"`
	Feedback             string            `json:"feedback,omitempty"`
	TokenUsername        string            `json:"token_username,omitempty"`
	TokenFingerprint     string            `json:"token_fingerprint,omitempty"`
	TokenRedeemed        bool              `json:"token_redeemed"`
	RequesterUID         uint32            `json:"requester_uid,omitempty"`
	RequesterID          string            `json:"requester_id,omitempty"`
	DecidedBy            string            `json:"decided_by,omitempty"`
	BranchGuard           bool              `json:"branch_guard,omitempty"`
	ProtectedBranches     []string          `json:"protected_branches,omitempty"`
	AutoMergeBaseBranches []string          `json:"auto_merge_base_branches,omitempty"`
	DenyBranchDelete      bool              `json:"deny_branch_delete,omitempty"`
}

type ApproveOptions struct {
	BranchGuard           bool
	ProtectedBranches     []string
	AutoMergeBaseBranches []string
	DenyBranchDelete      bool
}

type AuditEvent struct {
	Timestamp time.Time `json:"timestamp"`
	Action    string    `json:"action"`
	RequestID string    `json:"request_id"`
	Actor     string    `json:"actor"`
	Detail    string    `json:"detail,omitempty"`
}

type RedeemResult struct {
	Request       Request `json:"request"`
	Token         string  `json:"token,omitempty"`
	ReviewURL     string  `json:"review_url,omitempty"`
	GiteaOrigin   string  `json:"gitea_origin,omitempty"`
	GiteaProxyURL string  `json:"gitea_proxy_url,omitempty"`
}

type pendingRevoke struct {
	forgeName string
	handle    string
}

type Store struct {
	mu             sync.Mutex
	cfg            *config.Config
	forges         *forge.Registry
	requests       map[string]*Request
	approving      map[string]bool
	redeemTokens   map[string]string
	revokeHandles  map[string]string
	pendingRevokes map[string]pendingRevoke
	proxyTokens    map[[32]byte]string
	proxyHashByID  map[string][32]byte
	waiters        map[string]chan struct{}
	createTimes    []time.Time
	now            func() time.Time
}

func New(cfg *config.Config, forges *forge.Registry) (*Store, error) {
	if err := os.MkdirAll(cfg.StateDir, 0o700); err != nil {
		return nil, fmt.Errorf("create state dir: %w", err)
	}
	s := &Store{
		cfg:            cfg,
		forges:         forges,
		requests:       make(map[string]*Request),
		approving:      make(map[string]bool),
		redeemTokens:   make(map[string]string),
		revokeHandles:  make(map[string]string),
		pendingRevokes: make(map[string]pendingRevoke),
		proxyTokens:    make(map[[32]byte]string),
		proxyHashByID:  make(map[string][32]byte),
		waiters:        make(map[string]chan struct{}),
		now:            time.Now,
	}
	if err := s.load(); err != nil {
		return nil, err
	}
	return s, nil
}

// SetNowForTest overrides the store clock for deterministic expiry tests.
func (s *Store) SetNowForTest(fn func() time.Time) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.now = fn
}

func (s *Store) ReviewURL(id string) string {
	if s.cfg.PublicURL == "" {
		return "/requests/" + id
	}
	return s.cfg.PublicURL + "/requests/" + id
}

func (s *Store) Create(forgeName, repo string, perms map[string]string, ttlSec int, reason, branchHint string, uid uint32) (*Request, error) {
	return s.CreateForPrincipal(forgeName, repo, perms, ttlSec, reason, branchHint, config.LocalRequesterID(uid), uid, nil)
}

func (s *Store) CreateForPrincipal(forgeName, repo string, perms map[string]string, ttlSec int, reason, branchHint, requesterID string, uid uint32, principal *config.PrincipalConfig) (*Request, error) {
	if requesterID == "" {
		return nil, fmt.Errorf("requester_id is required")
	}
	if len(reason) == 0 || len(reason) > 1000 {
		return nil, fmt.Errorf("reason must be 1..1000 characters")
	}
	if len(branchHint) > 200 {
		return nil, fmt.Errorf("branch_hint too long")
	}
	normalizedTTL, err := s.cfg.ValidateRequestForPrincipal(forgeName, repo, perms, ttlSec, principal)
	if err != nil {
		return nil, err
	}

	id, err := randomHex(8)
	if err != nil {
		return nil, err
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	now := s.now().UTC()

	// Enforce sliding-window rate limit and pending-request cap against UI/memory flooding.
	cutoff := now.Add(-time.Minute)
	kept := s.createTimes[:0]
	for _, ts := range s.createTimes {
		if ts.After(cutoff) {
			kept = append(kept, ts)
		}
	}
	s.createTimes = kept
	if len(s.createTimes) >= maxCreatesPerMin {
		return nil, fmt.Errorf("%w: rate limit exceeded", ErrRateLimited)
	}
	pendingCount := 0
	for _, existing := range s.requests {
		if existing.Status == StatusPending {
			pendingCount++
		}
	}
	if pendingCount >= maxPendingRequests {
		return nil, fmt.Errorf("%w: pending request limit (%d) reached", ErrRateLimited, maxPendingRequests)
	}

	req := &Request{
		ID:                   id,
		Forge:                forgeName,
		Repo:                 repo,
		RequestedPermissions: cloneMap(perms),
		RequestedTTLSec:      normalizedTTL,
		Reason:               reason,
		BranchHint:           branchHint,
		Status:               StatusPending,
		CreatedAt:            now,
		RequesterUID:         uid,
		RequesterID:          requesterID,
	}

	s.requests[id] = req
	if err := s.persistLocked(); err != nil {
		delete(s.requests, id)
		return nil, err
	}
	s.createTimes = append(s.createTimes, now)
	s.auditLocked("created", id, requesterID, fmt.Sprintf("%s %s ttl=%ds", forgeName, repo, normalizedTTL))
	return cloneRequest(req), nil
}

func (s *Store) List() []Request {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := make([]Request, 0, len(s.requests))
	for _, r := range s.requests {
		out = append(out, *cloneRequest(r))
	}
	slices.SortFunc(out, func(a, b Request) int {
		if a.CreatedAt.After(b.CreatedAt) {
			return -1
		}
		if a.CreatedAt.Before(b.CreatedAt) {
			return 1
		}
		return 0
	})
	return out
}

func (s *Store) Get(id string) (*Request, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	r, ok := s.requests[id]
	if !ok {
		return nil, ErrNotFound
	}
	return cloneRequest(r), nil
}

// LookupProxyLease resolves a broker-local Gitea proxy token if its lease is active and unexpired.
func (s *Store) LookupProxyLease(rawToken string) (giteaproxy.Lease, bool) {
	sum := sha256.Sum256([]byte(rawToken))
	s.mu.Lock()
	defer s.mu.Unlock()
	id, ok := s.proxyTokens[sum]
	if !ok {
		return giteaproxy.Lease{}, false
	}
	r, exists := s.requests[id]
	if !exists || r.Status != StatusApproved || r.ExpiresAt == nil {
		return giteaproxy.Lease{}, false
	}
	if !s.now().UTC().Before(*r.ExpiresAt) {
		return giteaproxy.Lease{}, false
	}
	var protRefs []string
	if len(r.ProtectedBranches) > 0 {
		protRefs = make([]string, 0, len(r.ProtectedBranches))
		for _, b := range r.ProtectedBranches {
			if strings.HasPrefix(b, "refs/") {
				protRefs = append(protRefs, b)
			} else {
				protRefs = append(protRefs, "refs/heads/"+b)
			}
		}
	}
	return giteaproxy.Lease{
		Repo:                  r.Repo,
		Permissions:           cloneMap(r.ApprovedPermissions),
		ExpiresAt:             *r.ExpiresAt,
		RequesterID:           r.RequesterID,
		BranchGuard:           r.BranchGuard,
		ProtectedRefs:         protRefs,
		AutoMergeBaseBranches: slices.Clone(r.AutoMergeBaseBranches),
		DenyBranchDelete:      r.DenyBranchDelete,
	}, true
}

// WaitAndRedeem blocks up to wait until the request leaves pending, redeeming the token at most once.
func (s *Store) WaitAndRedeem(ctx context.Context, id string, wait time.Duration, redeem bool) (RedeemResult, error) {
	return s.WaitAndRedeemForCaller(ctx, id, "", false, wait, redeem)
}

// WaitAndRedeemForCaller enforces principal ownership when callerID is non-empty and picks the matching proxy URL.
func (s *Store) WaitAndRedeemForCaller(ctx context.Context, id, callerID string, remote bool, wait time.Duration, redeem bool) (RedeemResult, error) {
	s.mu.Lock()
	r, ok := s.requests[id]
	if !ok {
		s.mu.Unlock()
		return RedeemResult{}, ErrNotFound
	}
	if callerID != "" && r.RequesterID != callerID {
		s.mu.Unlock()
		return RedeemResult{}, ErrForbidden
	}
	if r.Status == StatusPending && wait > 0 {
		ch := s.waiters[id]
		if ch == nil {
			ch = make(chan struct{})
			s.waiters[id] = ch
		}
		s.mu.Unlock()

		timer := time.NewTimer(wait)
		defer timer.Stop()
		select {
		case <-ch:
		case <-timer.C:
		case <-ctx.Done():
			return RedeemResult{}, ctx.Err()
		}
		s.mu.Lock()
		r, ok = s.requests[id]
		if !ok {
			s.mu.Unlock()
			return RedeemResult{}, ErrNotFound
		}
		if callerID != "" && r.RequesterID != callerID {
			s.mu.Unlock()
			return RedeemResult{}, ErrForbidden
		}
	}

	now := s.now().UTC()
	var token string
	if redeem && r.Status == StatusApproved && !r.TokenRedeemed && (r.ExpiresAt == nil || now.Before(*r.ExpiresAt)) {
		if t, has := s.redeemTokens[id]; has {
			token = t
			delete(s.redeemTokens, id)
			r.TokenRedeemed = true
			_ = s.persistLocked()
			actor := r.RequesterID
			if actor == "" {
				actor = config.LocalRequesterID(r.RequesterUID)
			}
			s.auditLocked("redeemed", id, actor, "one-time token redeemed")
		}
	}
	res := RedeemResult{
		Request:   *cloneRequest(r),
		Token:     token,
		ReviewURL: s.ReviewURL(id),
	}
	if r.Forge == "gitea" && s.cfg.Gitea != nil && s.cfg.Gitea.Enabled {
		res.GiteaOrigin = s.cfg.Gitea.BaseURL
		if remote {
			res.GiteaProxyURL = s.cfg.RemoteGiteaProxyURL()
		} else {
			res.GiteaProxyURL = s.cfg.GiteaProxyURL()
		}
	}
	s.mu.Unlock()
	return res, nil
}

// Approve validates narrowing and mints an upstream/proxy token without auto-approve branch guards.
// Passing nil for approvedPerms defaults to requested permissions; an explicit empty map fails closed.
func (s *Store) Approve(ctx context.Context, id string, approvedPerms map[string]string, approvedTTLSec int, note, actor string) (*Request, error) {
	return s.ApproveWithOptions(ctx, id, approvedPerms, approvedTTLSec, note, actor, ApproveOptions{})
}

// ApproveWithOptions validates narrowing, records optional proxy guard flags, and mints a token.
func (s *Store) ApproveWithOptions(ctx context.Context, id string, approvedPerms map[string]string, approvedTTLSec int, note, actor string, opts ApproveOptions) (*Request, error) {
	s.mu.Lock()
	r, ok := s.requests[id]
	if !ok {
		s.mu.Unlock()
		return nil, ErrNotFound
	}
	if r.Status != StatusPending {
		s.mu.Unlock()
		return nil, fmt.Errorf("%w: status is %s", ErrInvalidState, r.Status)
	}
	if s.approving[id] {
		s.mu.Unlock()
		return nil, fmt.Errorf("%w: approval already in progress", ErrInvalidState)
	}
	effectivePerms := approvedPerms
	if effectivePerms == nil {
		effectivePerms = cloneMap(r.RequestedPermissions)
	}
	ttlSec, err := s.cfg.ValidateNarrow(r.Forge, r.Repo, r.RequestedPermissions, effectivePerms, r.RequestedTTLSec, approvedTTLSec)
	if err != nil {
		s.mu.Unlock()
		return nil, err
	}
	provider, err := s.forges.Get(r.Forge)
	if err != nil {
		s.mu.Unlock()
		return nil, err
	}
	s.approving[id] = true
	forgeName, repo := r.Forge, r.Repo
	s.mu.Unlock()

	defer func() {
		s.mu.Lock()
		delete(s.approving, id)
		s.mu.Unlock()
	}()

	// Detach Mint from the caller's HTTP request context so a client disconnect mid-POST
	// cannot leave a freshly minted GitHub installation token orphaned.
	mintCtx, mintCancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer mintCancel()
	minted, err := provider.Mint(mintCtx, id, repo, effectivePerms, time.Duration(ttlSec)*time.Second)
	if err != nil {
		return nil, fmt.Errorf("mint %s token: %w", forgeName, err)
	}

	sum := sha256.Sum256([]byte(minted.Token))
	fp := hex.EncodeToString(sum[:8])
	now := s.now().UTC()
	exp := minted.ExpiresAt.UTC()

	s.mu.Lock()
	defer s.mu.Unlock()
	r, ok = s.requests[id]
	if !ok || r.Status != StatusPending {
		s.enqueueRevokeLocked(id, forgeName, minted.RevokeHandle)
		return nil, ErrInvalidState
	}

	prev := *cloneRequest(r)
	r.Status = StatusApproved
	r.ApprovedPermissions = cloneMap(effectivePerms)
	r.ApprovedTTLSec = ttlSec
	r.DecidedAt = &now
	r.ExpiresAt = &exp
	r.Feedback = note
	r.TokenUsername = minted.Username
	r.TokenFingerprint = fp
	r.DecidedBy = actor
	r.BranchGuard = opts.BranchGuard
	r.ProtectedBranches = slices.Clone(opts.ProtectedBranches)
	r.AutoMergeBaseBranches = slices.Clone(opts.AutoMergeBaseBranches)
	r.DenyBranchDelete = opts.DenyBranchDelete

	if err := s.persistLocked(); err != nil {
		*r = prev
		s.enqueueRevokeLocked(id, forgeName, minted.RevokeHandle)
		return nil, err
	}

	s.redeemTokens[id] = minted.Token
	if minted.RevokeHandle != "" {
		s.revokeHandles[id] = minted.RevokeHandle
	}
	if forgeName == "gitea" {
		s.proxyTokens[sum] = id
		s.proxyHashByID[id] = sum
	}
	detail := fmt.Sprintf("ttl=%ds fp=%s", ttlSec, fp)
	if opts.BranchGuard {
		detail += " branch_guard=true"
	}
	s.auditLocked("approved", id, actor, detail)
	s.notifyLocked(id)
	return cloneRequest(r), nil
}

func (s *Store) Reject(id, reason, actor string) (*Request, error) {
	if reason == "" {
		reason = "rejected by operator"
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	r, ok := s.requests[id]
	if !ok {
		return nil, ErrNotFound
	}
	if r.Status != StatusPending {
		return nil, fmt.Errorf("%w: status is %s", ErrInvalidState, r.Status)
	}
	prev := *cloneRequest(r)
	now := s.now().UTC()
	r.Status = StatusRejected
	r.DecidedAt = &now
	r.Feedback = reason
	r.DecidedBy = actor
	if err := s.persistLocked(); err != nil {
		*r = prev
		return nil, err
	}
	s.auditLocked("rejected", id, actor, reason)
	s.notifyLocked(id)
	return cloneRequest(r), nil
}

func (s *Store) Revoke(ctx context.Context, id, actor string) (*Request, error) {
	return s.revoke(ctx, id, "", actor)
}

func (s *Store) RevokeForCaller(ctx context.Context, id, callerID, actor string) (*Request, error) {
	return s.revoke(ctx, id, callerID, actor)
}

func (s *Store) revoke(ctx context.Context, id, callerID, actor string) (*Request, error) {
	s.mu.Lock()
	r, ok := s.requests[id]
	if !ok {
		s.mu.Unlock()
		return nil, ErrNotFound
	}
	if callerID != "" && r.RequesterID != callerID {
		s.mu.Unlock()
		return nil, ErrForbidden
	}
	if r.Status != StatusApproved {
		s.mu.Unlock()
		return nil, fmt.Errorf("%w: status is %s", ErrInvalidState, r.Status)
	}
	handle := s.revokeHandles[id]
	forgeName := r.Forge
	// Cut off local redemption and Gitea proxy access immediately and mark revoked before network I/O.
	delete(s.redeemTokens, id)
	delete(s.revokeHandles, id)
	s.deleteProxyTokenLocked(id)
	now := s.now().UTC()
	r.Status = StatusRevoked
	r.RevokedAt = &now
	if err := s.persistLocked(); err != nil {
		s.mu.Unlock()
		return nil, err
	}
	s.auditLocked("revoked", id, actor, "lease revoked")
	revokedCopy := cloneRequest(r)
	s.mu.Unlock()

	if handle != "" {
		if provider, err := s.forges.Get(forgeName); err == nil {
			revCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
			err := provider.Revoke(revCtx, handle)
			cancel()
			if err != nil {
				s.mu.Lock()
				s.enqueueRevokeLocked(id, forgeName, handle)
				s.auditLocked("revoke_retry_queued", id, actor, err.Error())
				s.mu.Unlock()
				return revokedCopy, fmt.Errorf("upstream revoke queued for retry: %w", err)
			}
		}
	}
	return revokedCopy, nil
}

// CloseAllWaiters unblocks every pending long-poll waiter during daemon shutdown.
func (s *Store) CloseAllWaiters() {
	s.mu.Lock()
	defer s.mu.Unlock()
	for id, ch := range s.waiters {
		close(ch)
		delete(s.waiters, id)
	}
}

// RevokeAllActive revokes every active lease during graceful daemon shutdown.
func (s *Store) RevokeAllActive(ctx context.Context) {
	s.mu.Lock()
	now := s.now().UTC()
	var ids []string
	for id, r := range s.requests {
		if r.Status == StatusApproved {
			ids = append(ids, id)
			delete(s.redeemTokens, id)
			s.deleteProxyTokenLocked(id)
			if h := s.revokeHandles[id]; h != "" {
				s.enqueueRevokeLocked(id, r.Forge, h)
				delete(s.revokeHandles, id)
			}
			r.Status = StatusRevoked
			r.RevokedAt = &now
			s.auditLocked("revoked", id, "shutdown", "daemon shutdown")
		}
	}
	if len(ids) > 0 {
		_ = s.persistLocked()
	}
	s.mu.Unlock()
	s.flushPendingRevokes(ctx)
}

// ReapExpired expires stale pending requests, revokes expired leases, and retries failed revocations.
func (s *Store) ReapExpired(ctx context.Context) {
	now := s.now().UTC()

	s.mu.Lock()
	dirty := false
	for id, r := range s.requests {
		if r.Status == StatusPending && now.Sub(r.CreatedAt) > 30*time.Minute {
			r.Status = StatusExpired
			r.DecidedAt = &now
			r.Feedback = "request timed out waiting for approval"
			s.auditLocked("expired", id, "reaper", "pending timeout")
			s.notifyLocked(id)
			dirty = true
			continue
		}
		if r.Status == StatusApproved && r.ExpiresAt != nil && !now.Before(*r.ExpiresAt) {
			delete(s.redeemTokens, id)
			s.deleteProxyTokenLocked(id)
			if handle := s.revokeHandles[id]; handle != "" {
				delete(s.revokeHandles, id)
				s.enqueueRevokeLocked(id, r.Forge, handle)
			}
			r.Status = StatusExpired
			r.RevokedAt = &now
			s.auditLocked("expired", id, "reaper", "lease TTL elapsed")
			dirty = true
		}
	}
	if dirty {
		_ = s.persistLocked()
	}
	s.mu.Unlock()

	s.flushPendingRevokes(ctx)
}

func (s *Store) PendingRevokeCount() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.pendingRevokes)
}

func (s *Store) WaiterCount(id string) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.waiters[id] != nil {
		return 1
	}
	return 0
}

func (s *Store) enqueueRevokeLocked(id, forgeName, handle string) {
	if handle == "" {
		return
	}
	s.pendingRevokes[id] = pendingRevoke{forgeName: forgeName, handle: handle}
}

func (s *Store) flushPendingRevokes(ctx context.Context) {
	s.mu.Lock()
	batch := make(map[string]pendingRevoke, len(s.pendingRevokes))
	for k, v := range s.pendingRevokes {
		batch[k] = v
	}
	s.mu.Unlock()

	for id, item := range batch {
		p, err := s.forges.Get(item.forgeName)
		if err != nil {
			continue
		}
		revCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
		err = p.Revoke(revCtx, item.handle)
		cancel()
		if err != nil {
			log.Printf("git-token-broker: revoke retry failed for %s (%s): %v", id, item.forgeName, err)
			s.mu.Lock()
			s.auditLocked("revoke_retry_failed", id, "reaper", err.Error())
			s.mu.Unlock()
			continue
		}
		s.mu.Lock()
		delete(s.pendingRevokes, id)
		s.auditLocked("upstream_revoked", id, "reaper", "upstream token revoked")
		s.mu.Unlock()
	}
}

func (s *Store) deleteProxyTokenLocked(id string) {
	if sum, ok := s.proxyHashByID[id]; ok {
		delete(s.proxyTokens, sum)
		delete(s.proxyHashByID, id)
	}
}

func (s *Store) notifyLocked(id string) {
	if ch := s.waiters[id]; ch != nil {
		close(ch)
		delete(s.waiters, id)
	}
}

func (s *Store) stateFile() string { return filepath.Join(s.cfg.StateDir, "requests.json") }
func (s *Store) auditFile() string { return filepath.Join(s.cfg.StateDir, "audit.jsonl") }

func (s *Store) load() error {
	raw, err := os.ReadFile(s.stateFile())
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("load state: %w", err)
	}
	if len(raw) == 0 {
		return nil
	}
	var list []*Request
	if err := json.Unmarshal(raw, &list); err != nil {
		return fmt.Errorf("parse state: %w", err)
	}
	now := s.now().UTC()
	for _, r := range list {
		if r.RequesterID == "" && r.RequesterUID != 0 {
			r.RequesterID = config.LocalRequesterID(r.RequesterUID)
		}
		// Unredeemed/in-flight tokens are never persisted; mark pre-restart approved leases expired.
		if r.Status == StatusApproved {
			r.Status = StatusExpired
			r.RevokedAt = &now
		}
		s.requests[r.ID] = r
	}
	return nil
}

func (s *Store) pruneHistoryLocked() {
	var terminal []*Request
	for _, r := range s.requests {
		if r.Status != StatusPending && r.Status != StatusApproved {
			terminal = append(terminal, r)
		}
	}
	if len(terminal) <= maxTerminalHistory {
		return
	}
	slices.SortFunc(terminal, func(a, b *Request) int {
		if a.CreatedAt.After(b.CreatedAt) {
			return -1
		}
		if a.CreatedAt.Before(b.CreatedAt) {
			return 1
		}
		return 0
	})
	for _, old := range terminal[maxTerminalHistory:] {
		delete(s.requests, old.ID)
	}
}

func (s *Store) persistLocked() error {
	s.pruneHistoryLocked()
	list := make([]*Request, 0, len(s.requests))
	for _, r := range s.requests {
		list = append(list, r)
	}
	data, err := json.MarshalIndent(list, "", "  ")
	if err != nil {
		return err
	}
	tmp := s.stateFile() + ".tmp"
	f, err := os.OpenFile(tmp, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	if _, err := f.Write(data); err != nil {
		_ = f.Close()
		_ = os.Remove(tmp)
		return err
	}
	if err := f.Sync(); err != nil {
		_ = f.Close()
		_ = os.Remove(tmp)
		return err
	}
	if err := f.Close(); err != nil {
		_ = os.Remove(tmp)
		return err
	}
	return os.Rename(tmp, s.stateFile())
}

func (s *Store) auditLocked(action, reqID, actor, detail string) {
	if info, err := os.Stat(s.auditFile()); err == nil && info.Size() >= maxAuditFileBytes {
		_ = os.Rename(s.auditFile(), s.auditFile()+".1")
	}
	line, err := json.Marshal(AuditEvent{
		Timestamp: s.now().UTC(),
		Action:    action,
		RequestID: reqID,
		Actor:     actor,
		Detail:    detail,
	})
	if err != nil {
		return
	}
	f, err := os.OpenFile(s.auditFile(), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return
	}
	defer f.Close()
	_, _ = f.Write(append(line, '\n'))
}

func randomHex(n int) (string, error) {
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	return hex.EncodeToString(b), nil
}

func cloneMap(m map[string]string) map[string]string {
	if m == nil {
		return nil
	}
	out := make(map[string]string, len(m))
	for k, v := range m {
		out[k] = v
	}
	return out
}

func cloneRequest(r *Request) *Request {
	cp := *r
	cp.RequestedPermissions = cloneMap(r.RequestedPermissions)
	cp.ApprovedPermissions = cloneMap(r.ApprovedPermissions)
	cp.ProtectedBranches = slices.Clone(r.ProtectedBranches)
	cp.AutoMergeBaseBranches = slices.Clone(r.AutoMergeBaseBranches)
	return &cp
}
