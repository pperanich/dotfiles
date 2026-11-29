"""Unit tests for core helpers, System probes, and UI fallbacks."""

from __future__ import annotations

import os
import pty
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dotfiles_installer.system import expand_tilde, require_valid_names, valid_name
from dotfiles_installer.ui import UI, InstallError, UserAbort

from .helpers import make_system, make_ui, write_stub


class HelpersTest(unittest.TestCase):
    def test_valid_name(self) -> None:
        for good in ("alice", "pp-ms1", "my_host.1", "a"):
            self.assertTrue(valid_name(good), good)
        for bad in ("", ".", "..", "a/b", "has space", "foo$bar", "host;rm"):
            self.assertFalse(valid_name(bad), bad)

    def test_require_valid_names_raises(self) -> None:
        require_valid_names("alice", "pp-ms1")
        with self.assertRaises(InstallError):
            require_valid_names("alice", "../evil")

    def test_expand_tilde(self) -> None:
        home = Path("/Users/alice")
        self.assertEqual(expand_tilde("~", home), home)
        self.assertEqual(expand_tilde("~/dotfiles", home), home / "dotfiles")
        self.assertEqual(expand_tilde("/tmp/x", home), Path("/tmp/x"))

    def test_darwin_etc_conflicts_filters_symlinks_and_built_system(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sys_obj = make_system(tmp, os_name="darwin")
            (sys_obj.etc_dir / "nix").mkdir(parents=True)
            (sys_obj.etc_dir / "nix" / "nix.custom.conf").write_text("x=1\n", encoding="utf-8")
            (sys_obj.etc_dir / "zshrc").write_text("# stock\n", encoding="utf-8")
            (sys_obj.etc_dir / "bashrc").symlink_to("/etc/static/bashrc")

            # Unfiltered scan finds regular files only, ignoring symlinks.
            self.assertEqual(
                sys_obj.darwin_etc_conflicts(),
                ["nix/nix.custom.conf", "zshrc"],
            )

            # Filtered by built_system/etc only reports files nix-darwin actually manages.
            built = tmp / "built"
            (built / "etc").mkdir(parents=True)
            (built / "etc" / "zshrc").write_text("managed\n", encoding="utf-8")
            self.assertEqual(sys_obj.darwin_etc_conflicts(built), ["zshrc"])

    def test_darwin_ethernet_device_and_mac_parsing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            write_stub(
                stub_bin,
                "networksetup",
                """if [ "${1:-}" = "-listallhardwareports" ]; then
  cat <<'EOF'
Hardware Port: Ethernet
Device: en0
Ethernet Address: AA:BB:CC:DD:EE:FF

Hardware Port: Thunderbolt Bridge
Device: bridge0
Ethernet Address: 02:00:00:00:00:00
EOF
  exit 0
fi
cat <<'EOF'
An asterisk (*) denotes that a network service is disabled.
(*) Disabled Ethernet
(Hardware Port: USB Ethernet, Device: en9)

(1) Ethernet Adapter (en5)
(Hardware Port: Ethernet Adapter (en5), Device: en5)

(2) Ethernet
(Hardware Port: Ethernet, Device: en0)

(3) Wi-Fi
(Hardware Port: Wi-Fi, Device: en1)
EOF""",
            )
            write_stub(
                stub_bin,
                "ifconfig",
                """cat <<'EOF'
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
	ether 02:00:00:00:00:00
EOF""",
            )
            sys_obj = make_system(tmp, bin_dir=stub_bin)
            self.assertEqual(sys_obj.darwin_ethernet_port(), ("en0", "Ethernet"))
            dev = sys_obj.darwin_ethernet_device()
            self.assertEqual(dev, "en0")
            self.assertEqual(sys_obj.darwin_ethernet_mac(dev), "aa:bb:cc:dd:ee:ff")
            # Placeholder MAC from both sources returns None
            self.assertIsNone(sys_obj.darwin_ethernet_mac("bridge0"))

        # Wi-Fi-only MacBook with only Apple internal virtual Ethernet Adapter returns None
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub_bin = tmp / "bin"
            write_stub(
                stub_bin,
                "networksetup",
                """cat <<'EOF'
(1) Ethernet Adapter (en5)
(Hardware Port: Ethernet Adapter (en5), Device: en5)

(2) Wi-Fi
(Hardware Port: Wi-Fi, Device: en0)
EOF""",
            )
            sys_obj = make_system(tmp, bin_dir=stub_bin)
            self.assertIsNone(sys_obj.darwin_ethernet_port())
            self.assertIsNone(sys_obj.darwin_ethernet_device())


class UITest(unittest.TestCase):
    def test_rich_escapes_square_brackets_in_logs_and_tables(self) -> None:
        ui, out, err, _ = make_ui()
        ui.info("value [bold]literal[/bold] [y/N]")
        ui.print_kv_table("plan [v1]", [("Key", "[bracketed]")])
        self.assertIn("[info] value [bold]literal[/bold] [y/N]", err.getvalue())
        self.assertIn("plan [v1]", out.getvalue())
        self.assertIn("[bracketed]", out.getvalue())

    def test_select_by_index_and_value_and_default(self) -> None:
        choices = [("switch", "Switch"), ("dendritic", "Dendritic"), ("quit", "Quit")]
        ui, _, _, _ = make_ui(inputs="\n")
        self.assertEqual(ui.select("Choose", choices, default="dendritic"), "dendritic")

        ui2, _, _, _ = make_ui(inputs="1\n")
        self.assertEqual(ui2.select("Choose", choices, default="dendritic"), "switch")

        ui3, _, _, _ = make_ui(inputs="quit\n")
        self.assertEqual(ui3.select("Choose", choices, default="switch"), "quit")

        ui4, _, _, _ = make_ui(inputs="99\n")
        with self.assertRaises(InstallError):
            ui4.select("Choose", choices)

    def test_select_without_tty(self) -> None:
        choices = [("switch", "Switch"), ("dendritic", "Dendritic")]
        ui_no_tty, _, _, _ = make_ui(has_tty=False, assume_yes=False)
        with self.assertRaises(InstallError):
            ui_no_tty.select("Choose", choices)

        ui_yes, _, _, _ = make_ui(has_tty=False, assume_yes=True)
        self.assertEqual(ui_yes.select("Choose", choices, default="dendritic"), "dendritic")

    def test_confirm_and_ask_yes_no(self) -> None:
        ui_no, _, _, _ = make_ui(inputs="n\n")
        with self.assertRaises(UserAbort):
            ui_no.confirm("Proceed?")

        ui_yes, _, _, _ = make_ui(inputs="y\n")
        ui_yes.confirm("Proceed?")

        ui_no_tty, _, _, _ = make_ui(has_tty=False, assume_yes=False)
        with self.assertRaises(InstallError):
            ui_no_tty.confirm("Proceed?")

        ui_assume, _, _, _ = make_ui(has_tty=False, assume_yes=True)
        ui_assume.confirm("Proceed?")

    def test_prompt_secret(self) -> None:
        ui, _, _, _ = make_ui(inputs="super-secret\n")
        self.assertEqual(ui.prompt_secret("Password: "), "super-secret")

        ui_no_tty, _, _, _ = make_ui(has_tty=False)
        with self.assertRaises(InstallError):
            ui_no_tty.prompt_secret("Password: ")

    def test_can_use_questionary_rejects_unselectable_stdin_fd(self) -> None:
        # Real pty slave supports DefaultSelector (kqueue on macOS, epoll on Linux).
        master_fd, slave_fd = pty.openpty()
        try:
            self.assertTrue(UI._fd_supports_default_selector(slave_fd))
        finally:
            os.close(master_fd)
            os.close(slave_fd)

        # If DefaultSelector raises OSError(EINVAL) (like macOS /dev/tty), fall back cleanly.
        ui = UI(env={"TERM": "xterm-256color"})
        fake_tty = mock.MagicMock()
        fake_tty.isatty.return_value = True
        fake_tty.fileno.return_value = 999999
        with (
            mock.patch("dotfiles_installer.ui.sys.stdin", fake_tty),
            mock.patch("dotfiles_installer.ui.sys.stderr", fake_tty),
            mock.patch.object(UI, "_fd_supports_default_selector", return_value=False),
        ):
            self.assertFalse(ui._can_use_questionary())


if __name__ == "__main__":
    unittest.main()
