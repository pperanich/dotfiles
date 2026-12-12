package api

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/mtls"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/peercred"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/store"
)

func resolveRequester(cfg *config.Config, r *http.Request) (mtls.Caller, uint32, bool) {
	if caller, ok := mtls.CallerFromContext(r.Context()); ok {
		return caller, 0, true
	}
	uid, ok := peercred.FromContext(r.Context())
	if ok && cfg.RequestSocket != "" && uid == cfg.RequesterUID {
		return mtls.Caller{
			ID:     config.LocalRequesterID(uid),
			Remote: false,
		}, uid, true
	}
	return mtls.Caller{}, 0, false
}

func NewRequesterHandler(cfg *config.Config, st *store.Store) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/v1/requests", func(w http.ResponseWriter, r *http.Request) {
		caller, uid, ok := resolveRequester(cfg, r)
		if !ok {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "unauthorized requester"})
			return
		}
		if r.Method == http.MethodGet {
			handleRequesterList(w, r, st, caller)
			return
		}
		if r.Method != http.MethodPost {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		var body struct {
			Forge       string            `json:"forge"`
			Repo        string            `json:"repo"`
			Permissions map[string]string `json:"permissions"`
			TTLSeconds  int               `json:"ttl_seconds"`
			Reason      string            `json:"reason"`
			BranchHint  string            `json:"branch_hint"`
		}
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<16)).Decode(&body); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid JSON body"})
			return
		}
		var principal *config.PrincipalConfig
		if caller.Remote {
			p := caller.Policy
			principal = &p
		}
		req, err := st.CreateForPrincipal(body.Forge, body.Repo, body.Permissions, body.TTLSeconds, body.Reason, body.BranchHint, caller.ID, uid, principal)
		if err != nil {
			writeStoreErr(w, err)
			return
		}
		switch cfg.AutoApprovePolicyForPrincipal(body.Forge, body.Repo, body.Permissions, body.BranchHint, principal) {
		case config.AutoApproveRead:
			approved, err := st.Approve(r.Context(), req.ID, nil, req.RequestedTTLSec, "auto-approved read-only policy", "policy:auto-approve-read")
			if err != nil {
				_, _ = st.Reject(req.ID, "auto-approve read-only mint failed", "policy:auto-approve-read")
				writeJSON(w, http.StatusBadGateway, map[string]string{"error": "auto-approve token mint failed"})
				return
			}
			req = approved
		case config.AutoApproveBranchPR:
			opts := store.ApproveOptions{
				BranchGuard:           true,
				ProtectedBranches:     cfg.Gitea.PushProtectedBranches(),
				AutoMergeBaseBranches: cfg.Gitea.AutoMergeBaseBranchesForRepo(req.Repo),
				DenyBranchDelete:      cfg.Gitea.DenyBranchDeleteEnabled(),
			}
			approved, err := st.ApproveWithOptions(r.Context(), req.ID, nil, req.RequestedTTLSec, "auto-approved non-main branch push / PR policy", "policy:auto-approve-branch-pr", opts)
			if err != nil {
				_, _ = st.Reject(req.ID, "auto-approve branch/PR mint failed", "policy:auto-approve-branch-pr")
				writeJSON(w, http.StatusBadGateway, map[string]string{"error": "auto-approve token mint failed"})
				return
			}
			req = approved
		}
		writeJSON(w, http.StatusCreated, map[string]any{
			"request":    req,
			"review_url": st.ReviewURL(req.ID),
		})
	})

	mux.HandleFunc("/v1/requests/", func(w http.ResponseWriter, r *http.Request) {
		caller, _, ok := resolveRequester(cfg, r)
		if !ok {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "unauthorized requester"})
			return
		}
		tail := strings.TrimPrefix(r.URL.Path, "/v1/requests/")
		parts := strings.Split(tail, "/")
		id := parts[0]
		if id == "" {
			writeJSON(w, http.StatusNotFound, map[string]string{"error": "missing request id"})
			return
		}

		if len(parts) == 2 && parts[1] == "revoke" {
			if r.Method != http.MethodPost {
				writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
				return
			}
			req, err := st.RevokeForCaller(r.Context(), id, caller.ID, caller.ID)
			if err != nil {
				writeStoreErr(w, err)
				return
			}
			writeJSON(w, http.StatusOK, map[string]any{"request": req})
			return
		}

		if len(parts) != 1 || r.Method != http.MethodGet {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}

		var wait time.Duration
		if raw := r.URL.Query().Get("wait"); raw != "" {
			d, err := time.ParseDuration(raw)
			if err != nil || d < 0 {
				writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid wait duration"})
				return
			}
			if d > 5*time.Minute {
				d = 5 * time.Minute
			}
			wait = d
		}
		redeem := r.URL.Query().Get("redeem") == "1"
		res, err := st.WaitAndRedeemForCaller(r.Context(), id, caller.ID, caller.Remote, wait, redeem)
		if err != nil {
			writeStoreErr(w, err)
			return
		}
		writeJSON(w, http.StatusOK, res)
	})

	return mux
}

