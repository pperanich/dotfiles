---
title: "0011: Retire git-token-broker in favor of direct Gitea RBAC and per-UID egress confinement"
description: Retire the custom git-token-broker daemon and route Hermes directly to Gitea over pp-router1's dedicated :8444 HTTPS listener with scoped hermes-bot PATs, Gitea branch/tag protection, and per-UID egress firewalls.
---

## Status

Accepted 2026-12-12.

## Context

`git-token-broker` (`pkgs/git-token-broker`, `modules/services/git-token-broker.nix`) was introduced to broker short-lived, human-approved Git and forge tokens across `pp-nas1`, `pp-ms1`, and `pp-wsl1` over a custom Tailscale mTLS PKI (`:9488` request API and `:9489` Gitea proxy).

In daily operation across a single-owner homelab:

1. **High complexity across five layers**: Maintaining the custom Go server, private mTLS CA (`sops/git-broker-ca.yaml`), three-host SOPS cert distribution, NAS Caddy vhost (`git-broker.prestonperanich.com`), Blackbox/Loki monitors, subprocess re-exec trampolines in `hermes-automation` and `hermes-fleet-policy`, and UI/backend integration in `hermes-rex-cockpit` added substantial surface area and operational fragility.
2. **Most day-to-day Gitea operations were already auto-approved**: Read leases, feature-branch pushes, PR creation/review, and `ferro/dev` auto-merge were all auto-approved on Gitea, leaving the broker primarily duplicating protections that Gitea enforces natively.
3. **Egress confinement still matters independently**: Per-UID egress firewalls (`pf` on `pp-ms1`, `nftables` on `pp-wsl1`) remain essential so a prompt-injected agent or compromised build dependency running as `hermes` cannot reach private LAN/tailnet admin surfaces (router `:443`, NAS `:443`, Unifi, Vaultwarden, Headplane, Home Assistant, or local host services) while still needing normal public internet access for package registries and model APIs.

## Decision

1. **Retire `git-token-broker` completely**: Remove `pkgs/git-token-broker`, `modules/services/git-token-broker.nix`, `bin/gen-broker-certs.sh`, `sops/git-broker-ca.yaml`, the `git-broker.prestonperanich.com` vhost/DNS/Homepage/monitoring rules, and all broker plumbing in `hermes-rex-cockpit`, `hermes-automation`, and `hermes-fleet-policy`.
2. **Route Hermes directly to Gitea on `pp-router1` `:8444`**: Extend `pp-router1`'s dedicated Gitea-only HTTPS listener (`https://gitea.prestonperanich.com:8444`) to bind both LAN (`10.0.0.1`) and Tailscale (`100.64.0.1`, `fd7a:115c:a1e0::1`), open `br-main` TCP `8444`, allow `tag:agent-host -> tag:router:8444` in Headscale ACLs, and rewrite upstream `Location` headers from `:443` to `:8444`. Both `pp-ms1` (`pf`) and `pp-wsl1` (`nftables`) permit `hermes` to reach only `:8444` on the router (never `:443`), keeping every other private vhost unreachable.
3. **Enforce forge boundaries natively in Gitea**:
   - Grant the dedicated non-admin `hermes-bot` account Write collaborator access only on the active homelab repositories (`feed-me`, `dotfiles`, `ferro`, `fuji-recipe-lab`, `passage`, `hermes-wiki`, `hermes-rex-cockpit`) with a single scoped PAT (`read:user`, `write:repository`, `write:issue`).
   - Enforce Gitea Branch Protection on `main` (and `master` where present) blocking non-admin pushes, force-pushes, and merges, plus Protected Tags (`*`) restricted to `pperanich`. On `ferro/dev`, block direct pushes/force-pushes by `hermes-bot` while permitting CI-gated PR merges by `pperanich` and `hermes-bot`.
   - Provide an idempotent `bin/sync-gitea-protection.sh` helper (dry-run by default, `--apply` to enforce) to keep Gitea collaborator, branch, and tag rules aligned.
