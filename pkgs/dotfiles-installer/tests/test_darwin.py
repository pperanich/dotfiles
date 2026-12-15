"""End-to-end tests for macOS (--prepare-darwin, YubiKey Path 1, no-YubiKey Path 2, re-run Path 3)."""

from __future__ import annotations

import stat
import tempfile
import unittest
from pathlib import Path

from dotfiles_installer.cli import run_cli
from dotfiles_installer.darwin import ensure_darwin_prereqs, prepare_darwin, switch_darwin
from dotfiles_installer.ui import InstallError

from .helpers import REPO_ROOT, copy_writable_file, make_system, make_ui, write_stub


def _stage_personal_flake(flake_dir: Path, host: str = "pp-md1") -> None:
    """Copy real sops/ and fleet files into a temporary flake directory for safe mutation testing."""
    flake_dir.mkdir(parents=True, exist_ok=True)
    (flake_dir / "flake.nix").write_text("{ outputs = _: {}; }\n", encoding="utf-8")
    (flake_dir / "machines" / host).mkdir(parents=True)
    (flake_dir / "machines" / host / "configuration.nix").write_text("{}\n", encoding="utf-8")
    copy_writable_file(
        REPO_ROOT / "machines" / "pp-router1" / "configuration.nix",
        flake_dir / "machines" / "pp-router1" / "configuration.nix",
    )
    sops_yaml = copy_writable_file(REPO_ROOT / "sops" / ".sops.yaml", flake_dir / "sops" / ".sops.yaml")
    if f"machines/{host}" not in sops_yaml.read_text(encoding="utf-8"):
        sops_yaml.write_text(
            sops_yaml.read_text(encoding="utf-8").replace(
                "machines/pp-rpi1\\.yaml$",
                f"machines/{host}\\.yaml$",
            ),
            encoding="utf-8",
        )
    copy_writable_file(
        REPO_ROOT / "sops" / "machines" / "pp-ms1.yaml",
        flake_dir / "sops" / "machines" / f"{host}.yaml",
    )
    copy_writable_file(
        REPO_ROOT / "sops" / "users" / "pperanich-desktop.yaml",
        flake_dir / "sops" / "users" / "pperanich-desktop.yaml",
    )
    copy_writable_file(REPO_ROOT / "lib" / "ssh-host-keys.nix", flake_dir / "lib" / "ssh-host-keys.nix")
    copy_writable_file(REPO_ROOT / "lib" / "default.nix", flake_dir / "lib" / "default.nix")
    copy_writable_file(
        REPO_ROOT / "home-profiles" / "pperanich" / "rex-hosts.lua",
        flake_dir / "home-profiles" / "pperanich" / "rex-hosts.lua",
    )


