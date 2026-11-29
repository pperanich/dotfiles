"""CLI routing, external-user menu defaults, --dry-run, and error handling tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from dotfiles_installer.cli import choose_main_action, resolve_flake_target, run_cli
from dotfiles_installer.ui import InstallError, UserAbort

from .helpers import make_system, make_ui, write_stub


class CLIRoutingTest(unittest.TestCase):
    def test_external_user_menu_defaults_to_dendritic_and_quit_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            flake_dir = tmp / "dotfiles"
            flake_dir.mkdir(parents=True)
            (flake_dir / "flake.nix").write_text("{}\n", encoding="utf-8")
            (flake_dir / "machines" / "pp-ml1").mkdir(parents=True)

            # Unmatched hostname defaults to dendritic on empty Enter
            ui, _, _, _ = make_ui(inputs="\n")
            action = choose_main_action(
                ui, flake_dir=flake_dir, mode="darwin", host="stranger-mac", user="bob"
            )
            self.assertEqual(action, "dendritic")

            # Matching hostname defaults to switch on empty Enter
            ui2, _, _, _ = make_ui(inputs="\n")
            action2 = choose_main_action(
                ui2, flake_dir=flake_dir, mode="darwin", host="pp-ml1", user="pperanich"
            )
            self.assertEqual(action2, "switch")

            # Choosing quit (option 4) in full CLI exits cleanly with 0
            stub_bin = tmp / "bin"
            write_stub(stub_bin, "nix", 'echo "nix 2.28"')
            write_stub(stub_bin, "scutil", 'echo "stranger-mac"')
            write_stub(stub_bin, "xcode-select", 'echo "/Library/Developer/CommandLineTools"')
            sys_obj = make_system(tmp, os_name="darwin", user="bob", bin_dir=stub_bin)
            ui_quit, _, err_quit, _ = make_ui(inputs="4\n")
            rc = run_cli(["--flake-dir", str(flake_dir)], sys=sys_obj, ui=ui_quit)
            self.assertEqual(rc, 0)
            self.assertIn("aborted", err_quit.getvalue())

    def test_unmatched_host_direct_picker_on_darwin_and_linux(self) -> None:
        # Fresh Mac (e.g. Prestons-Mac-Studio, no --host) picks pp-ms1 in one menu step
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            flake_dir = tmp / "dotfiles"
            flake_dir.mkdir(parents=True)
            (flake_dir / "flake.nix").write_text("{}\n", encoding="utf-8")
            (flake_dir / "machines" / "pp-ms1").mkdir(parents=True)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            write_stub(stub_bin, "sudo", f'if [ "${{1:-}}" = "-n" ] || [ "${{1:-}}" = "-v" ]; then exit 0; fi\nexec "$@"')
            write_stub(stub_bin, "scutil", f'if [ "${{1:-}}" = "--get" ]; then echo "Prestons-Mac-Studio"; else echo "scutil $*" >> "{log_file}"; fi')
            write_stub(stub_bin, "xcode-select", 'echo "/Library/Developer/CommandLineTools"')
            write_stub(stub_bin, "brew", "exit 0")
            write_stub(stub_bin, "darwin-rebuild", f'echo "darwin-rebuild $*" >> "{log_file}"')
            write_stub(
                stub_bin,
                "nix",
                """case "$*" in
  *"--version"*) echo "nix 2.28" ;;
  *"--expr 1"*) echo "1" ;;
  *"homebrew.enable"*) echo "true" ;;
  *"config.sops.secrets"*) echo "0" ;;
  *"sops.age.keyFile"*) echo "" ;;
  *"#darwinConfigurations"*) echo '["pp-ml1","pp-ms1"]' ;;
