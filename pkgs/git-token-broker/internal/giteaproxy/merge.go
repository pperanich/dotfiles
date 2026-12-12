package giteaproxy

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/url"
	"strings"
)

const (
	maxMergeRequestBytes = 64 << 10
	maxMergeMetaBytes    = 1 << 20
	maxMergeTitleChars   = 256
	maxMergeMessageChars = 8192
)

type mergeClientRequest struct {
	Do                     string `json:"Do"`
	HeadCommitID           string `json:"head_commit_id"`
	MergeTitleField        string `json:"MergeTitleField"`
	MergeMessageField      string `json:"MergeMessageField"`
	ForceMerge             bool   `json:"force_merge"`
	MergeWhenChecksSucceed *bool  `json:"merge_when_checks_succeed"`
	DeleteBranchAfterMerge *bool  `json:"delete_branch_after_merge"`
}

type upstreamPullInfo struct {
	State string `json:"state"`
	Draft bool   `json:"draft"`
	Base  struct {
		Ref string `json:"ref"`
	} `json:"base"`
	Head struct {
		SHA string `json:"sha"`
	} `json:"head"`
}

func isPullMergePath(path, repo string) (string, bool) {
	prefix := "/api/v1/repos/" + repo + "/pulls/"
	if !strings.HasPrefix(path, prefix) {
		return "", false
	}
	rest := strings.TrimPrefix(path, prefix)
	segs := strings.Split(rest, "/")
	if len(segs) != 2 || !numericSegment.MatchString(segs[0]) || segs[1] != "merge" {
		return "", false
	}
	return segs[0], true
}

func isAllowedIntegrationBase(baseRef string, allowed []string) bool {
	trimmed := strings.TrimPrefix(strings.TrimSpace(baseRef), "refs/heads/")
	if trimmed == "" || strings.EqualFold(trimmed, "main") || strings.EqualFold(trimmed, "master") {
		return false
	}
	for _, candidate := range allowed {
		if strings.EqualFold(trimmed, strings.TrimPrefix(strings.TrimSpace(candidate), "refs/heads/")) {
			return true
		}
	}
	return false
}