4. **Scope GitHub write access strictly by repository and ruleset**: Remove GitHub App credentials from the fleet. Where Hermes needs GitHub write access, use per-owner fine-grained PATs (one per resource owner, limited to selected repositories with `Contents: Read and write`, `Pull requests: Read and write`, `Issues: Read and write`, `Actions: Read-only`, `Commit statuses: Read-only`) paired with GitHub Repository Rulesets blocking direct pushes/force-pushes/deletions on `main` and all tag mutations (`*`, `bypass_actors: []`). `pperanich/tmux-agents`, `zerovdd/zerovdd`, and `zerovdd/scoop-bucket` enforce `bypass_actors: []` on `main` as well; `pperanich/dotfiles` grants Repository Admin bypass on `Protect main` so Preston can push directly to `origin main` while keeping `*` tags locked (`bypass_actors: []`). All unselected GitHub repositories remain unauthenticated/read-only.
5. **Wire credentials cleanly via SOPS**:
   - `my.hermesCoordinator.gitea` and `my.hermesWorker.gitea` decrypt `hermes/gitea-token` to a mode-restricted file (`$HERMES_GITEA_TOKEN_FILE`), configure a Nix-store `git` credential helper strictly scoped to `https://gitea.prestonperanich.com:8444` with `url.insteadOf` rewrites, render `tea` login config via `sops.templates`, and export `$HERMES_GITEA_URL` and `$HERMES_GITEA_TOKEN_FILE` so automation jobs and `gitea_queue_integration_merge` talk directly to Gitea without exposing plaintext tokens in environment variables or the Nix store.
   - `my.hermesCoordinator.github` and `my.hermesWorker.github` decrypt per-owner fine-grained PATs (`hermes/github-token-<owner>`) to mode-restricted files (`$HERMES_GITHUB_TOKEN_FILE_<OWNER>`), register an owner-routing `git` credential helper (`useHttpPath = true`, case-insensitive owner matching) with SSH-to-HTTPS `url.insteadOf` rewrites, and install a `lib.hiPrio` `gh` wrapper that injects `GH_TOKEN` per target owner (`-R`, `GH_REPO`, or the repo's GitHub remote) so tokens never leak to unselected owners or hosts.

## Consequences

- **Simpler operations and ergonomics**: Standard `git`, `tea`, `gh`, and direct HTTPS API calls work out of the box on `pp-ms1` and `pp-wsl1` without wrapper commands, lease expiry races, or mTLS certificate rotations.
- **Explicit trade-offs accepted**:
  - `hermes` holds an ambient, revocable `hermes-bot` PAT valid across the 7 assigned Gitea repositories (bounded to feature branches, PRs, issues, and CI-gated `ferro/dev` merges; `main`/`master` and all tags remain protected server-side by Gitea).
  - For GitHub, `hermes` holds two owner-scoped fine-grained PATs (`pperanich`: `dotfiles`, `tmux-agents`; `zerovdd`: `zerovdd`, `scoop-bucket`) bounded by fine-grained repository grants and GitHub Rulesets on `main` and `*` tags (`bypass_actors: []` on all `*` tags and on `main` for `tmux-agents`, `zerovdd`, and `scoop-bucket`; `pperanich/dotfiles` grants Repository Admin bypass on `Protect main` so Preston can push directly to `origin main`, leaving `dotfiles` GitHub `main` policy-guarded while Gitea `main` and all GitHub `*` tags stay server-side locked).
  - Deleting an unprotected feature branch is no longer blocked by an external proxy, and per-action broker audit rows are replaced by Gitea's and GitHub's native activity/PR/commit logs plus Caddy's `:8444` access logs.
  - Because `hermes-bot` can merge approved PRs via Gitea when CI passes, `gitea_queue_integration_merge` in `hermes-fleet-policy` remains gated to profiles with `allow_integration_merge: true` (`critic`) and independently verifies open state, non-draft status, allowed target branch, and `head_sha` before calling `POST /pulls/{n}/merge` (later moved from `dev` to allowlisted app-repo `main` per [ADR 0012](/decisions/0012-direct-main-automerge-for-app-repos/)).
- **Network blast radius unchanged**: Per-UID `pf` and `nftables` egress firewalls remain active, and opening only `:8444` preserves isolation from every other router and NAS vhost on `:443`.