esac""",
            )
            sys_obj = make_system(tmp, os_name="darwin", bin_dir=stub_bin)
            sys_obj.rosetta_path.write_text("ok", encoding="utf-8")
            # Menu 1: "3" (pick existing host) -> Host picker: "2" (pp-ms1)
            ui, _, err, _ = make_ui(inputs="3\n2\n")
            rc = run_cli(["--flake-dir", str(flake_dir)], sys=sys_obj, ui=ui)
            self.assertEqual(rc, 0, msg=err.getvalue())
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn("scutil --set HostName pp-ms1", calls)
            self.assertIn(f"darwin-rebuild switch --flake {flake_dir}#pp-ms1", calls)

        # Unmatched NixOS host picks pp-nas1 directly
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            flake_dir = tmp / "dotfiles"
            flake_dir.mkdir(parents=True)
            (flake_dir / "flake.nix").write_text("{}\n", encoding="utf-8")
            (flake_dir / "machines" / "pp-nas1").mkdir(parents=True)
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            write_stub(stub_bin, "sudo", f'if [ "${{1:-}}" = "-n" ] || [ "${{1:-}}" = "-v" ]; then exit 0; fi\nexec "$@"')
            write_stub(stub_bin, "hostname", 'echo "nixos"')
            write_stub(stub_bin, "nixos-rebuild", f'echo "nixos-rebuild $*" >> "{log_file}"')
            write_stub(
                stub_bin,
                "nix",
                """case "$*" in
  *"--version"*) echo "nix 2.28" ;;
  *"--expr 1"*) echo "1" ;;
  *"#nixosConfigurations"*) echo '["pp-nas1","pp-router1"]' ;;
esac""",
            )
            sys_obj = make_system(tmp, os_name="linux", arch="x86_64", bin_dir=stub_bin)
            (sys_obj.etc_dir / "NIXOS").write_text("", encoding="utf-8")
            # Menu 1: "3" (pick existing host) -> Host picker: "1" (pp-nas1)
            ui, _, err, _ = make_ui(inputs="3\n1\n")
            rc = run_cli(["--flake-dir", str(flake_dir)], sys=sys_obj, ui=ui)
            self.assertEqual(rc, 0, msg=err.getvalue())
            self.assertIn(f"nixos-rebuild switch --flake {flake_dir}#pp-nas1", log_file.read_text(encoding="utf-8"))

        # Non-NixOS Linux user whose profile is unmatched picks existing home-manager profile
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            flake_dir = tmp / "dotfiles"
            flake_dir.mkdir(parents=True)
            (flake_dir / "flake.nix").write_text("{}\n", encoding="utf-8")
            stub_bin = tmp / "bin"
            log_file = tmp / "calls.log"
            write_stub(stub_bin, "home-manager", f'echo "home-manager $*" >> "{log_file}"')
            write_stub(
                stub_bin,
                "nix",
                """case "$*" in
  *"--version"*) echo "nix 2.28" ;;
  *"--expr 1"*) echo "1" ;;
  *"builtins.currentSystem"*) echo "x86_64-linux" ;;
  *"hostPlatform.system"*) echo "x86_64-linux" ;;
  *"#homeConfigurations"*) echo '["pperanich"]' ;;
