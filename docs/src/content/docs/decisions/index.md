---
title: Architecture Decision Records
description: Index of architecture and security decisions recorded for the dotfiles fleet.
---

Architecture Decision Records capture settled trade-offs, security boundaries, and intentional pins across the fleet.

| ID   | Title                                                                                                                      | Status                        | Date       |
| ---- | -------------------------------------------------------------------------------------------------------------------------- | ----------------------------- | ---------- |
| 0001 | [Headscale with Tailscale clients replaces the unified WireGuard mesh](/decisions/0001-headscale-replaces-wireguard-mesh/) | Accepted                      | 2026-11-11 |
| 0002 | [Kanidm on pp-router1 is the identity provider for the homelab](/decisions/0002-kanidm-identity-provider/)                 | Withdrawn                     | 2026-11-14 |
| 0003 | [Git history is not purged](/decisions/0003-git-history-is-not-purged/)                                                    | Accepted                      | 2026-11-14 |
| 0004 | [Google Drive is the only off-site backup tier](/decisions/0004-google-drive-is-the-only-offsite-tier/)                    | Accepted                      | 2026-11-14 |
| 0005 | [Every host follows nixpkgs-unstable](/decisions/0005-nixpkgs-unstable-for-every-host/)                                    | Accepted                      | 2026-11-15 |
| 0006 | [Credentials left unrotated](/decisions/0006-credentials-left-unrotated/)                                                  | Accepted                      | 2026-11-15 |
| 0007 | [Accepted root-equivalent access](/decisions/0007-accepted-root-equivalents/)                                              | Accepted                      | 2026-11-15 |
| 0008 | [Deploys log in as root with the admin key](/decisions/0008-deploys-log-in-as-root/)                                       | Accepted (Amended 2026-11-28) | 2026-11-16 |
| 0009 | [hermes-agent keeps its own nixpkgs](/decisions/0009-hermes-agent-keeps-its-own-nixpkgs/)                                  | Accepted                      | 2026-11-21 |
| 0010 | [Bare-metal Hermes GUI user and zero-touch boot on pp-ms1](/decisions/0010-pp-ms1-bare-metal-hermes-gui-user/)             | Accepted                      | 2026-11-29 |
| 0011 | [Retire git-token-broker in favor of direct Gitea RBAC and egress confinement](/decisions/0011-retire-git-token-broker/)   | Accepted                      | 2026-12-12 |
| 0012 | [Guarded direct-to-main squash auto-merge for app repositories](/decisions/0012-direct-main-automerge-for-app-repos/)      | Accepted                      | 2026-12-12 |
