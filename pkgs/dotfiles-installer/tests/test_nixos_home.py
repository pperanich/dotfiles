"""Tests for NixOS (--prepare-extra-files, switch_nixos) and standalone home-manager."""

from __future__ import annotations

import stat
import tempfile
import unittest
from pathlib import Path

from dotfiles_installer.home import switch_home_manager
from dotfiles_installer.nixos import prepare_nixos_anywhere_extra_files, switch_nixos
from dotfiles_installer.ui import InstallError

from .helpers import make_system, make_ui, write_stub


class NixOSAndHomeTest(unittest.TestCase):
    def test_prepare_extra_files_end_to_end_and_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            extra_dir = tmp / "extra-files"
            sys_obj = make_system(tmp, os_name="linux", arch="x86_64")

            # Dry run creates nothing.
            ui_dry, out_dry, err_dry, _ = make_ui()
            self.assertIsNone(
                prepare_nixos_anywhere_extra_files(
                    sys_obj, ui_dry, str(extra_dir), host="pp-rpi1", dry_run=True
                )
            )
            self.assertFalse(extra_dir.exists())
            self.assertEqual(out_dry.getvalue(), "")
            self.assertIn("dry run", err_dry.getvalue())

            # Real run generates key (0600/0644) and prints bare age1... on stdout.
            ui1, out1, err1, _ = make_ui()
            recip1 = prepare_nixos_anywhere_extra_files(
                sys_obj, ui1, str(extra_dir), host="pp-rpi1", dry_run=False
            )
            assert recip1 is not None
            self.assertTrue(recip1.startswith("age1"))
            self.assertEqual(out1.getvalue().strip(), recip1)
            self.assertIn("&pp-rpi1", err1.getvalue())

            key = extra_dir / "etc" / "ssh" / "ssh_host_ed25519_key"
            pub = extra_dir / "etc" / "ssh" / "ssh_host_ed25519_key.pub"
            self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(pub.stat().st_mode), 0o644)

            # Second run reuses the exact same key and prints the same recipient.
            ui2, out2, err2, _ = make_ui()
            recip2 = prepare_nixos_anywhere_extra_files(
                sys_obj, ui2, str(extra_dir), host="pp-rpi1", dry_run=False
            )
            self.assertEqual(recip1, recip2)
            self.assertEqual(out2.getvalue().strip(), recip1)
            self.assertIn("reusing existing host key", err2.getvalue())

    def test_switch_nixos_installed_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            write_stub(stub_bin, "sudo", f'echo "sudo $*" >> "{log_file}"\nexec "$@"')
            write_stub(stub_bin, "nixos-rebuild", f'echo "nixos-rebuild $*" >> "{log_file}"')

            sys_obj = make_system(tmp, os_name="linux", arch="x86_64", bin_dir=stub_bin)
            ui, _, _, _ = make_ui(assume_yes=True)
            switch_nixos(sys_obj, ui, tmp, "pp-nas1")
            self.assertIn(
                f"nixos-rebuild switch --flake {tmp}#pp-nas1",
                log_file.read_text(encoding="utf-8"),
            )

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Isolated PATH without nixos-rebuild
            sys_obj = make_system(tmp, os_name="linux", arch="x86_64", extra_env={"PATH": "/nonexistent"})
            ui, _, _, _ = make_ui(assume_yes=True)
            with self.assertRaisesRegex(InstallError, "nixos-rebuild not found"):
                switch_nixos(sys_obj, ui, tmp, "pp-nas1")

    def test_switch_home_manager_arch_mismatch_installed_and_bootstrap(self) -> None:
        # Architecture mismatch guard
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            write_stub(
                stub_bin,
                "nix",
                """case "$*" in
  *"builtins.currentSystem"*) echo "aarch64-linux" ;;
  *"hostPlatform.system"*) echo "x86_64-linux" ;;
esac""",
            )
            sys_obj = make_system(tmp, os_name="linux", arch="aarch64", bin_dir=stub_bin)
            ui, _, _, _ = make_ui(assume_yes=True)
            with self.assertRaisesRegex(InstallError, "built for x86_64-linux, this machine is aarch64-linux"):
                switch_home_manager(sys_obj, ui, tmp, "alice")

        # Installed home-manager path
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            write_stub(stub_bin, "nix", 'echo "x86_64-linux"')
            write_stub(stub_bin, "home-manager", f'echo "home-manager $*" >> "{log_file}"')
            sys_obj = make_system(tmp, os_name="linux", arch="x86_64", bin_dir=stub_bin)
            ui, _, _, _ = make_ui(assume_yes=True)
            switch_home_manager(sys_obj, ui, tmp, "alice")
            self.assertFalse(sys_obj.bootstrapped)
            self.assertIn(f"home-manager switch --flake {tmp}#alice", log_file.read_text(encoding="utf-8"))

        # Bootstrap activationPackage path when home-manager is absent
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            write_stub(
                stub_bin,
                "nix",
                f"""if [ "${{1:-}}" = "build" ]; then
  echo "nix $*" >> "{log_file}"
  out=""
  prev=""
  for arg in "$@"; do
    if [ "$prev" = "--out-link" ]; then out="$arg"; break; fi
    prev="$arg"
  done
  mkdir -p "$out"
  cat > "$out/activate" <<'ACT'
#!/usr/bin/env bash
echo "hm-activate-ran" >> "{log_file}"
ACT
  chmod +x "$out/activate"
else
  echo "x86_64-linux"
fi""",
            )
            sys_obj = make_system(
                tmp,
                os_name="linux",
                arch="x86_64",
                extra_env={"PATH": f"{stub_bin}:/usr/bin:/bin"},
            )
            ui, _, _, _ = make_ui(assume_yes=True)
            switch_home_manager(sys_obj, ui, tmp, "alice")
            self.assertTrue(sys_obj.bootstrapped)
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn("activationPackage", calls)
            self.assertIn("hm-activate-ran", calls)


if __name__ == "__main__":
    unittest.main()
