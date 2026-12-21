---
title: "0012: Guarded direct-to-main squash auto-merge for app repositories"
description: Retire long-lived dev integration branches and allow the read-only critic profile to queue CI-gated squash auto-merges directly into main on opted-in app repositories while keeping dotfiles human-merged.
---

## Status

Accepted 2026-12-12.

## Context

After deploying `hermes-fleet-policy` and Gitea `dev` branch protections across the 4 app repositories (`pperanich/ferro`, `pperanich/feed-me`, `pperanich/fuji-recipe-lab`, `pperanich/passage`), real operation showed immediate friction from maintaining a second trunk:

1. **Two-trunk drift**: Human PRs naturally target `main` (e.g., `feed-me` PR #89 and #90), immediately leaving `dev` behind `main`, while bot merges on `ferro/dev` piled up waiting on manual `dev -> main` rollup PRs and `fuji-recipe-lab/dev` accumulated CI-trigger diffs solely to test `dev`.
2. **Double branch choreography**: Kanban worktrees branch from local `HEAD` (`main`), forcing every orchestrator to fetch/rebase onto `origin/dev` and creating ongoing rollup and back-merge chores.
3. **Existing promotion gates already sit downstream of `main`**:
   - `ferro`, `fuji-recipe-lab`, and `passage` run no production deploys on `push: main` (only CI and path-filtered Starlight docs).
   - `feed-me` already implements trunk-based continuous delivery from `main` (`CI / Presubmit` -> `release.yml` dev Argo CD + E2E -> `promote-staging.yml` every 6h -> `promote-prod.yml` 4h soak + Prometheus + GlitchTip + `Hold-Prod`/overlay/terraform/schema safety brakes). A separate `dev` git branch bypassed that pipeline instead of exercising it.

## Decision

1. **Retire `dev` branches across all 4 app repositories**: Roll `ferro/dev` into `ferro/main`, delete the obsolete `dev` branches, and have `bin/sync-gitea-protection.sh` delete stale `dev` branch protection rules.
2. **Enable guarded direct-to-`main` squash auto-merge on opted-in app repositories**:
   - In `bin/sync-gitea-protection.sh`, configure `main` on `ferro`, `feed-me`, `fuji-recipe-lab`, and `passage` with `push_whitelist_usernames: ["pperanich"]`, `enable_force_push: false`, `merge_whitelist_usernames: ["pperanich", "hermes-bot"]`, `block_on_rejected_reviews: true`, `dismiss_stale_approvals: true`, and each repo's exact required PR status check (`conformance`, `CI / Presubmit`, `CI / Rust Workspace, Lint & Codegen`, `CI / check`).
   - Keep `pperanich/dotfiles`, `pperanich/hermes-wiki`, and `pperanich/hermes-rex-cockpit` strictly human-merged on `main` (`merge_whitelist_usernames: ["pperanich"]`), and keep `*` tag protection locked to `pperanich` on every repo.
3. **Keep `hermes-fleet-policy` fail-closed and give `critic` read-only PR inspection**:
   - `gitea_queue_integration_merge` in `pkgs/hermes-fleet-policy` remains exclusive to profiles with `allow_integration_merge: true` (`critic`), requires a non-empty `allowed_integration_repos` allowlist (failing closed if omitted), hard-denies `pperanich/dotfiles` in code, and verifies open state, non-draft status, allowed target branch (`main`), and exact reviewed `head_sha` before calling `POST /pulls/{n}/merge` with `Do: "squash"`, `merge_when_checks_succeed: true`, `delete_branch_after_merge: true`, and `force_merge: false`.
   - Add read-only `gitea_inspect_pr` under `fleet_merge` so `critic` (which has `terminal` disabled) can independently fetch PR metadata, diff, files, and CI status from `$HERMES_GITEA_URL`.
4. **Separate automated human-PR review from Kanban `@critic` review**: Scope `gitea-pr-critic` (`pkgs/hermes-automation`) to skip `hermes-bot`-authored PRs, raise `--max-turns` from `3` to `10`, and add per-SHA failure backoff so it never double-reviews Kanban PRs or blocks Gitea auto-merge.

## Consequences

- **Single trunk everywhere**: Orchestrators, Kanban worktrees, CI workflows, and human checkouts on `pp-ml1` all converge on `main` with zero rollup or back-merge drift.
- **Reversible, CI-gated landings**: Direct pushes and force-pushes to `main` remain blocked server-side by Gitea; every bot change lands as a single squash commit after `@critic` audit and green required CI.
- **Explicit trade-off on `feed-me`**: Merging to `feed-me/main` enters the automated `dev -> staging -> 4h soak -> prod` CD pipeline, relying on `CI / Presubmit`, `@critic` scrutiny on migrations/Terraform/overlays/auth, and `feed-me`'s built-in soak/safety-brake auto-holds.
- **Follow-up hardening (`2026-12-20`)**: `feed-me` enforces `block_on_outdated_branch: true` on `main` so PRs re-run `CI / Presubmit` against current `main` before auto-merge. `hermes-fleet-policy` exposes `gitea_submit_pr_review` under `fleet_merge`, authenticated strictly via `HERMES_GITEA_CRITIC_TOKEN_FILE` (`my.hermesCoordinator.gitea.criticTokenSecret`) so a dedicated read-only `hermes-critic` account can post formal reviews without sharing `hermes-bot`'s token. `bin/sync-gitea-protection.sh` grants `hermes-critic` `read` access when present and gates `required_approvals` via `GITEA_FEEDME_REQUIRED_APPROVALS` (default `0` during rollout).
