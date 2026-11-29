"""End-to-end tests for #dendritic and #private template scaffolding and SOPS bootstrap."""

from __future__ import annotations

import stat
import tempfile
import unittest
from pathlib import Path

from dotfiles_installer.sops_enroll import make_yaml
from dotfiles_installer.templates import (
    bootstrap_template_secrets,
    format_template_next_steps,
    private_rename,
    rename_machine,
    rename_user,
)

from .helpers import REPO_ROOT, copy_writable_tree, make_system, make_ui, write_stub


class TemplateScaffoldingTest(unittest.TestCase):
    def test_dendritic_template_renames_darwin_and_nixos(self) -> None:
        for cls, host, plat in (
            ("darwin", "my-mac", "aarch64-darwin"),
            ("nixos", "my-box", "x86_64-linux"),
        ):
            with self.subTest(cls=cls), tempfile.TemporaryDirectory() as td:
                dest = Path(td) / "nix-config"
                copy_writable_tree(REPO_ROOT / "templates" / "dendritic", dest)

                rename_user(dest, "alice", kind="dendritic")
                rename_machine(dest, cls, host, plat, kind="dendritic")

                self.assertTrue((dest / "modules" / "users" / "alice.nix").is_file())
                self.assertTrue((dest / "home-profiles" / "alice" / "default.nix").is_file())
                self.assertFalse((dest / "modules" / "users" / "example.nix").exists())

                cfg = dest / "machines" / cls / host / "configuration.nix"
                self.assertTrue(cfg.is_file())
                other = "nixos" if cls == "darwin" else "darwin"
                self.assertFalse((dest / "machines" / other).exists())

                cfg_text = cfg.read_text(encoding="utf-8")
                self.assertIn(f'networking.hostName = "{host}";', cfg_text)
                self.assertIn(f'nixpkgs.hostPlatform = "{plat}";', cfg_text)
                self.assertIn("alice", cfg_text)
                self.assertNotIn("example", cfg_text)

                # sops/.sops.yaml valid YAML with host anchor and no example anchors
                sops_text = (dest / "sops" / ".sops.yaml").read_text(encoding="utf-8")
                make_yaml().load(sops_text)
                self.assertIn(f"&{host}", sops_text)
                self.assertIn(f"*{host}", sops_text)
                self.assertNotIn("example-darwin", sops_text)
                self.assertNotIn("example-nixos", sops_text)

                steps = format_template_next_steps(dest, cls, host, "alice", True, kind="dendritic")
                if cls == "nixos":
                    self.assertIn(f"machines/nixos/{host}/hardware-configuration.nix", steps)
                else:
                    self.assertIn(f"darwin-rebuild switch --flake .#{host}", steps)

    def test_private_template_renames_flat_layout_and_upstream(self) -> None:
        for cls, host, plat in (
            ("darwin", "work-mac", "aarch64-darwin"),
            ("nixos", "work-box", "x86_64-linux"),
        ):
            with self.subTest(cls=cls), tempfile.TemporaryDirectory() as td:
                dest = Path(td) / "nix-private"
                copy_writable_tree(REPO_ROOT / "templates" / "private", dest)

                private_rename(dest, "github:alice/dotfiles")
                rename_user(dest, "alice", kind="private")
                rename_machine(dest, cls, host, plat, kind="private")

                self.assertIn("github:alice/dotfiles", (dest / "flake.nix").read_text(encoding="utf-8"))
                self.assertNotIn("github:you/your-config", (dest / "flake.nix").read_text(encoding="utf-8"))

                # Private template uses flat machines/<host>/configuration.nix
                cfg = dest / "machines" / host / "configuration.nix"
                self.assertTrue(cfg.is_file())
                other = "nixos" if cls == "darwin" else "darwin"
                self.assertFalse((dest / "machines" / f"example-{other}").exists())

                cfg_text = cfg.read_text(encoding="utf-8")
                self.assertIn(f'networking.hostName = "{host}";', cfg_text)
                self.assertIn(f'nixpkgs.hostPlatform = "{plat}";', cfg_text)
                self.assertIn("my.alice.", cfg_text)
                self.assertNotIn("my.example.", cfg_text)
                self.assertNotIn("/Users/example/", cfg_text)

                sops_text = (dest / "sops" / ".sops.yaml").read_text(encoding="utf-8")
                make_yaml().load(sops_text)
                self.assertIn(f"&{host}", sops_text)
                self.assertNotIn("example-darwin", sops_text)
                self.assertNotIn("example-nixos", sops_text)

                steps = format_template_next_steps(
                    dest, cls, host, "alice", False, kind="private", upstream="github:alice/dotfiles"
                )
                if cls == "nixos":
                    self.assertIn(f"machines/{host}/hardware-configuration.nix", steps)
                    self.assertNotIn(f"machines/nixos/{host}/", steps)

    def test_bootstrap_template_secrets_real_sops_encryption(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dest = tmp / "nix-config"
            copy_writable_tree(REPO_ROOT / "templates" / "dendritic", dest)
            rename_user(dest, "alice", kind="dendritic")
            rename_machine(dest, "darwin", "my-mac", "aarch64-darwin", kind="dendritic")

            sys_obj = make_system(tmp, os_name="darwin", user="alice")
            # Pre-create a real SSH host key in fake /etc/ssh so both admin and host recipients are encrypted.
            host_ssh_dir = sys_obj.etc_dir / "ssh"
            host_ssh_dir.mkdir(parents=True)
            sys_obj.run(
                [
                    "ssh-keygen",
                    "-t",
                    "ed25519",
                    "-N",
                    "",
                    "-f",
                    str(host_ssh_dir / "ssh_host_ed25519_key"),
                    "-q",
                ],
                check=True,
            )

            # Inputs:
            #   1. SSH key menu -> "1" (__generate__)
            #   2. New key path -> "" (default ~/.ssh/id_ed25519)
            #   3. Login password -> "" (blank -> auto-generate 24-char password)
            ui, _, err, _ = make_ui(inputs="1\n\n\n")

            ok, generated_pw = bootstrap_template_secrets(
                sys_obj, ui, dest, "alice", "my-mac", kind="dendritic"
            )
            self.assertTrue(ok, msg=err.getvalue())
            assert generated_pw is not None
            self.assertEqual(len(generated_pw), 24)

            secrets_path = dest / "sops" / "secrets.yaml"
            enc_text = secrets_path.read_text(encoding="utf-8")
            self.assertIn("ENC[", enc_text)
            self.assertNotIn("REPLACE_ME", enc_text)
            self.assertGreaterEqual(enc_text.count("recipient: age1"), 2)
            self.assertEqual(stat.S_IMODE(secrets_path.stat().st_mode), 0o644)

            # Admin age identity saved with 0600
            age_key = sys_obj.home / ".config" / "sops" / "age" / "keys.txt"
            self.assertTrue(age_key.is_file())
            self.assertEqual(stat.S_IMODE(age_key.stat().st_mode), 0o600)
            self.assertIn("AGE-SECRET-KEY-", age_key.read_text(encoding="utf-8"))

            # Dendritic validateSopsFiles flipped to true
            sops_nix = (dest / "modules" / "system" / "sops.nix").read_text(encoding="utf-8")
            self.assertIn("validateSopsFiles = lib.mkDefault true;", sops_nix)

    def test_bootstrap_template_secrets_deletes_plaintext_on_sops_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dest = tmp / "nix-config"
            copy_writable_tree(REPO_ROOT / "templates" / "dendritic", dest)
            rename_user(dest, "alice", kind="dendritic")
            rename_machine(dest, "darwin", "my-mac", "aarch64-darwin", kind="dendritic")

            stub_bin = tmp / "bin"
            write_stub(stub_bin, "sops", "exit 1")
            sys_obj = make_system(tmp, os_name="darwin", user="alice", bin_dir=stub_bin)

            # Inputs:
            #   1. SSH key menu -> "1" (__generate__)
            #   2. New key path -> "" (default)
            #   3. Generate host key? -> "n"
            #   4. Login password -> "" (auto-generate)
            ui, _, err, _ = make_ui(inputs="1\n\nn\n\n")

            ok, pw = bootstrap_template_secrets(
                sys_obj, ui, dest, "alice", "my-mac", kind="dendritic"
            )
            self.assertFalse(ok)
            self.assertIsNone(pw)
            self.assertFalse((dest / "sops" / "secrets.yaml").exists())
            self.assertIn("removed the plaintext secrets file", err.getvalue())


if __name__ == "__main__":
    unittest.main()
