package api_test

import (
	"encoding/json"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/api"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/forge"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/peercred"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/store"
)

func TestGiteaIntegrationBranchValidationAndLeasePopulation(t *testing.T) {
	myUID := uint32(os.Getuid())
	sockDir, err := os.MkdirTemp("/tmp", "gtbint")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(sockDir) })

	baseCfg := func() config.Config {
		return config.Config{
			RequestSocket: filepath.Join(sockDir, "r.s"),
			RequesterUID:  myUID,
			StateDir:      t.TempDir(),
			Gitea: &config.GiteaConfig{
				Enabled:                 true,
				BaseURL:                 "https://gitea.example.test",
				ProxyListen:             "127.0.0.1:9486",
				BotUsername:             "hermes-bot",
				BotPasswordFile:         "/dev/null",
				AllowedRepos:            []string{"pperanich/ferro", "pperanich/dotfiles"},
				AllowedPermissions:      map[string][]string{"contents": {"read", "write"}, "pull_requests": {"read", "write"}},
				AutoApproveRead:         true,
				AutoApproveBranchPush:   true,
				AutoApprovePullRequests: true,
				ProtectedBranches:       []string{"main", "master"},
				IntegrationBranches:     []string{"dev"},
				AutoMergeRepos:          []string{"pperanich/ferro"},
			},
		}
	}

	// 1. Overlapping integration_branches and protected_branches fails validation.
	badOverlap := baseCfg()
	badOverlap.Gitea.IntegrationBranches = []string{"main"}
	if err := badOverlap.NormalizeAndValidate(); err == nil {
		t.Fatal("expected overlap between integration_branches and protected_branches to fail")
	}

	// 2. auto_merge_repos without integration_branches fails validation.
	badNoInt := baseCfg()
	badNoInt.Gitea.IntegrationBranches = nil
	if err := badNoInt.NormalizeAndValidate(); err == nil {
		t.Fatal("expected auto_merge_repos without integration_branches to fail")
	}

	// 3. auto_merge_repos outside allowed_repos fails validation.
	badRepo := baseCfg()
	badRepo.Gitea.AutoMergeRepos = []string{"pperanich/unknown"}
	if err := badRepo.NormalizeAndValidate(); err == nil {
		t.Fatal("expected auto_merge_repos outside allowed_repos to fail")
	}

	// 4. Valid config blocks direct push hint to dev, grants dev merge to ferro only, not dotfiles.
	cfg := baseCfg()
	if err := cfg.NormalizeAndValidate(); err != nil {
		t.Fatalf("NormalizeAndValidate: %v", err)
	}
	if kind := cfg.AutoApprovePolicyForPrincipal("gitea", "pperanich/ferro", map[string]string{"contents": "write"}, "dev", nil); kind != config.AutoApproveNone {
		t.Fatalf("expected direct push hint to dev to require human approval, got %q", kind)
	}

	gt := &fakeForge{name: "gitea"}
	st, err := store.New(&cfg, forge.NewRegistry(gt))
	if err != nil {
		t.Fatalf("store.New: %v", err)
	}

	reqLn, err := net.Listen("unix", cfg.RequestSocket)
	if err != nil {
		t.Fatal(err)
	}
	defer reqLn.Close()
	reqSrv := &http.Server{ConnContext: peercred.ConnContext, Handler: api.NewRequesterHandler(&cfg, st)}
	defer reqSrv.Close()
	go func() { _ = reqSrv.Serve(peercred.WrapListener(reqLn)) }()

	reqClient := unixClient(cfg.RequestSocket)
	createReq := func(repo string) store.Request {
		t.Helper()
		payload := `{"forge":"gitea","repo":"` + repo + `","permissions":{"pull_requests":"write"},"ttl_seconds":300,"reason":"test integration merge policy"}`
		resp, err := reqClient.Post("http://unix/v1/requests", "application/json", strings.NewReader(payload))
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusCreated {
			t.Fatalf("expected 201 for %s, got %d", repo, resp.StatusCode)
		}
		var out struct {
			Request store.Request `json:"request"`
		}
		if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
			t.Fatalf("decode: %v", err)
		}
		return out.Request
	}

	ferroReq := createReq("pperanich/ferro")
	if ferroReq.Status != store.StatusApproved {
		t.Fatalf("expected ferro PR lease auto-approved, got %s", ferroReq.Status)
	}
	if !slices.Equal(ferroReq.AutoMergeBaseBranches, []string{"dev"}) {
		t.Fatalf("expected ferro AutoMergeBaseBranches=[dev], got %#v", ferroReq.AutoMergeBaseBranches)
	}
	if !slices.Contains(ferroReq.ProtectedBranches, "dev") {
		t.Fatalf("expected dev in ferro push ProtectedBranches, got %#v", ferroReq.ProtectedBranches)
	}

	dotReq := createReq("pperanich/dotfiles")
	if dotReq.Status != store.StatusApproved {
		t.Fatalf("expected dotfiles PR lease auto-approved, got %s", dotReq.Status)
	}
	if len(dotReq.AutoMergeBaseBranches) != 0 {
		t.Fatalf("expected dotfiles AutoMergeBaseBranches empty, got %#v", dotReq.AutoMergeBaseBranches)
	}
}
