"""Tests for ruamel.yaml SOPS enrollment and fleet configuration updaters."""

from __future__ import annotations

import stat
import tempfile
import unittest
from pathlib import Path

from dotfiles_installer.sops_enroll import (
    make_yaml,
    sops_file_recipients,
    update_lib_default_ssh_keys,
    update_personal_sops_yaml,
    update_rex_init_lua,
    update_router_dhcp_reservation,
    update_ssh_host_keys,
    write_yubikey_identities,
)

from .helpers import REPO_ROOT, copy_writable_file


class SopsEnrollTest(unittest.TestCase):
    def test_update_personal_sops_yaml_preserves_comments_and_anchors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sops_yaml = Path(td) / ".sops.yaml"
            copy_writable_file(REPO_ROOT / "sops" / ".sops.yaml", sops_yaml)

            host_age = "age1testms1host0000000000000000000000000000000000000000000000"
            user_age = "age1testms1user0000000000000000000000000000000000000000000000"

            changed = update_personal_sops_yaml(
                sops_yaml, host="pp-ms1", host_age=host_age, user_age=user_age
            )
            self.assertTrue(changed)

            rendered = sops_yaml.read_text(encoding="utf-8")
            # Existing comments and anchors survive round-trip.
            self.assertIn("# Admin user keys", rendered)
            self.assertIn("&pperanich-admin", rendered)
            self.assertIn("&yubikey0-slot1", rendered)
            self.assertIn("&pp-ml1-ssh", rendered)
            # New anchors and aliases added cleanly on single lines inside their own sections.
            self.assertIn(f"&pp-ms1-ssh {host_age}", rendered)
            self.assertIn("*pp-ms1-ssh", rendered)
            self.assertIn(f"&pp-ms1-user {user_age}", rendered)
            self.assertIn("*pp-ms1-user", rendered)
            self.assertLess(rendered.index("&pp-ms1-user"), rendered.index("# Host keys"))
            self.assertLess(rendered.index("&pp-ms1-ssh"), rendered.index("# Hardware security keys"))

            # Parses cleanly as YAML and attaches aliases to the right rules.
            parsed = make_yaml().load(rendered)
            ms1_rule = next(r for r in parsed["creation_rules"] if "machines/pp-ms1" in r["path_regex"])
            self.assertIn(host_age, [str(x) for x in ms1_rule["key_groups"][0]["age"]])
            desk_rule = next(
                r for r in parsed["creation_rules"] if "pperanich-desktop" in r["path_regex"]
            )
            self.assertIn(user_age, [str(x) for x in desk_rule["key_groups"][0]["age"]])

            # Idempotent on second run.
            changed2 = update_personal_sops_yaml(
                sops_yaml, host="pp-ms1", host_age=host_age, user_age=user_age
            )
            self.assertFalse(changed2)
            self.assertEqual(sops_yaml.read_text(encoding="utf-8"), rendered)

            # Updating host key replaces the anchor value in-place without duplicating.
            host_age2 = "age1testms1host2222222222222222222222222222222222222222222222"
            changed3 = update_personal_sops_yaml(
                sops_yaml, host="pp-ms1", host_age=host_age2, user_age=user_age
            )
            self.assertTrue(changed3)
            rendered3 = sops_yaml.read_text(encoding="utf-8")
            self.assertIn(f"&pp-ms1-ssh {host_age2}", rendered3)
            self.assertNotIn(host_age, rendered3)
            self.assertEqual(rendered3.count("&pp-ms1-ssh"), 1)

    def test_update_personal_sops_yaml_skips_duplicate_admin_user_key(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sops_yaml = Path(td) / ".sops.yaml"
            copy_writable_file(REPO_ROOT / "sops" / ".sops.yaml", sops_yaml)

            # Extract the existing &pperanich key value from the real file.
            data = make_yaml().load(sops_yaml.read_text(encoding="utf-8"))
            users_group = next(v for entry in data["keys"] for k, v in entry.items() if k.anchor.value == "users")
            existing_admin_age = str(users_group[0])

            host_age = "age1testms1host3333333333333333333333333333333333333333333333"
            update_personal_sops_yaml(
                sops_yaml, host="pp-ms1", host_age=host_age, user_age=existing_admin_age
            )
            rendered = sops_yaml.read_text(encoding="utf-8")
            self.assertNotIn("&pp-ms1-user", rendered)

    def test_sops_file_recipients_reads_real_encrypted_files(self) -> None:
        ms1_recips = sops_file_recipients(REPO_ROOT / "sops" / "machines" / "pp-ms1.yaml")
        self.assertTrue(ms1_recips)
        self.assertTrue(all(r.startswith("age1") for r in ms1_recips))

        desk_recips = sops_file_recipients(REPO_ROOT / "sops" / "users" / "pperanich-desktop.yaml")
        self.assertTrue(desk_recips)

    def test_write_yubikey_identities_dedups_and_sets_0600(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            yk_file = Path(td) / "age" / "yubikey-identity.txt"
            res1 = write_yubikey_identities(yk_file, ["AGE-PLUGIN-YUBIKEY-1AAA", "AGE-PLUGIN-YUBIKEY-1AAA"])
            self.assertEqual(res1, ["AGE-PLUGIN-YUBIKEY-1AAA"])
            self.assertEqual(stat.S_IMODE(yk_file.stat().st_mode), 0o600)

            res2 = write_yubikey_identities(yk_file, ["AGE-PLUGIN-YUBIKEY-1AAA", "AGE-PLUGIN-YUBIKEY-1BBB"])
            self.assertEqual(res2, ["AGE-PLUGIN-YUBIKEY-1AAA", "AGE-PLUGIN-YUBIKEY-1BBB"])
            self.assertEqual(
                yk_file.read_text(encoding="utf-8").splitlines(),
                ["AGE-PLUGIN-YUBIKEY-1AAA", "AGE-PLUGIN-YUBIKEY-1BBB"],
            )

    def test_update_ssh_host_keys_alphabetical_and_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "lib").mkdir()
            copy_writable_file(REPO_ROOT / "lib" / "ssh-host-keys.nix", root / "lib" / "ssh-host-keys.nix")

            pub1 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestMs1Key1"
            self.assertTrue(update_ssh_host_keys(root, "pp-ms1", pub1))
            text = (root / "lib" / "ssh-host-keys.nix").read_text(encoding="utf-8")
            self.assertIn(f'  pp-ms1 = "{pub1}";', text)
            self.assertLess(text.index("pp-ms1"), text.index("pp-nas1"))

            # Idempotent re-run
            self.assertFalse(update_ssh_host_keys(root, "pp-ms1", pub1))

            # Update existing entry in-place
            pub2 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestMs1Key2"
            self.assertTrue(update_ssh_host_keys(root, "pp-ms1", pub2))
            text2 = (root / "lib" / "ssh-host-keys.nix").read_text(encoding="utf-8")
            self.assertIn(pub2, text2)
            self.assertNotIn(pub1, text2)

    def test_update_lib_default_ssh_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "lib").mkdir()
            copy_writable_file(REPO_ROOT / "lib" / "default.nix", root / "lib" / "default.nix")

            pub = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestUserKey pperanich@pp-ms1"
            self.assertTrue(update_lib_default_ssh_keys(root, "pp-ms1", pub, add_to_deploy=True))
            text = (root / "lib" / "default.nix").read_text(encoding="utf-8")
            self.assertIn(f'  ppms1Key = "{pub}";', text)
            self.assertIn("    pp-ms1 = ppms1Key;", text)
            self.assertIn("deploySshKeys = [ adminKey ppms1Key ];", text)
            # Idempotent
            self.assertFalse(update_lib_default_ssh_keys(root, "pp-ms1", pub, add_to_deploy=True))

        # Test add_to_deploy=False leaves deploySshKeys untouched.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "lib").mkdir()
            copy_writable_file(REPO_ROOT / "lib" / "default.nix", root / "lib" / "default.nix")

            pub = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestUserKey2 pperanich@pp-ms2"
            self.assertTrue(update_lib_default_ssh_keys(root, "pp-ms2", pub, add_to_deploy=False))
            text = (root / "lib" / "default.nix").read_text(encoding="utf-8")
            self.assertIn("    pp-ms2 = ppms2Key;", text)
            self.assertIn("deploySshKeys = [ adminKey ];", text)

    def test_update_router_dhcp_reservation_stays_in_main_segment(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dst = root / "machines" / "pp-router1" / "configuration.nix"
            dst.parent.mkdir(parents=True)
            copy_writable_file(REPO_ROOT / "machines" / "pp-router1" / "configuration.nix", dst)

            changed, ip = update_router_dhcp_reservation(root, "pp-ms1", "AA:BB:CC:DD:EE:FF")
            self.assertTrue(changed)
            self.assertEqual(ip, 50)
            text = dst.read_text(encoding="utf-8")
            self.assertIn('hostname = "pp-ms1";', text)
            self.assertIn('mac = "aa:bb:cc:dd:ee:ff";', text)
            # Inserted before the `iot = {` block.
            self.assertLess(text.index('hostname = "pp-ms1";'), text.index("iot = {"))

            # Idempotent on same host.
            changed2, ip2 = update_router_dhcp_reservation(root, "pp-ms1", "AA:BB:CC:DD:EE:FF")
            self.assertFalse(changed2)
            self.assertIsNone(ip2)

            # Second distinct host gets 51.
            changed3, ip3 = update_router_dhcp_reservation(root, "pp-ms2", "11:22:33:44:55:66")
            self.assertTrue(changed3)
            self.assertEqual(ip3, 51)

    def test_update_rex_init_lua(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dst = root / "home" / ".config" / "rex" / "init.lua"
            dst.parent.mkdir(parents=True)
            copy_writable_file(REPO_ROOT / "home" / ".config" / "rex" / "init.lua", dst)

            self.assertTrue(update_rex_init_lua(root, "pp-ms1"))
            text = dst.read_text(encoding="utf-8")
            self.assertIn('label = "pp-ms1"', text)
            self.assertIn('ssh://pp-ms1.pp-ts', text)
            self.assertLess(text.index('label = "pp-ms1"'), text.index('rex.bind('))

            # Idempotent
            self.assertFalse(update_rex_init_lua(root, "pp-ms1"))


if __name__ == "__main__":
    unittest.main()