esac""",
            )
            sys_obj = make_system(tmp, os_name="linux", arch="x86_64", user="alice", bin_dir=stub_bin)
            # Menu 1: "3" (pick existing profile) -> Picker: "1" (pperanich)
            ui, _, err, _ = make_ui(inputs="3\n1\n")
            rc = run_cli(["--flake-dir", str(flake_dir)], sys=sys_obj, ui=ui)
            self.assertEqual(rc, 0, msg=err.getvalue())
            self.assertIn(f"home-manager switch --flake {flake_dir}#pperanich", log_file.read_text(encoding="utf-8"))

    def test_resolve_flake_target_unmatched_offers_alternatives(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            write_stub(stub_bin, "nix", 'echo \'["pp-ml1","pp-ms1"]\'')
            sys_obj = make_system(tmp, os_name="darwin", bin_dir=stub_bin)

            # --yes fails fast when unmatched
            ui_yes, _, _, _ = make_ui(assume_yes=True)
            with self.assertRaisesRegex(InstallError, "nothing here matches this machine"):
                resolve_flake_target(sys_obj, ui_yes, tmp, "darwin", "stranger-mac")

            # Picking "pick" (option 3) then option 2 selects pp-ms1
            ui_pick, _, _, _ = make_ui(inputs="3\n2\n")
            action, picked = resolve_flake_target(sys_obj, ui_pick, tmp, "darwin", "stranger-mac")
            self.assertEqual((action, picked), ("switch", "pp-ms1"))

            # Picking "quit" (option 4) raises UserAbort
            ui_quit, _, _, _ = make_ui(inputs="4\n")
            with self.assertRaises(UserAbort):
                resolve_flake_target(sys_obj, ui_quit, tmp, "darwin", "stranger-mac")

    def test_dry_run_modes_and_local_dir_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            flake_dir = tmp / "dotfiles"
            flake_dir.mkdir(parents=True)
            (flake_dir / "flake.nix").write_text("{}\n", encoding="utf-8")
            stub_bin = tmp / "bin"
            write_stub(stub_bin, "nix", 'echo "nix 2.28"')
            write_stub(stub_bin, "xcode-select", "exit 2")
            write_stub(stub_bin, "scutil", 'echo "pp-ms1"')

            # Darwin --dry-run warns about --dir when local, shows Darwin prereqs, exits 0
            sys_darwin = make_system(tmp, os_name="darwin", bin_dir=stub_bin)
            ui, out, err, _ = make_ui(has_tty=False)
            rc = run_cli(
                [
                    "--flake-dir",
                    str(flake_dir),
                    "--source-mode",
                    "local",
                    "--dir",
                    str(tmp / "other"),
                    "--dry-run",
                ],
                sys=sys_darwin,
                ui=ui,
            )
            self.assertEqual(rc, 0)
            self.assertIn("--dir is ignored", err.getvalue())
            self.assertIn("CLT: missing", out.getvalue())
            self.assertIn("dry run, nothing to do", err.getvalue())

            # Non-NixOS Linux falls back to standalone home-manager (matched profile)
            (flake_dir / "home-profiles" / "alice").mkdir(parents=True)
            sys_linux = make_system(tmp, os_name="linux", arch="x86_64", user="alice", bin_dir=stub_bin)
            ui_l, out_l, err_l, _ = make_ui(has_tty=False)
            rc_l = run_cli(["--flake-dir", str(flake_dir), "--dry-run"], sys=sys_linux, ui=ui_l)
            self.assertEqual(rc_l, 0)
            self.assertIn("falling back to standalone home-manager", err_l.getvalue())
            self.assertIn("home-manager switch", out_l.getvalue())

            # NixOS detected when etc/NIXOS exists (matched host)
            (flake_dir / "machines" / "pp-nas1").mkdir(parents=True)
            (sys_linux.etc_dir / "NIXOS").write_text("", encoding="utf-8")
            ui_n, out_n, _, _ = make_ui(has_tty=False)
            rc_n = run_cli(
                ["--flake-dir", str(flake_dir), "--host", "pp-nas1", "--dry-run"],
                sys=sys_linux,
                ui=ui_n,
            )
            self.assertEqual(rc_n, 0)
            self.assertIn("nixos-rebuild switch", out_n.getvalue())

            # Unmatched host on dry-run clearly states it will prompt
            ui_u, out_u, _, _ = make_ui(has_tty=False)
            rc_u = run_cli(
                ["--flake-dir", str(flake_dir), "--host", "unmatched-box", "--dry-run"],
                sys=sys_linux,
                ui=ui_u,
            )
            self.assertEqual(rc_u, 0)
            self.assertIn("not in this flake", out_u.getvalue())
            self.assertIn("prompt (scaffold template or pick an existing host)", out_u.getvalue())

    def test_disabled_flakes_and_missing_tty_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            flake_dir = tmp / "dotfiles"
            flake_dir.mkdir(parents=True)
            (flake_dir / "flake.nix").write_text("{}\n", encoding="utf-8")
            stub_bin = tmp / "bin"
            write_stub(
                stub_bin,
                "nix",
                """if [ "${1:-}" = "eval" ]; then exit 1; fi
echo "nix 2.28" """,
            )
            sys_obj = make_system(tmp, os_name="linux", arch="x86_64", bin_dir=stub_bin)
            ui, _, err, _ = make_ui(has_tty=False)
            rc = run_cli(["--flake-dir", str(flake_dir), "--home-only"], sys=sys_obj, ui=ui)
            self.assertEqual(rc, 1)
            self.assertIn("nix-command and flakes look disabled", err.getvalue())


if __name__ == "__main__":
    unittest.main()