def _install_common_darwin_stubs(
    stub_bin: Path,
    log_file: Path,
    *,
    has_clt: bool = True,
    has_brew: bool = True,
    yubikey_identity: str = "",
    has_darwin_rebuild: bool = False,
    hm_key_path: Path | None = None,
    sys_secret_count: int = 1,
    sshd_enabled: bool = True,
) -> None:
    write_stub(
        stub_bin,
        "sudo",
        f"""echo "sudo $*" >> "{log_file}"
if [ "${{1:-}}" = "-n" ] || [ "${{1:-}}" = "-v" ]; then
  exit 0
fi
if [ "${{1:-}}" = "-H" ]; then
  shift
fi
exec "$@" """,
    )
    write_stub(
        stub_bin,
        "xcode-select",
        "echo /Library/Developer/CommandLineTools" if has_clt else "exit 2",
    )
    if has_brew:
        write_stub(stub_bin, "brew", "exit 0")
    write_stub(
        stub_bin,
        "scutil",
        f"""if [ "${{1:-}}" = "--get" ]; then
  echo "Mac-Studio"
  exit 0
fi
echo "scutil $*" >> "{log_file}" """,
    )
    write_stub(
        stub_bin,
        "networksetup",
        """cat <<'EOF'
(1) Ethernet
(Hardware Port: Ethernet, Device: en0)
EOF""",
    )
    write_stub(
        stub_bin,
        "ifconfig",
        """cat <<'EOF'
en0: flags=8863<UP> mtu 1500
	ether 12:34:56:78:9a:bc
EOF""",
    )
    if yubikey_identity:
        write_stub(
            stub_bin,
            "age-plugin-yubikey",
            f"""echo "# Serial: 12345678"
echo "{yubikey_identity}" """,
        )
    else:
        write_stub(stub_bin, "age-plugin-yubikey", "exit 0")

    write_stub(
        stub_bin,
        "sops",
        f"""echo "sops SOPS_AGE_KEY_FILE=${{SOPS_AGE_KEY_FILE:-}} $*" >> "{log_file}" """,
    )

    if has_darwin_rebuild:
        write_stub(
            stub_bin,
            "darwin-rebuild",
            f"""echo "darwin-rebuild $*" >> "{log_file}" """,
        )

    hm_key_str = str(hm_key_path) if hm_key_path else ""
    sshd_json = "true" if sshd_enabled else "false"
    write_stub(
        stub_bin,
        "nix",
        f"""case "${{1:-}}" in
  --version)
    echo "nix (Determinate Nix) 2.28.0"
    ;;
  eval)
    args="$*"
    case "$args" in
      *"builtins.currentSystem"*) echo "aarch64-darwin" ;;
      *"--expr 1"*) echo "1" ;;
      *"#darwinConfigurations "*) echo '["pp-ml1","pp-ms1","pp-md1"]' ;;
      *"#darwinConfigurations"*)
        case "$args" in
          *"homebrew.enable"*) echo "true" ;;
          *"services.openssh.enable"*) echo "{sshd_json}" ;;
          *"config.sops.secrets"*) echo "{sys_secret_count}" ;;
          *"sops.age.keyFile"*) echo "{hm_key_str}" ;;
          *"extra-substituters"*) echo "https://cache.numtide.com" ;;
          *"extra-trusted-public-keys"*) echo "niks3.numtide.com-1:testkey" ;;
          *) echo '["pp-ml1","pp-ms1","pp-md1"]' ;;
        esac
        ;;
      *) echo "1" ;;
    esac
    ;;
  build)
    echo "nix $*" >> "{log_file}"
    out=""
    prev=""
    for arg in "$@"; do
      if [ "$prev" = "--out-link" ]; then
        out="$arg"
        break
      fi
      prev="$arg"
    done
    real_out="${{out}}.store"
    mkdir -p "$real_out/sw/bin" "$real_out/etc/nix"
    touch "$real_out/etc/nix/nix.custom.conf"
    cat > "$real_out/sw/bin/darwin-rebuild" <<'DR'
#!/usr/bin/env bash
echo "bootstrapped-darwin-rebuild $*" >> "{log_file}"
DR
    chmod +x "$real_out/sw/bin/darwin-rebuild"
    ln -s "$real_out" "$out"
    ;;
  *)
    echo "nix $*" >> "{log_file}"
    ;;
esac""",
    )


