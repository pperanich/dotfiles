package giteaproxy

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func pktLine(payload string) []byte {
	return []byte(fmt.Sprintf("%04x%s", len(payload)+4, payload))
}

func makeReceivePackBody(lines []string, trailing []byte) []byte {
	var b bytes.Buffer
	for _, line := range lines {
		b.Write(pktLine(line))
	}
	b.WriteString("0000")
	b.Write(trailing)
	return b.Bytes()
}

func TestReceivePackBranchGuardAndStreaming(t *testing.T) {
	var upstreamHits atomic.Int32
	var lastSum [32]byte
	var lastLen int
	var lastMethodOverride string

	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		upstreamHits.Add(1)
		lastMethodOverride = r.Header.Get("X-HTTP-Method-Override")
		data, err := io.ReadAll(r.Body)
		if err != nil {
			http.Error(w, err.Error(), http.StatusInternalServerError)
			return
		}
		lastSum = sha256.Sum256(data)
		lastLen = len(data)
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("ok"))
	}))
	defer upstream.Close()

	leases := map[string]Lease{
		"guarded": {
			Repo:             "pperanich/feed-me",
			Permissions:      map[string]string{"contents": "write", "pull_requests": "write"},
			ExpiresAt:        time.Now().Add(time.Hour),
			RequesterID:      "mtls:pp-ms1/hermes",
			BranchGuard:      true,
			ProtectedRefs:    []string{"refs/heads/main", "refs/heads/master"},
			DenyBranchDelete: true,
		},
		"guarded_allow_del": {
			Repo:             "pperanich/feed-me",
			Permissions:      map[string]string{"contents": "write"},
			ExpiresAt:        time.Now().Add(time.Hour),
			RequesterID:      "mtls:pp-ms1/hermes",
			BranchGuard:      true,
			ProtectedRefs:    []string{"refs/heads/main", "refs/heads/master"},
			DenyBranchDelete: false,
		},
		"guarded_empty_prot": {
			Repo:             "pperanich/feed-me",
			Permissions:      map[string]string{"contents": "write"},
			ExpiresAt:        time.Now().Add(time.Hour),
			RequesterID:      "mtls:pp-ms1/hermes",
			BranchGuard:      true,
			ProtectedRefs:    nil,
			DenyBranchDelete: true,
		},
	}

	proxy, err := New(upstream.URL, "https://100.64.0.3:9489", "hermes-bot", "upstream-pass", func(tok string) (Lease, bool) {
		l, ok := leases[tok]
		return l, ok
	})
	if err != nil {
		t.Fatalf("New proxy: %v", err)
	}

	zero40 := strings.Repeat("0", 40)
	old40 := strings.Repeat("a", 40)
	new40 := strings.Repeat("b", 40)
	old64 := strings.Repeat("c", 64)
	new64 := strings.Repeat("d", 64)

	postPush := func(tok, path string, body []byte, contentType string, headers map[string]string) *httptest.ResponseRecorder {
		rec := httptest.NewRecorder()
		var rdr io.Reader
		if body != nil {
			rdr = bytes.NewReader(body)
		}
		req := httptest.NewRequest(http.MethodPost, path, rdr)
		req.SetBasicAuth("git-broker", tok)
		if contentType != "" {
			req.Header.Set("Content-Type", contentType)
		}
		for k, v := range headers {
			req.Header.Add(k, v)
		}
		proxy.ServeHTTP(rec, req)
		return rec
	}

	const rpCT = "application/x-git-receive-pack-request"

	// 1. Forbidden ref updates must fail with 403 and send zero requests upstream.
	forbiddenBodies := []struct {
		name    string
		tok     string
		path    string
		body    []byte
		ct      string
		headers map[string]string
	}{
		{
			name: "push main",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{old40 + " " + new40 + " refs/heads/main\x00report-status\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "push main without .git suffix",
			tok:  "guarded",
			path: "/pperanich/feed-me/git-receive-pack",
			body: makeReceivePackBody([]string{old40 + " " + new40 + " refs/heads/main\x00report-status\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "push MAIN case fold",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{old40 + " " + new40 + " refs/heads/MAIN\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "push master",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{old40 + " " + new40 + " refs/heads/master\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "multi-ref atomic reject feat + main",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{
				zero40 + " " + new40 + " refs/heads/feat/ok\x00report-status\n",
				old40 + " " + new40 + " refs/heads/main\n",
			}, []byte("PACK")),
			ct: rpCT,
		},
		{
			name: "double slash main",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{old40 + " " + new40 + " refs/heads//main\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "dotdot branch ref",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{old40 + " " + new40 + " refs/heads/foo/../main\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "lock suffix branch ref",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{old40 + " " + new40 + " refs/heads/feat.lock\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "tag push blocked",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{zero40 + " " + new40 + " refs/tags/v1.0.0\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "agit refs/for/main blocked",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{zero40 + " " + new40 + " refs/for/main\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "refs/pull blocked",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{zero40 + " " + new40 + " refs/pull/1/head\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "refs/notes blocked",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{zero40 + " " + new40 + " refs/notes/commits\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "HEAD blocked",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{old40 + " " + new40 + " HEAD\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "branch delete blocked by default",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{old40 + " " + zero40 + " refs/heads/feat/old\x00report-status\n"}, nil),
			ct:   rpCT,
		},
		{
			name:    "gzip encoding blocked",
			tok:     "guarded",
			path:    "/pperanich/feed-me.git/git-receive-pack",
			body:    makeReceivePackBody([]string{zero40 + " " + new40 + " refs/heads/feat/ok\n"}, []byte("PACK")),
			ct:      rpCT,
			headers: map[string]string{"Content-Encoding": "gzip"},
		},
		{
			name:    "identity plus gzip encoding blocked",
			tok:     "guarded",
			path:    "/pperanich/feed-me.git/git-receive-pack",
			body:    makeReceivePackBody([]string{zero40 + " " + new40 + " refs/heads/feat/ok\n"}, []byte("PACK")),
			ct:      rpCT,
			headers: map[string]string{"Content-Encoding": "identity, gzip"},
		},
		{
			name: "missing content type",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{zero40 + " " + new40 + " refs/heads/feat/ok\n"}, []byte("PACK")),
			ct:   "",
		},
		{
			name: "push-cert signed push blocked",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{"push-cert\x00report-status\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "empty command list blocked",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: []byte("0000"),
			ct:   rpCT,
		},
		{
			name: "delim packet 0001 blocked",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: []byte("00010000"),
			ct:   rpCT,
		},
		{
			name: "NUL in second command blocked",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{
				zero40 + " " + new40 + " refs/heads/feat/a\x00report-status\n",
				zero40 + " " + new40 + " refs/heads/feat/b\x00quiet\n",
			}, []byte("PACK")),
			ct: rpCT,
		},
		{
			name: "mismatched sha1/sha256 lengths blocked",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{
				old40 + " " + new40 + " refs/heads/feat/a\n",
				old64 + " " + new64 + " refs/heads/feat/b\n",
			}, []byte("PACK")),
			ct: rpCT,
		},
		{
			name: "empty protected refs fails closed",
			tok:  "guarded_empty_prot",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: makeReceivePackBody([]string{zero40 + " " + new40 + " refs/heads/feat/ok\n"}, []byte("PACK")),
			ct:   rpCT,
		},
		{
			name: "oversized header exceeds 256 KiB",
			tok:  "guarded",
			path: "/pperanich/feed-me.git/git-receive-pack",
			body: bytes.Repeat(pktLine(old40+" "+new40+" refs/heads/feat/ok\n"), 3000),
			ct:   rpCT,
		},
	}

	for _, tc := range forbiddenBodies {
		rec := postPush(tc.tok, tc.path, tc.body, tc.ct, tc.headers)
		if rec.Code != http.StatusForbidden {
			t.Errorf("%s: expected 403, got %d (%s)", tc.name, rec.Code, rec.Body.String())
		}
	}
	if upstreamHits.Load() != 0 {
		t.Fatalf("expected 0 upstream hits for forbidden pushes, got %d", upstreamHits.Load())
	}

	// 2. Allowed branch push with shallow line + 2 MiB packfile streams byte-for-byte identically.
	bigPack := bytes.Repeat([]byte("PACKDATA01234567"), 128*1024)
	fullBody := makeReceivePackBody([]string{
		"shallow " + old40 + "\n",
		old40 + " " + new40 + " refs/heads/feat/ci-fix\x00report-status side-band-64k agent=git/2.47\n",
	}, bigPack)
	wantSum := sha256.Sum256(fullBody)

	rec := postPush("guarded", "/pperanich/feed-me.git/git-receive-pack", fullBody, rpCT, map[string]string{
		"X-HTTP-Method-Override": "DELETE",
	})
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 on allowed feature push, got %d: %s", rec.Code, rec.Body.String())
	}
	if lastLen != len(fullBody) || lastSum != wantSum {
		t.Fatalf("packfile replay corrupted: got len=%d sum=%s, want len=%d sum=%s",
			lastLen, hex.EncodeToString(lastSum[:8]), len(fullBody), hex.EncodeToString(wantSum[:8]))
	}
	if lastMethodOverride != "" {
		t.Fatalf("expected X-HTTP-Method-Override stripped, got %q", lastMethodOverride)
	}

	// 3. SHA-256 64-hex OIDs work on non-protected branch.
	sha256Body := makeReceivePackBody([]string{old64 + " " + new64 + " refs/heads/feat/sha256\x00object-format=sha256\n"}, []byte("PACK"))
	rec = postPush("guarded", "/pperanich/feed-me.git/git-receive-pack", sha256Body, rpCT, nil)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 on sha256 feature push, got %d: %s", rec.Code, rec.Body.String())
	}

	// 4. Branch delete succeeds when DenyBranchDelete is false.
	delBody := makeReceivePackBody([]string{old40 + " " + zero40 + " refs/heads/feat/old\n"}, nil)
	rec = postPush("guarded_allow_del", "/pperanich/feed-me.git/git-receive-pack", delBody, rpCT, nil)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 when DenyBranchDelete=false, got %d: %s", rec.Code, rec.Body.String())
	}

	// 5. Real HTTP server check with chunked body (ContentLength == -1) and Expect: 100-continue.
	proxySrv := httptest.NewServer(proxy)
	defer proxySrv.Close()

	pr, pw := io.Pipe()
	go func() {
		_, _ = pw.Write(fullBody)
		_ = pw.Close()
	}()
	chunkReq, err := http.NewRequest(http.MethodPost, proxySrv.URL+"/pperanich/feed-me.git/git-receive-pack", pr)
	if err != nil {
		t.Fatal(err)
	}
	chunkReq.SetBasicAuth("git-broker", "guarded")
	chunkReq.Header.Set("Content-Type", rpCT)
	chunkReq.Header.Set("Expect", "100-continue")
	resp, err := http.DefaultClient.Do(chunkReq)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusOK || lastSum != wantSum {
		t.Fatalf("chunked push failed: status=%d sum_match=%v", resp.StatusCode, lastSum == wantSum)
	}

	// 6. Reverse-PR protection: POST /pulls/{n}/update is forbidden on BranchGuard leases.
	rec = httptest.NewRecorder()
	updReq := httptest.NewRequest(http.MethodPost, "/api/v1/repos/pperanich/feed-me/pulls/7/update", nil)
	updReq.SetBasicAuth("git-broker", "guarded")
	proxy.ServeHTTP(rec, updReq)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 on guarded POST /pulls/7/update, got %d: %s", rec.Code, rec.Body.String())
	}
}