// serveIntegrationMerge validates upstream PR state/base/head SHA and enforces squash + CI-gated auto-merge.
func (p *Proxy) serveIntegrationMerge(w http.ResponseWriter, r *http.Request, lease Lease, prNum string) {
	if len(lease.AutoMergeBaseBranches) == 0 {
		http.Error(w, "merging pull requests via broker lease is forbidden", http.StatusForbidden)
		return
	}
	if r.Body == nil {
		http.Error(w, "merge request body with head_commit_id is required", http.StatusBadRequest)
		return
	}
	rawBody, err := io.ReadAll(io.LimitReader(r.Body, maxMergeRequestBytes+1))
	if err != nil {
		http.Error(w, "failed reading merge request body", http.StatusBadRequest)
		return
	}
	if len(rawBody) > maxMergeRequestBytes {
		http.Error(w, "merge request body exceeds limit", http.StatusRequestEntityTooLarge)
		return
	}
	var reqBody mergeClientRequest
	if err := json.Unmarshal(rawBody, &reqBody); err != nil {
		http.Error(w, "invalid JSON merge request body", http.StatusBadRequest)
		return
	}
	if reqBody.ForceMerge {
		log.Printf("giteaproxy: denied integration merge force_merge=true caller=%s repo=%s pr=%s", lease.RequesterID, lease.Repo, prNum)
		http.Error(w, "force_merge is forbidden on integration merges", http.StatusForbidden)
		return
	}
	headCommit := strings.TrimSpace(reqBody.HeadCommitID)
	if headCommit == "" {
		http.Error(w, "head_commit_id is required for integration merges", http.StatusBadRequest)
		return
	}

	prPath := "/api/v1/repos/" + lease.Repo + "/pulls/" + prNum
	prURL := p.upstream.ResolveReference(&url.URL{Path: prPath})
	getReq, err := http.NewRequestWithContext(r.Context(), http.MethodGet, prURL.String(), nil)
	if err != nil {
		http.Error(w, "invalid upstream PR request", http.StatusInternalServerError)
		return
	}
	getReq.SetBasicAuth(p.botUser, p.botPass)
	getReq.Header.Set("Accept", "application/json")
	getResp, err := p.artifactClient.Do(getReq)
	if err != nil {
		http.Error(w, "upstream PR lookup failed", http.StatusBadGateway)
		return
	}
	defer getResp.Body.Close()
	if getResp.StatusCode == http.StatusNotFound {
		http.Error(w, "pull request not found", http.StatusNotFound)
		return
	}
	if getResp.StatusCode != http.StatusOK {
		http.Error(w, fmt.Sprintf("upstream PR lookup returned HTTP %d", getResp.StatusCode), http.StatusBadGateway)
		return
	}
	var prInfo upstreamPullInfo
	if err := json.NewDecoder(io.LimitReader(getResp.Body, maxMergeMetaBytes)).Decode(&prInfo); err != nil {
		http.Error(w, "invalid upstream PR metadata", http.StatusBadGateway)
		return
	}
	if !strings.EqualFold(prInfo.State, "open") {
		http.Error(w, fmt.Sprintf("pull request #%s is %q, expected open", prNum, prInfo.State), http.StatusConflict)
		return
	}
	if prInfo.Draft {
		log.Printf("giteaproxy: denied draft integration merge caller=%s repo=%s pr=%s", lease.RequesterID, lease.Repo, prNum)
		http.Error(w, "draft pull requests cannot be auto-merged", http.StatusForbidden)
		return
	}
	if !isAllowedIntegrationBase(prInfo.Base.Ref, lease.AutoMergeBaseBranches) {
		log.Printf("giteaproxy: denied integration merge base=%q caller=%s repo=%s pr=%s", prInfo.Base.Ref, lease.RequesterID, lease.Repo, prNum)
		http.Error(w, fmt.Sprintf("pull request base branch %q is not an allowed integration branch", prInfo.Base.Ref), http.StatusForbidden)
		return
	}
	if prInfo.Head.SHA == "" || !strings.EqualFold(headCommit, prInfo.Head.SHA) {
		log.Printf("giteaproxy: denied integration merge sha mismatch caller=%s repo=%s pr=%s want=%s got=%s",
			lease.RequesterID, lease.Repo, prNum, headCommit, prInfo.Head.SHA)
		http.Error(w, fmt.Sprintf("head_commit_id mismatch: expected %s, upstream head is %s", headCommit, prInfo.Head.SHA), http.StatusConflict)
		return
	}

	// Reconstruct the upstream merge body strictly from allowlisted fields.
	outPayload := map[string]any{
		"Do":                        "squash",
		"head_commit_id":            prInfo.Head.SHA,
		"merge_when_checks_succeed": true,
		"delete_branch_after_merge": true,
		"force_merge":               false,
	}
	if title := strings.TrimSpace(reqBody.MergeTitleField); title != "" {
		if len(title) > maxMergeTitleChars {
			title = title[:maxMergeTitleChars]
		}
		outPayload["MergeTitleField"] = title
	}
	if msg := strings.TrimSpace(reqBody.MergeMessageField); msg != "" {
		if len(msg) > maxMergeMessageChars {
			msg = msg[:maxMergeMessageChars]
		}
		outPayload["MergeMessageField"] = msg
	}
	encoded, err := json.Marshal(outPayload)
	if err != nil {
		http.Error(w, "failed encoding merge payload", http.StatusInternalServerError)
		return
	}

	mergeURL := p.upstream.ResolveReference(&url.URL{Path: prPath + "/merge"})
	postReq, err := http.NewRequestWithContext(r.Context(), http.MethodPost, mergeURL.String(), bytes.NewReader(encoded))
	if err != nil {
		http.Error(w, "invalid upstream merge request", http.StatusInternalServerError)
		return
	}
	postReq.SetBasicAuth(p.botUser, p.botPass)
	postReq.Header.Set("Content-Type", "application/json")
	postReq.Header.Set("Accept", "application/json")
	postResp, err := p.artifactClient.Do(postReq)
	if err != nil {
		http.Error(w, "upstream merge request failed", http.StatusBadGateway)
		return
	}
	defer postResp.Body.Close()

	log.Printf("giteaproxy: integration-merge repo=%s pr=%s base=%s sha=%s caller=%s status=%d",
		lease.Repo, prNum, prInfo.Base.Ref, prInfo.Head.SHA, lease.RequesterID, postResp.StatusCode)
	if ct := postResp.Header.Get("Content-Type"); ct != "" {
		w.Header().Set("Content-Type", ct)
	}
	w.WriteHeader(postResp.StatusCode)
	_, _ = io.Copy(w, io.LimitReader(postResp.Body, maxMergeMetaBytes))
}
