---
title: pp-rpi1
description: Raspberry Pi 3B+ GPIO SWD/JTAG OpenOCD hardware debugger, Wi-Fi SOPS wiring, current offline status, and re-image checklist.
---

`pp-rpi1` is an `aarch64-linux` Raspberry Pi 3B+ configured as a headless **GPIO SWD/JTAG hardware debugger** (`openocd` + `probe-rs-tools`).

## Current Status

- **Powered off pending re-image**: `pp-rpi1` evaluates cleanly in `checks.hosts-eval`, but currently has **no** entry in `modules/flake-parts/deploy.nix`, **no** pinned host key in `lib/ssh-host-keys.nix`, and **no** host SSH age recipient in `sops/.sops.yaml`.
- **Backups**: `machines/pp-rpi1/configuration.nix` imports `modules.nixos.backup`, though neither `borgClient` nor `googleDrive` is configured yet.

## GPIO SWD and JTAG Debugger Services

Configured in `machines/pp-rpi1/configuration.nix`:

- **Packages & groups**: `libraspberrypi`, `gdb`, `lldb`, `openocd`, `probe-rs-tools`, `usbutils`; `pperanich` belongs to `gpio` and `dialout`. Desktop and Bluetooth are disabled.
- **Instanced systemd units**:
  - `openocd-gpio-swd@<target>.service` -> `/etc/openocd/interface/raspberrypi-swd.cfg`
  - `openocd-gpio-jtag@<target>.service` -> `/etc/openocd/interface/raspberrypi-jtag.cfg`

Both run `openocd -f /etc/openocd/interface/... -f <openocd>/share/openocd/scripts/target/%I.cfg` (`1000 kHz`, gated by `ConditionPathExists`, `Restart = "on-failure"`).

| Mode | Interface Config (`bcm2835gpio`)                   | GPIO Pin Mapping                                                                                             |
| ---- | -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| SWD  | `raspberrypi-swd.cfg` (`srst_only srst_push_pull`) | `swclk` = `11`, `swdio` = `25`, `srst` = `18` (`-pull-up`)                                                   |
| JTAG | `raspberrypi-jtag.cfg` (`trst_and_srst separate`)  | `tck` = `11`, `tms` = `25`, `tdi` = `10`, `tdo` = `9`, `trst` = `7` (`-pull-up`), `srst` = `18` (`-pull-up`) |

```bash
# Start SWD debug server for an STM32F4 target on pp-rpi1
sudo systemctl start openocd-gpio-swd@stm32f4x
```

## Wi-Fi and SOPS Wiring

`modules/system/wireless-client.nix` (`modules.nixos.wirelessClient`) joins the network named in `my.wirelessClient.ssid` (`PS-Net`) with the passphrase in the sops key named in `my.wirelessClient.passphraseSecret` (`wifi_passphrase`). It renders `sops.templates."wireless.conf"` (owner and group `wpa_supplicant`, mode `0400`) and restarts `wpa_supplicant.service` when the passphrase changes.

## Re-Image Checklist

1. **Build and flash the SD image** (`NIXOS_SD` ext4 label; Darwin requires a remote `aarch64-linux` builder or `binfmt` Linux host):
   ```bash
   nix build .#nixosConfigurations.pp-rpi1.config.system.build.sdImage
   ```
2. **Pin the host SSH key**: Boot the Pi, read `/etc/ssh/ssh_host_ed25519_key.pub`, add the key to `lib/ssh-host-keys.nix`, and derive its age key with `ssh-to-age`.
3. **Update SOPS recipients**: Add `&pp-rpi1` to `sops/.sops.yaml` (`&hosts` and `machines/pp-rpi1.yaml` rule), verify `passwords/pperanich` and `wifi_passphrase` exist in `sops/machines/pp-rpi1.yaml`, and re-encrypt:
   ```bash
   sops --config sops/.sops.yaml updatekeys sops/machines/pp-rpi1.yaml
   ```
4. **Register deploy & tailnet**: Add `pp-rpi1` (`aarch64-linux`) to `modules/flake-parts/deploy.nix` (`nodes` and `expectedNodes`), deploy, and enroll in Headscale (`tag:iot` or `tag:server`) via `tailscale-headscale-up`.
