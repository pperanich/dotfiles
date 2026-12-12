package giteaproxy

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestIntegrationMergeGuardsAndPayloadRewrite(t *testing.T) {
	var (
		prState    = "open"
		prDraft    = false
		prBaseRef  = "dev"
		prHeadSHA  = "41afecfe88c76e4bf9a0387c97ae808dbaf92751"
		mergeCalls int
		lastBody   map[string]any
	)

	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodGet && r.URL.Path == "/api/v1/repos/pperanich/ferro/pulls/2":
			w.Header().Set("Content-Type", "application/json")
			_ = json.NewEncoder(w).Encode(map[string]any{
				"state": prState,
				"draft": prDraft,
				"base":  map[string]string{"ref": prBaseRef},
				"head":  map[string]string{"sha": prHeadSHA},
			})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/repos/pperanich/ferro/pulls/2/merge":
			mergeCalls++
			lastBody = nil
			_ = json.NewDecoder(r.Body).Decode(&lastBody)
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte(`{"merged":true}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer upstream.Close()

	leases := map[string]Lease{
		"gtb_ferro_merge": {
			Repo:                  "pperanich/ferro",
			Permissions:           map[string]string{"pull_requests": "write"},
			ExpiresAt:             time.Now().Add(time.Hour),
			RequesterID:           "pp-ms1",
			BranchGuard:           true,
			ProtectedRefs:         []string{"refs/heads/main", "refs/heads/master", "refs/heads/dev"},
			AutoMergeBaseBranches: []string{"dev"},
			DenyBranchDelete:      true,
		},
		"gtb_dotfiles_nomerge": {
			Repo:             "pperanich/dotfiles",
			Permissions:      map[string]string{"pull_requests": "write"},
			ExpiresAt:        time.Now().Add(time.Hour),
			RequesterID:      "pp-ms1",
			BranchGuard:      true,
			ProtectedRefs:    []string{"refs/heads/main", "refs/heads/master", "refs/heads/dev"},
			DenyBranchDelete: true,
		},
	}

	proxy, err := New(upstream.URL, "https://broker.local", "hermes-bot", "secret", func(tok string) (Lease, bool) {
		l, ok := leases[tok]
		return l, ok
	})
	if err != nil {
		t.Fatalf("New proxy: %v", err)
	}

	doMerge := func(token, repo string, payload string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodPost, "/api/v1/repos/"+repo+"/pulls/2/merge", strings.NewReader(payload))
		req.Header.Set("Authorization", "token "+token)
		req.Header.Set("Content-Type", "application/json")
		rec := httptest.NewRecorder()
		proxy.ServeHTTP(rec, req)
		return rec
	}

	// 1. Non-opted-in repo is forbidden.
	if rec := doMerge("gtb_dotfiles_nomerge", "pperanich/dotfiles", `{"head_commit_id":"`+prHeadSHA+`"}`); rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 on non-opted-in repo, got %d: %s", rec.Code, rec.Body.String())
	}

	// 2. Missing head_commit_id is rejected.
	if rec := doMerge("gtb_ferro_merge", "pperanich/ferro", `{"Do":"squash"}`); rec.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 without head_commit_id, got %d: %s", rec.Code, rec.Body.String())
	}

	// 3. Explicit force_merge=true is denied.
	if rec := doMerge("gtb_ferro_merge", "pperanich/ferro", `{"head_commit_id":"`+prHeadSHA+`","force_merge":true}`); rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 on force_merge=true, got %d: %s", rec.Code, rec.Body.String())
	}

	// 4. PR targeting main is denied.
	prBaseRef = "main"
	if rec := doMerge("gtb_ferro_merge", "pperanich/ferro", `{"head_commit_id":"`+prHeadSHA+`"}`); rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 on base=main, got %d: %s", rec.Code, rec.Body.String())
	}
	prBaseRef = "dev"

	// 5. Draft PR is denied.
	prDraft = true
	if rec := doMerge("gtb_ferro_merge", "pperanich/ferro", `{"head_commit_id":"`+prHeadSHA+`"}`); rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 on draft PR, got %d: %s", rec.Code, rec.Body.String())
	}
	prDraft = false

	// 6. Closed PR is denied with 409.
	prState = "closed"
	if rec := doMerge("gtb_ferro_merge", "pperanich/ferro", `{"head_commit_id":"`+prHeadSHA+`"}`); rec.Code != http.StatusConflict {
		t.Fatalf("expected 409 on closed PR, got %d: %s", rec.Code, rec.Body.String())
	}
	prState = "open"

	// 7. SHA mismatch returns 409 Conflict.
	if rec := doMerge("gtb_ferro_merge", "pperanich/ferro", `{"head_commit_id":"deadbeef"}`); rec.Code != http.StatusConflict {
		t.Fatalf("expected 409 on SHA mismatch, got %d: %s", rec.Code, rec.Body.String())
	}
	if mergeCalls != 0 {
		t.Fatalf("expected 0 upstream merge calls on denied cases, got %d", mergeCalls)
	}

	// 8. Valid dev merge rewrites Do/flags strictly even if client tries Do=merge or false flags.
	rec := doMerge("gtb_ferro_merge", "pperanich/ferro",
		`{"Do":"merge","head_commit_id":"`+prHeadSHA+`","merge_when_checks_succeed":false,"delete_branch_after_merge":false,"MergeTitleField":"fix(visuals): clean title"}`)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 on valid dev merge, got %d: %s", rec.Code, rec.Body.String())
	}
	if mergeCalls != 1 {
		t.Fatalf("expected 1 upstream merge call, got %d", mergeCalls)
	}
	if lastBody["Do"] != "squash" {
		t.Fatalf("expected rewritten Do=squash, got %#v", lastBody["Do"])
	}
	if lastBody["merge_when_checks_succeed"] != true || lastBody["delete_branch_after_merge"] != true || lastBody["force_merge"] != false {
		t.Fatalf("unexpected rewritten merge flags: %#v", lastBody)
	}
	if lastBody["head_commit_id"] != prHeadSHA || lastBody["MergeTitleField"] != "fix(visuals): clean title" {
		t.Fatalf("unexpected rewritten merge metadata: %#v", lastBody)
	}

	// 9. Direct git push to integration branch dev stays blocked by receive-pack BranchGuard.
	var body bytes.Buffer
	line := "0000000000000000000000000000000000000000 " + prHeadSHA + " refs/heads/dev\x00report-status\n"
	body.Write(pktLine(line))
	body.WriteString("0000")
	pushReq := httptest.NewRequest(http.MethodPost, "/pperanich/ferro.git/git-receive-pack", &body)
	pushReq.Header.Set("Authorization", "token gtb_ferro_merge")
	pushReq.Header.Set("Content-Type", "application/x-git-receive-pack-request")
	leases["gtb_ferro_merge"] = Lease{
		Repo:                  "pperanich/ferro",
		Permissions:           map[string]string{"contents": "write", "pull_requests": "write"},
		ExpiresAt:             time.Now().Add(time.Hour),
		RequesterID:           "pp-ms1",
		BranchGuard:           true,
		ProtectedRefs:         []string{"refs/heads/main", "refs/heads/master", "refs/heads/dev"},
		AutoMergeBaseBranches: []string{"dev"},
		DenyBranchDelete:      true,
	}
	pushRec := httptest.NewRecorder()
	proxy.ServeHTTP(pushRec, pushReq)
	if pushRec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 on direct push to refs/heads/dev, got %d: %s", pushRec.Code, pushRec.Body.String())
	}
}