func NewAdminHandler(cfg *config.Config, st *store.Store) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/v1/requests", func(w http.ResponseWriter, r *http.Request) {
		uid, ok := peercred.FromContext(r.Context())
		if !ok || !cfg.IsAdminUID(uid) {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "admin peer UID required"})
			return
		}
		if r.Method != http.MethodGet {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"requests": st.List()})
	})

	mux.HandleFunc("/v1/requests/", func(w http.ResponseWriter, r *http.Request) {
		uid, ok := peercred.FromContext(r.Context())
		if !ok || !cfg.IsAdminUID(uid) {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "admin peer UID required"})
			return
		}
		tail := strings.TrimPrefix(r.URL.Path, "/v1/requests/")
		parts := strings.Split(tail, "/")
		id := parts[0]
		if id == "" {
			writeJSON(w, http.StatusNotFound, map[string]string{"error": "missing request id"})
			return
		}
		if len(parts) == 1 && r.Method == http.MethodGet {
			req, err := st.Get(id)
			if err != nil {
				writeStoreErr(w, err)
				return
			}
			writeJSON(w, http.StatusOK, map[string]any{"request": req, "review_url": st.ReviewURL(id)})
			return
		}
		if len(parts) != 2 || r.Method != http.MethodPost {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		switch parts[1] {
		case "approve":
			var body struct {
				Permissions map[string]string `json:"permissions"`
				TTLSeconds  int               `json:"ttl_seconds"`
				Note        string            `json:"note"`
			}
			if err := decodeOptionalJSON(w, r, &body); err != nil {
				writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid JSON body"})
				return
			}
			req, err := st.Approve(r.Context(), id, body.Permissions, body.TTLSeconds, body.Note, "admin-cli")
			if err != nil {
				writeStoreErr(w, err)
				return
			}
			writeJSON(w, http.StatusOK, map[string]any{"request": req})
		case "reject":
			var body struct {
				Reason string `json:"reason"`
			}
			if err := decodeOptionalJSON(w, r, &body); err != nil {
				writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid JSON body"})
				return
			}
			req, err := st.Reject(id, body.Reason, "admin-cli")
			if err != nil {
				writeStoreErr(w, err)
				return
			}
			writeJSON(w, http.StatusOK, map[string]any{"request": req})
		case "revoke":
			req, err := st.Revoke(r.Context(), id, "admin-cli")
			if err != nil {
				writeStoreErr(w, err)
				return
			}
			writeJSON(w, http.StatusOK, map[string]any{"request": req})
		default:
			writeJSON(w, http.StatusNotFound, map[string]string{"error": "unknown action"})
		}
	})
	return mux
}

// handleRequesterList exposes sanitized request metadata and review URLs for the caller.
func handleRequesterList(w http.ResponseWriter, r *http.Request, st *store.Store, caller mtls.Caller) {
	statusFilter := strings.TrimSpace(r.URL.Query().Get("status"))
	switch statusFilter {
	case "", string(store.StatusPending), string(store.StatusApproved),
		string(store.StatusRejected), string(store.StatusRevoked), string(store.StatusExpired):
	default:
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid status filter"})
		return
	}
	limit := 50
	if raw := strings.TrimSpace(r.URL.Query().Get("limit")); raw != "" {
		n, err := strconv.Atoi(raw)
		if err != nil || n < 1 || n > 200 {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "limit must be between 1 and 200"})
			return
		}
		limit = n
	}
	type item struct {
		Request   store.Request `json:"request"`
		ReviewURL string        `json:"review_url"`
	}
	all := st.List()
	items := make([]item, 0, min(len(all), limit))
	for _, req := range all {
		if !caller.Policy.CanListAllMetadata && req.RequesterID != caller.ID {
			continue
		}
		if statusFilter != "" && string(req.Status) != statusFilter {
			continue
		}
		items = append(items, item{
			Request:   req,
			ReviewURL: st.ReviewURL(req.ID),
		})
		if len(items) >= limit {
			break
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"requests": items})
}

// decodeOptionalJSON handles both fixed-length and Transfer-Encoding: chunked bodies safely.
func decodeOptionalJSON(w http.ResponseWriter, r *http.Request, dst any) error {
	if r.Body == nil || r.ContentLength == 0 {
		return nil
	}
	err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<16)).Decode(dst)
	if errors.Is(err, io.EOF) {
		return nil
	}
	return err
}

func writeStoreErr(w http.ResponseWriter, err error) {
	switch {
	case errors.Is(err, store.ErrNotFound):
		writeJSON(w, http.StatusNotFound, map[string]string{"error": err.Error()})
	case errors.Is(err, store.ErrForbidden):
		writeJSON(w, http.StatusForbidden, map[string]string{"error": err.Error()})
	case errors.Is(err, store.ErrInvalidState):
		writeJSON(w, http.StatusConflict, map[string]string{"error": err.Error()})
	case errors.Is(err, store.ErrRateLimited):
		writeJSON(w, http.StatusTooManyRequests, map[string]string{"error": err.Error()})
	default:
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
	}
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}