class DarwinInstallTest(unittest.TestCase):
    def test_prepare_darwin_dry_run_makes_no_changes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            _install_common_darwin_stubs(stub_bin, log_file)
            sys_obj = make_system(tmp, bin_dir=stub_bin)
            ui, out, err, _ = make_ui()

            res = prepare_darwin(sys_obj, ui, "pp-ms1", dry_run=True)
            self.assertIsNone(res)
            self.assertIn("pp-ms1", out.getvalue())
            self.assertIn("dry run", err.getvalue())
            self.assertFalse((sys_obj.etc_dir / "ssh" / "ssh_host_ed25519_key").exists())
            self.assertFalse((sys_obj.home / ".ssh" / "id_ed25519").exists())
            self.assertFalse((sys_obj.home / ".config" / "sops" / "age" / "keys.txt").exists())
            self.assertFalse(log_file.exists())

    def test_prepare_darwin_creates_keys_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            _install_common_darwin_stubs(stub_bin, log_file)
            sys_obj = make_system(tmp, bin_dir=stub_bin)
            ui1, out1, _, _ = make_ui()

            keys1 = prepare_darwin(sys_obj, ui1, "pp-ms1", dry_run=False)
            assert keys1 is not None
            self.assertTrue(keys1.host_ssh_pub.startswith("ssh-ed25519 "))
            self.assertTrue(keys1.host_age.startswith("age1"))
            self.assertTrue(keys1.user_ssh_pub.startswith("ssh-ed25519 "))
            self.assertTrue(keys1.user_age.startswith("age1"))
            self.assertEqual(keys1.eth_mac, "12:34:56:78:9a:bc")
            self.assertIn("1. Host SSH pubkey:", out1.getvalue())
            self.assertIn("5. Ethernet MAC:", out1.getvalue())

            # Check private key permissions
            self.assertEqual(
                stat.S_IMODE((sys_obj.home / ".ssh" / "id_ed25519").stat().st_mode), 0o600
            )
            self.assertEqual(
                stat.S_IMODE((sys_obj.home / ".config" / "sops" / "age" / "keys.txt").stat().st_mode),
                0o600,
            )

            # Second run reuses exact same keys.
            ui2, _, err2, _ = make_ui()
            keys2 = prepare_darwin(sys_obj, ui2, "pp-ms1", dry_run=False)
            self.assertEqual(keys1, keys2)
            self.assertIn("reusing existing SSH host key", err2.getvalue())
            self.assertIn("reusing existing user SSH key", err2.getvalue())
            self.assertIn("reusing existing user age key", err2.getvalue())

    def test_path1_personal_mac_with_yubikey_self_enrolls_and_switches(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            flake_dir = tmp / "dotfiles"
            _stage_personal_flake(flake_dir)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            hm_key = tmp / "home" / ".config" / "sops" / "age" / "keys.txt"
            _install_common_darwin_stubs(
                stub_bin,
                log_file,
                yubikey_identity="AGE-PLUGIN-YUBIKEY-1TESTIDENTITY",
                hm_key_path=hm_key,
            )
            sys_obj = make_system(tmp, bin_dir=stub_bin)
            sys_obj.rosetta_path.write_text("ok", encoding="utf-8")

            # Seed .envrc + direnv stub + HTTPS git origin to verify post-switch automation & hints.
            (flake_dir / ".envrc").write_text("use flake\n", encoding="utf-8")
            write_stub(stub_bin, "direnv", f'echo "direnv $*" >> "{log_file}"')
            write_stub(
                stub_bin,
                "git",
                'echo "https://github.com/pperanich/dotfiles.git"',
            )

            # Seed two /etc files: one managed by built_system (nix/nix.custom.conf) and one not (zshrc).
            (sys_obj.etc_dir / "nix").mkdir(parents=True)
            (sys_obj.etc_dir / "nix" / "nix.custom.conf").write_text("det\n", encoding="utf-8")
            (sys_obj.etc_dir / "zshrc").write_text("stock\n", encoding="utf-8")

            # Interactive answers:
            #   1. main menu -> "1" (switch)
            #   2. backup YubiKey -> "n"
            #   3. lib/default.nix sshKeys -> "y"
            #   4. lib/default.nix deploySshKeys -> "y"
            #   5. pp-router1 DHCP reservation -> "y"
            #   6. home-profiles/pperanich/rex-hosts.lua -> "y"
            #   7. /etc backup confirm -> "y"
            ui, out, err, _ = make_ui(inputs="1\nn\ny\ny\ny\ny\ny\n")

            rc = run_cli(
                ["--flake-dir", str(flake_dir), "--host", "pp-md1"],
                sys=sys_obj,
                ui=ui,
            )
            self.assertEqual(rc, 0, msg=f"stderr:\n{err.getvalue()}")

            # YubiKey identity file persisted with 0600
            yk_file = sys_obj.home / ".config" / "sops" / "age" / "yubikey-identity.txt"
            self.assertTrue(yk_file.is_file())
            self.assertEqual(stat.S_IMODE(yk_file.stat().st_mode), 0o600)
            self.assertIn("AGE-PLUGIN-YUBIKEY-1TESTIDENTITY", yk_file.read_text(encoding="utf-8"))

            # sops/.sops.yaml updated with both anchors
            sops_text = (flake_dir / "sops" / ".sops.yaml").read_text(encoding="utf-8")
            self.assertIn("&pp-md1-ssh age1", sops_text)
            self.assertIn("&pp-md1-user age1", sops_text)

            # sops updatekeys invoked with SOPS_AGE_KEY_FILE=yubikey-identity.txt for both files
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn(
                f"sops SOPS_AGE_KEY_FILE={yk_file} --config sops/.sops.yaml updatekeys -y sops/machines/pp-md1.yaml",
                calls,
            )
            self.assertIn(
                f"sops SOPS_AGE_KEY_FILE={yk_file} --config sops/.sops.yaml updatekeys -y sops/users/pperanich-desktop.yaml",
                calls,
            )

            # Fleet files updated
            self.assertIn('pp-md1 = "ssh-ed25519 ', (flake_dir / "lib" / "ssh-host-keys.nix").read_text(encoding="utf-8"))
            self.assertIn("pp-md1 = ppmd1Key;", (flake_dir / "lib" / "default.nix").read_text(encoding="utf-8"))
            self.assertIn("ppmd1Key", (flake_dir / "lib" / "default.nix").read_text(encoding="utf-8").split("deploySshKeys = [", 1)[1].split("];", 1)[0])
            self.assertIn('hostname = "pp-md1";', (flake_dir / "machines" / "pp-router1" / "configuration.nix").read_text(encoding="utf-8"))
            self.assertIn('label = "pp-md1"', (flake_dir / "home-profiles" / "pperanich" / "rex-hosts.lua").read_text(encoding="utf-8"))

            # Substituter flags and sudo -H passed to root nix build
            self.assertIn("sudo -H ", calls)
            self.assertIn("--option extra-substituters https://cache.numtide.com", calls)
            self.assertIn("--option extra-trusted-public-keys niks3.numtide.com-1:testkey", calls)

            # Only the file present in $out/etc was moved aside
            self.assertFalse((sys_obj.etc_dir / "nix" / "nix.custom.conf").exists())
            self.assertTrue((sys_obj.etc_dir / "nix" / "nix.custom.conf.before-nix-darwin").exists())
            self.assertTrue((sys_obj.etc_dir / "zshrc").exists())

            # Bootstrapped darwin-rebuild switch + direnv allow + SSH remote hint shown
            self.assertIn(f"bootstrapped-darwin-rebuild switch --flake {flake_dir}#pp-md1", calls)
            self.assertIn(f"direnv allow {flake_dir}", calls)
            self.assertIn("Post-switch follow-up:", out.getvalue())
            self.assertIn("remote set-url origin git@github.com:pperanich/dotfiles.git", out.getvalue())

    def test_path2_personal_mac_without_yubikey_prints_facts_and_stops_before_build(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            flake_dir = tmp / "dotfiles"
            _stage_personal_flake(flake_dir)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            _install_common_darwin_stubs(stub_bin, log_file, yubikey_identity="")
            sys_obj = make_system(tmp, bin_dir=stub_bin)
            sys_obj.rosetta_path.write_text("ok", encoding="utf-8")

            ui, out, err, _ = make_ui(assume_yes=True)
            rc = run_cli(
                ["--flake-dir", str(flake_dir), "--host", "pp-md1", "--yes"],
                sys=sys_obj,
                ui=ui,
            )
            self.assertEqual(rc, 1)
            self.assertIn("1. Host SSH pubkey:", out.getvalue())
            self.assertIn("4. User age recip:", out.getvalue())
            self.assertIn("plug in an admin YubiKey", err.getvalue())
            calls = log_file.read_text(encoding="utf-8") if log_file.exists() else ""
            self.assertNotIn("nix build", calls)
            self.assertNotIn("darwin-rebuild", calls)

    def test_path3_existing_enrolled_mac_switches_directly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            flake_dir = tmp / "dotfiles"
            flake_dir.mkdir(parents=True)
            (flake_dir / "flake.nix").write_text("{}\n", encoding="utf-8")
            (flake_dir / "machines" / "pp-ml1").mkdir(parents=True)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            hm_key = tmp / "home" / ".config" / "sops" / "age" / "keys.txt"
            _install_common_darwin_stubs(
                stub_bin,
                log_file,
                has_darwin_rebuild=True,
                hm_key_path=hm_key,
                sys_secret_count=0,
            )
            sys_obj = make_system(tmp, bin_dir=stub_bin)
            sys_obj.rosetta_path.write_text("ok", encoding="utf-8")
            hm_key.parent.mkdir(parents=True, exist_ok=True)
            hm_key.write_text("AGE-SECRET-KEY-1TEST\n", encoding="utf-8")

            ui, _, err, _ = make_ui(assume_yes=True)
            rc = run_cli(
                ["--flake-dir", str(flake_dir), "--host", "pp-ml1", "--yes"],
                sys=sys_obj,
                ui=ui,
            )
            self.assertEqual(rc, 0, msg=err.getvalue())
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn(f"darwin-rebuild switch --flake {flake_dir}#pp-ml1", calls)
            self.assertNotIn("nix build", calls)

    def test_fail_fast_guards_for_clt_and_missing_sops_keys(self) -> None:
        # Missing CLT fails fast
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            _install_common_darwin_stubs(stub_bin, log_file, has_clt=False)
            sys_obj = make_system(tmp, bin_dir=stub_bin)
            ui, _, _, _ = make_ui(assume_yes=True)
            with self.assertRaisesRegex(InstallError, "Xcode Command Line Tools"):
                ensure_darwin_prereqs(sys_obj, ui, tmp, "pp-ms1")

        # Missing system SSH host key when sys_secret_count > 0 fails fast on non-personal flake
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            _install_common_darwin_stubs(stub_bin, log_file, sys_secret_count=2)
            sys_obj = make_system(tmp, bin_dir=stub_bin)
            sys_obj.rosetta_path.write_text("ok", encoding="utf-8")
            ui, _, _, _ = make_ui(assume_yes=True)
            with self.assertRaisesRegex(InstallError, "missing SSH host key"):
                ensure_darwin_prereqs(sys_obj, ui, tmp, "other-host")

        # Missing HM sops age key fails fast on non-personal flake
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            missing_hm = tmp / "home" / ".config" / "sops" / "age" / "keys.txt"
            _install_common_darwin_stubs(
                stub_bin, log_file, sys_secret_count=0, hm_key_path=missing_hm
            )
            sys_obj = make_system(tmp, bin_dir=stub_bin)
            sys_obj.rosetta_path.write_text("ok", encoding="utf-8")
            ui, _, _, _ = make_ui(assume_yes=True)
            with self.assertRaisesRegex(InstallError, "missing home-manager sops age key"):
                ensure_darwin_prereqs(sys_obj, ui, tmp, "other-host")

    def test_switch_darwin_direct_when_installed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            _install_common_darwin_stubs(stub_bin, log_file, has_darwin_rebuild=True)
            sys_obj = make_system(tmp, bin_dir=stub_bin)
            ui, _, _, _ = make_ui(assume_yes=True)
            switch_darwin(sys_obj, ui, tmp, "pp-ml1")
            self.assertIn("darwin-rebuild switch", log_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
