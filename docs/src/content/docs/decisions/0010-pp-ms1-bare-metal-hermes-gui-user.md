---
title: "0010: Bare-metal Hermes GUI user and zero-touch boot on pp-ms1"
description: Run Hermes as an isolated Standard macOS GUI user (UID 502) with shared read-only SDKs, isolated gvproxy Colima, FileVault-off locked auto-login, and pperanich-only Apple signing.
---

## Status

Accepted 2026-11-29.

## Context

`pp-ms1` (Mac Studio M5 Max) hosts the Hermes Agent coordinator (`modules/services/hermes-coordinator.nix`) for daily full-stack development across Rust, BoltFFI, Xcode/iOS Simulator/`XCUITest`, Android NDK + HVF Emulator (`Pixel_8_API_35`), and Docker Postgres/Garage (`feed-me`).

Three isolation designs were evaluated:

1. **Tart macOS VM**: Strong kernel isolation, but Apple's `Virtualization.framework` exposes nested virtualization (`isNestedVirtualizationEnabled`) only on `VZGenericPlatformConfiguration` (Linux guests), not `VZMacPlatformConfiguration` (macOS guests), so `tart run --nested` rejects macOS VMs and breaks both the Android HVF Emulator and Docker/Colima inside the guest. While Tart supports read-only VirtioFS host mounts (`--dir=...:ro`) for self-contained directories, Xcode/CoreSimulator runtimes, Homebrew, and `/nix/store` still end up duplicated inside the guest image. On macOS 15+, headless Tart hosts also require an unlocked `login.keychain` to boot VMs, and `--net-softnet` blocks guest-to-host connections (preventing access to host-side services such as `_git-broker` without falling back to default NAT).
2. **Single macOS user (`pperanich`)**: Zero friction, but removes OS-level separation from `~/.ssh`, SOPS keys, personal Keychain, Apple ID/App Store Connect credentials, and per-UID `pf` LAN confinement.
3. **Bare-metal Standard GUI user (`hermes`, UID/GID `502`)**: Native Apple Silicon speed for Xcode, iOS Simulator, Android HVF Emulator, and isolated Colima, while maintaining UID, group, Keychain, and `pf` separation from `pperanich`.

Separately, macOS `CoreSimulatorService` and HVF Android Emulator require an active `gui/<uid>` Aqua session that `launchd` cannot create from a root daemon. With FileVault enabled, every reboot stalls at pre-boot unlock and leaves `gui/502` inactive until a manual Screen Sharing login.

## Decision

- **Bare-metal Standard GUI user (`UID 502`, `GID 502`, `~hermes` `0700`)**: Created via `sysadminctl`, excluded from `staff` and `admin`, and added only to Apple's `_developer` group so `XCUITest`/`lldb` can attach to Simulator processes without admin rights. `ai.hermes.gateway` stays a `LaunchDaemon`; `org.nixos.hermes-rex` and `org.nixos.hermes-colima` run as Aqua `LaunchAgent`s under `~hermes/Library/LaunchAgents/`.
- **Shared read-only SDKs**: `/Applications/Xcode.app`, `/opt/homebrew`, `/nix/store`, and `/Library/Android/sdk` (`0755 pperanich:wheel`) are installed once and shared read-only with `hermes`. Only mutable per-user state (`~/.android/avd`, `~/repos`, `target/`, `DerivedData`, `~/.cargo`) stays inside `~hermes`.
- **Isolated `gvproxy` Colima**: `hermes` runs its own lightweight Colima VM mounting only `~/colima-shared` and `~/repos` with `network.address: false` so container egress originates from UID `502` and stays confined by `pf`.
- **Zero-touch boot on stationary `pp-ms1`**: Disable FileVault on `pp-ms1` (keep FileVault On for portable `pp-ml1`), enable macOS Automatic Login for non-admin `hermes`, and run `macos-lock-screen` (`SACLockScreenImmediate` gated on `/dev/console` UID `== 502`) as a `RunAtLoad` Aqua `LaunchAgent` so the physical display locks immediately while `gui/502` remains live in the background.
- **`pperanich`-only Apple signing**: Zero Apple signing certificates, Apple ID sessions, or App Store Connect `.p8` keys are stored in `hermes`. Hermes builds, simulates, and tests; `pperanich` runs signed TestFlight/release archives on `pp-ms1`.

## Consequences

- `pp-ms1` recovers unattended after reboots and power loss with `ai.hermes.gateway`, `gui/502`, `org.nixos.hermes-rex`, `CoreSimulatorService`, Android HVF Emulator, and `hermes` Colima ready automatically, without leaving an unlocked desktop on the physical console.
- **No hypervisor boundary or clean-slate resets**: UID/group/`pf` isolation assumes no macOS kernel or XPC local privilege escalation escaping UID `502` to `root` (and thus `pperanich`), and the persistent user environment does not reset between runs. Revisit Tart for Hermes only if Apple adds nested virtualization to `VZMacPlatformConfiguration` in a future macOS release; for ephemeral untrusted macOS CI (which needs only Xcode/iOS Simulator, not Docker or Android HVF), disposable Tart VMs (especially with `--stacked` ASIF overlays on macOS 27+) remain a stronger future option for `pp-ms1`'s Gitea runner.
- Disabling FileVault removes the pre-boot decryption gate on `pp-ms1` (accepted for a stationary home-office desktop whose Apple Silicon NAND remains hardware-encrypted and soldered, with Recovery behind Activation Lock and an admin password).
- `nix-darwin` leaves `hermes` out of `users.knownUsers` when `guiUser = true` so `nh darwin switch` never clobbers `sysadminctl`'s OpenDirectory password hash or login keychain; an activation guard verifies UID/GID and non-`staff`/non-`admin` membership on every switch.
