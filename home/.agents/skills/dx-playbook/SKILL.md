---
name: dx-playbook
description: >-
  Authoritative developer-velocity playbook distilled from feed-me covering mise task layout,
  local dev and Cargo speedups, BoltFFI/WASM packaging and receipts, path-filtered CI/Presubmit,
  zero-dep static lint crates, App Store Connect and Google Play Fastlane, dev->staging->prod
  GitOps and Terraform gates, SOPS/secretspec secrets, observability/FinOps, and autonomous AI
  diagnostics. Activate when setting up, auditing, or modifying build, CI, mobile store, release,
  deploy, secrets, or guardrail workflows in ferro, fuji-recipe-lab, or any repository.
---

# Developer Velocity and DX Playbook

Use this playbook whenever designing, bootstrapping, auditing, or modifying developer tooling, CI/CD, FFI packaging, mobile store releases, GitOps promotion gates, secrets management, or observability in `ferro`, `fuji-recipe-lab`, or any multi-platform repository.

## 1. Locating the Playbook

Resolve the live `hermes-wiki` directory in this order and read **only** the 1-2 files relevant to the current task (never bulk-load all 11 files):

1. `$HERMES_WIKI_DIR/workflows/dx-playbook` (when set)
2. `~/Documents/repos/personal/hermes-wiki/workflows/dx-playbook` (workstations such as `pp-ml1`)
3. `/Users/hermes/wiki/workflows/dx-playbook` (`pp-ms1` Hermes host and local Rex workers)
4. Fallback (remote Linux workers such as `pp-wsl1` without a local wiki checkout): query the `qmd` MCP server if available, inspect `pperanich/hermes-wiki` read-only via Gitea (`tea` / `git`), or inspect `feed-me` directly as the reference implementation.

## 2. Progressive Read Routing Table

| Task Area                                                                                                                                                         | Read File (`workflows/dx-playbook/...`)   |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------- |
| Full workflow directory and capability tags                                                                                                                       | `_index.md`                               |
| `mise.toml` split, `.env` triad, setup bootstrap, Docker 3-stack, Garage S3, local TLS, Drive/S3 corpora, Cargo dev/test speedups                                 | `mise-and-local-dev.md`                   |
| Thin `*-core-ffi` crate, two-tier `SCHEMA_HASH`, `.ffi-receipts` + FD 9 lock, sim-only/fast-LTO shortcuts, offline npm verify, WASM budgets                       | `ffi-codegen-and-builds.md`               |
| Dynamic `cargo metadata` `changes.py`, single `CI / Presubmit` gate, tmpfs + cloned template DBs, custom CI image, `.githooks`, Nix fleet                         | `ci-presubmit-and-testing.md`             |
| Zero-dep `*-checks` crate (static lints + script tests), live contracts, meta-lints, layered `AGENTS.md`, `verify:agent`                                          | `guardrails-and-agentic-dx.md`            |
| App Store Connect (`match`, 4 `.p8` keys, `xcconfig`), Google Play (keystore, 5 `Supply` fixes, 16 KB ELF), 7-file bump, smart mobile Cargo diff, symbols and IAP | `mobile-stores-and-fastlane.md`           |
| `dev -> staging -> prod` rendered-manifests GitOps, 10-stage gate matrix, Kustomize parity, two-stack Terraform, `promote-gate`, watchdog rollback                | `release-pipeline-and-gitops.md`          |
| `secretspec.toml` + `sops://`, 3-way secret ownership, YubiKey break-glass, K8s `secrets-sha256` sync, `SecretProvider` + dev Vault, HKDF/Ed25519 JWT             | `secrets-and-crypto.md`                   |
| Self-hosted Prometheus/Loki/Grafana, credit-aware GCP Budget + BigQuery spend exporter, privacy-scrubbed GlitchTip proxy, autonomous AI triage worker             | `observability-finops-and-diagnostics.md` |
| Day-0 to Post-Launch adoption phases and master catalog of ~50 hard-won traps                                                                                     | `adoption-roadmap-and-gotchas.md`         |
| Copy-ready generalized templates (`mise`, `.githooks`, `Cargo.toml`, `presubmit-gate`, `secretspec`, Fastlane, K8s NetworkPolicy/GitOps, `AGENTS.md`)             | `starter-templates.md`                    |

## 3. High-Leverage Non-Negotiables

1. `mise` `env_file = ".env"` overrides shell exports; keep `API_BASE` and target-selecting vars out of `.env`.
2. Split pure `rlib` core from `staticlib`/`cdylib` `*-core-ffi` crate; clear `LIBRARY_PATH = ""` for Apple links.
3. Pin all GitHub/Gitea Actions to 40-hex SHAs with `# vX.Y.Z` comments; gate PRs through one `CI / Presubmit` job.
4. Escape `://` as `:/$()/` in `Release.xcconfig`; wrap Android `Supply::Options` in `Dir.chdir(android_project_root)`; pass `--input-type dotenv` on `.env*.sops`.
5. Build container images with `provenance: false, sbom: false` plus concrete `linux/amd64` digests for Rosetta 2 k3s compatibility, and scan with Trivy before push.
6. Never ship em dashes, AI attribution trailers, plaintext secrets, or `/Users/<user>/` paths in shared configs or commits.
