"""Scaffolding #dendritic and #private flake templates with structured renames and SOPS bootstrap."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import string
from io import StringIO
from pathlib import Path

from ruamel.yaml.scalarstring import PlainScalarString

from .sops_enroll import clean_sops_env, make_yaml
from .system import System, expand_tilde, require_valid_names
from .ui import UI, InstallError

PASSWORD_ALPHABET = string.ascii_letters + string.digits


def rename_user(dest: Path, user: str, kind: str = "dendritic") -> None:
    """Rename the template's `example` user cleanly across both dendritic and private templates."""
    if user == "example":
        return

    old_mod = dest / "modules" / "users" / "example.nix"
    new_mod = dest / "modules" / "users" / f"{user}.nix"
    if old_mod.exists():
        old_mod.rename(new_mod)

    old_prof = dest / "home-profiles" / "example"
    new_prof = dest / "home-profiles" / user
    if old_prof.exists():
        old_prof.rename(new_prof)

    if new_mod.is_file():
        text = new_mod.read_text(encoding="utf-8")
        if kind == "dendritic":
            text = re.sub(
                r"(?ms)^# Rename checklist when you make this your own:.*?^#   4\.[^\n]*\n",
                "",
                text,
            )
        elif kind == "private":
            text = re.sub(
                r"(?ms)^# Rename this file, username,.*?^# and the passwords/example key[^\n]*\n",
                "",
                text,
            )
        text = text.replace('username = "example";', f'username = "{user}";')
        text = text.replace("home-profiles/example", f"home-profiles/{user}")
        new_mod.write_text(text, encoding="utf-8")

    prof_file = new_prof / "default.nix"
    if prof_file.is_file():
        text = prof_file.read_text(encoding="utf-8")
        text = text.replace('home.username = "example";', f'home.username = "{user}";')
        text = text.replace("homeConfigurations.example", f"homeConfigurations.{user}")
        text = text.replace("home-manager.users.example", f"home-manager.users.{user}")
        text = text.replace("modules/users/example.nix", f"modules/users/{user}.nix")
        prof_file.write_text(text, encoding="utf-8")

    secrets_file = dest / "sops" / "secrets.yaml"
    if secrets_file.is_file():
        text = secrets_file.read_text(encoding="utf-8")
        text = re.sub(r"(?m)^  example: ", f"  {user}: ", text)
        if kind == "private":
            text = re.sub(r"(?m)^# Rename `example` to match[^\n]*\n", "", text)
            text = text.replace("home-profiles/example", f"home-profiles/{user}")
        else:
            text = text.replace("for the example user", f"for the {user} user")
        secrets_file.write_text(text, encoding="utf-8")

    if kind == "dendritic":
        home_nix = dest / "modules" / "flake-parts" / "home.nix"
        if home_nix.is_file():
            home_nix.write_text(
                home_nix.read_text(encoding="utf-8").replace(".#example", f".#{user}"),
                encoding="utf-8",
            )
        sops_nix = dest / "modules" / "system" / "sops.nix"
        if sops_nix.is_file():
            sops_nix.write_text(
                sops_nix.read_text(encoding="utf-8").replace(
                    "modules/users/example.nix", f"modules/users/{user}.nix"
                ),
                encoding="utf-8",
            )

    machine_cfgs = list((dest / "machines").glob("*/*/configuration.nix")) + list(
        (dest / "machines").glob("*/configuration.nix")
    )
    for cfg in machine_cfgs:
        text = cfg.read_text(encoding="utf-8")
        text = re.sub(r"(?m)^    example$", f"    {user}", text)
        text = text.replace("my.example.", f"my.{user}.")
        text = text.replace("/Users/example/", f"/Users/{user}/")
        cfg.write_text(text, encoding="utf-8")


def rename_machine(
    dest: Path,
    cls: str,
    host: str,
    platform_str: str,
    kind: str = "dendritic",
) -> None:
    """Rename the template's example machine across nested (dendritic) or flat (private) layouts."""
    other = "nixos" if cls == "darwin" else "darwin"

    nested_src = dest / "machines" / cls / f"example-{cls}"
    if nested_src.is_dir():
        target_dir = dest / "machines" / cls / host
        nested_src.rename(target_dir)
        other_dir = dest / "machines" / other
        if other_dir.exists():
            shutil.rmtree(other_dir)
    else:
        flat_src = dest / "machines" / f"example-{cls}"
        target_dir = dest / "machines" / host
        flat_src.rename(target_dir)
        other_dir = dest / "machines" / f"example-{other}"
        if other_dir.exists():
            shutil.rmtree(other_dir)

    cfg = target_dir / "configuration.nix"
    text = cfg.read_text(encoding="utf-8")
    text = text.replace(f'networking.hostName = "example-{cls}";', f'networking.hostName = "{host}";')
    text = re.sub(
        r'nixpkgs\.hostPlatform = "[^"]*";',
        f'nixpkgs.hostPlatform = "{platform_str}";',
        text,
    )
    cfg.write_text(text, encoding="utf-8")

    # Update sops/.sops.yaml using ruamel.yaml (preserving comments & anchors).
    sops_yaml = dest / "sops" / ".sops.yaml"
    if sops_yaml.is_file():
        y = make_yaml()
        data = y.load(sops_yaml.read_text(encoding="utf-8"))
        keep_anchor = f"example-{cls}"
        drop_anchor = f"example-{other}"
        keys = data.get("keys", [])
        new_keys = []
        renamed_scalar = None
        for item in keys:
            anc = getattr(item, "anchor", None)
            name = anc.value if anc is not None else None
            if name == drop_anchor:
                continue
            if name == keep_anchor:
                val = PlainScalarString(str(item))
                val.yaml_set_anchor(host, always_dump=True)
                renamed_scalar = val
                new_keys.append(val)
            else:
                new_keys.append(item)
        data["keys"] = new_keys

        for rule in data.get("creation_rules", []):
            for kg in rule.get("key_groups", []):
                age_list = kg.get("age", [])
                new_age = []
                for item in age_list:
                    anc = getattr(item, "anchor", None)
                    name = anc.value if anc is not None else None
                    if name == drop_anchor:
                        continue
                    if name == keep_anchor and renamed_scalar is not None:
                        new_age.append(renamed_scalar)
                    else:
                        new_age.append(item)
                kg["age"] = new_age

        buf = StringIO()
        y.dump(data, buf)
        sops_yaml.write_text(buf.getvalue(), encoding="utf-8")

    if kind == "dendritic":
        home_nix = dest / "modules" / "flake-parts" / "home.nix"
        if home_nix.is_file():
            home_nix.write_text(
                home_nix.read_text(encoding="utf-8").replace(
                    'withSystem "x86_64-linux"', f'withSystem "{platform_str}"'
                ),
                encoding="utf-8",
            )


def private_rename(dest: Path, upstream: str) -> None:
    flake = dest / "flake.nix"
    flake.write_text(
        flake.read_text(encoding="utf-8").replace("github:you/your-config", upstream),
        encoding="utf-8",
    )


def _list_ed25519_keys(home: Path) -> list[Path]:
    ssh_dir = home / ".ssh"
    if not ssh_dir.is_dir():
        return []
    found: list[Path] = []
    for pub in sorted(ssh_dir.glob("*.pub")):
        priv = pub.with_suffix("")
        if priv.is_file() and pub.read_text(encoding="utf-8", errors="ignore").startswith("ssh-ed25519 "):
            found.append(priv)
    return found


def _key_is_usable(sys: System, priv: Path) -> bool:
    return sys.run(["ssh-keygen", "-y", "-P", "", "-f", str(priv)], capture=True).returncode == 0


def _choose_ssh_key(sys: System, ui: UI) -> Path | None:
    keys = _list_ed25519_keys(sys.home)
    choices: list[tuple[str, str]] = []
    for priv in keys:
        label = (
            "no passphrase"
            if _key_is_usable(sys, priv)
            else "passphrase-protected, cannot be used unattended"
        )
        choices.append((str(priv), f"{priv}  ({label})"))
    choices.append(("__generate__", "Generate a new key for this configuration"))

    pick = ui.select(
        "SSH key for SOPS admin recipient",
        choices,
        default="__generate__",
        preamble=(
            "The selected key's public half is converted to an age recipient in\n"
            "sops/.sops.yaml so you can edit secrets. Its private half stays on\n"
            "disk and is never written into sops/secrets.yaml."
        ),
    )

    if pick == "__generate__":
        default_new = sys.home / ".ssh" / "id_ed25519"
        if default_new.exists():
            default_new = sys.home / ".ssh" / "id_ed25519_nixcfg"
        priv = expand_tilde(ui.prompt_value("New key path", str(default_new)), sys.home)
        if priv.exists():
            ui.error(f"{priv} already exists")
            return None
        if not priv.parent.is_dir():
            priv.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(priv.parent, 0o700)
        sys.run(
            [
                "ssh-keygen",
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                f"{sys.user}@{sys.detect_hostname() or 'localhost'}",
                "-f",
                str(priv),
                "-q",
            ],
            check=True,
        )
        os.chmod(priv, 0o600)
        return priv

    priv = Path(pick)
    if not _key_is_usable(sys, priv):
        ui.error(f"{priv} is passphrase-protected, so sops-nix cannot read it")
        ui.error("pick another key or generate a new one")
        return None
    return priv


def _choose_password(ui: UI) -> tuple[str, bool] | None:
    p1 = ui.prompt_secret("Login password (blank generates one): ")
    if not p1:
        generated = "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(24))
        return generated, True
    p2 = ui.prompt_secret("Confirm: ")
    if p1 != p2:
        ui.error("passwords did not match")
        return None
    return p1, False


def _ensure_host_key_optional(sys: System, ui: UI) -> Path | None:
    key = sys.etc_dir / "ssh" / "ssh_host_ed25519_key"
    pub = Path(f"{key}.pub")
    if pub.exists():
        return pub
    ui.warn(f"no {pub}, so this machine has no SSH host key yet")
    ui.warn("without it sops-nix cannot decrypt system secrets at activation")
    if not ui.ask_yes_no("Generate a host key now (needs sudo)?", default=False):
        return None
    try:
        sys.sudo_preflight(ui)
        sys.run_as_root(["mkdir", "-p", str(key.parent)])
        sys.run_as_root(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(key), "-q"])
        return pub if pub.exists() else None
    except InstallError:
        return None


def bootstrap_template_secrets(
    sys: System,
    ui: UI,
    dest: Path,
    user: str,
    host: str,
    kind: str = "dendritic",
) -> tuple[bool, str | None]:
    """Bootstrap encrypted sops/secrets.yaml for a scaffolded template.

    Returns (succeeded, generated_password_or_None). Never leaves plaintext on disk on failure.
    """
    for tool in ("ssh-keygen", "sops", "ssh-to-age", "mkpasswd"):
        if not sys.resolve_cmd(tool):
            ui.error(f"{tool} not found; cannot bootstrap secrets")
            return False, None

    sops_bin = sys.resolve_cmd("sops")
    ssh_to_age = sys.resolve_cmd("ssh-to-age")
    mkpasswd = sys.resolve_cmd("mkpasswd")
    assert sops_bin and ssh_to_age and mkpasswd

    key = _choose_ssh_key(sys, ui)
    if key is None:
        return False, None
    ui.info(f"using {key}")

    admin_res = sys.run([ssh_to_age, "-i", f"{key}.pub"], capture=True)
    admin_age = admin_res.stdout.strip()
    if admin_res.returncode != 0 or not admin_age.startswith("age1"):
        ui.error(f"could not derive an age recipient from {key}.pub")
        return False, None

    host_pub = _ensure_host_key_optional(sys, ui)
    host_age = ""
    if host_pub is not None:
        hres = sys.run([ssh_to_age, "-i", str(host_pub)], capture=True)
        if hres.returncode == 0 and hres.stdout.strip().startswith("age1"):
            host_age = hres.stdout.strip()

    pw_choice = _choose_password(ui)
    if pw_choice is None:
        return False, None
    password, was_generated = pw_choice

    h_res = sys.run([mkpasswd, "-m", "sha-512", "-s"], input_text=f"{password}\n", capture=True)
    pw_hash = h_res.stdout.strip()
    if h_res.returncode != 0 or not pw_hash.startswith("$6$"):
        ui.error("mkpasswd did not return a sha-512 hash")
        return False, None

    ui.step("Writing age recipients into sops/.sops.yaml")
    sops_yaml = dest / "sops" / ".sops.yaml"
    y = make_yaml()
    data = y.load(sops_yaml.read_text(encoding="utf-8"))
    new_keys = []
    admin_scalar = PlainScalarString(admin_age)
    admin_scalar.yaml_set_anchor("admin", always_dump=True)
    host_scalar = None
    if host_age:
        host_scalar = PlainScalarString(host_age)
        host_scalar.yaml_set_anchor(host, always_dump=True)
    for item in data.get("keys", []):
        anc = getattr(item, "anchor", None)
        name = anc.value if anc is not None else None
        if name == "admin":
            new_keys.append(admin_scalar)
        elif name == host:
            if host_scalar is not None:
                new_keys.append(host_scalar)
        else:
            new_keys.append(item)
    data["keys"] = new_keys

    for rule in data.get("creation_rules", []):
        for kg in rule.get("key_groups", []):
            new_age = []
            for item in kg.get("age", []):
                anc = getattr(item, "anchor", None)
                name = anc.value if anc is not None else None
                if name == "admin":
                    new_age.append(admin_scalar)
                elif name == host:
                    if host_scalar is not None:
                        new_age.append(host_scalar)
                else:
                    new_age.append(item)
            kg["age"] = new_age

    if not host_age:
        ui.warn("encrypting to your key only; this machine cannot decrypt yet")
    buf = StringIO()
    y.dump(data, buf)
    sops_yaml.write_text(buf.getvalue(), encoding="utf-8")

    secrets_path = dest / "sops" / "secrets.yaml"
    plaintext_lines = ["passwords:\n", f'  {user}: "{pw_hash}"\n']
    if kind != "private":
        plaintext_lines.extend(["api_keys:\n", "  openai: REPLACE_ME\n"])

    encrypted_ok = False
    try:
        fd = os.open(secrets_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.writelines(plaintext_lines)

        ui.step("Encrypting sops/secrets.yaml")
        env = clean_sops_env(sys.env)
        enc_res = sys.run(
            [sops_bin, "--config", "sops/.sops.yaml", "-e", "-i", "sops/secrets.yaml"],
            cwd=dest,
            env=env,
            capture=True,
        )
        if enc_res.returncode != 0:
            ui.error("sops failed to encrypt; removed the plaintext secrets file")
            return False, None
        enc_text = secrets_path.read_text(encoding="utf-8")
        if "ENC[" not in enc_text:
            ui.error("sops reported success but wrote no ciphertext; removed the file")
            return False, None
        if f"recipient: {admin_age}" not in enc_text:
            ui.error("encrypted to unexpected recipients; removed the file")
            return False, None
        if host_age and f"recipient: {host_age}" not in enc_text:
            ui.error("the host recipient is missing from the result; removed the file")
            return False, None
        os.chmod(secrets_path, 0o644)
        encrypted_ok = True
    finally:
        if not encrypted_ok and secrets_path.exists():
            secrets_path.unlink(missing_ok=True)

    id_res = sys.run([ssh_to_age, "-private-key", "-i", str(key)], capture=True)
    identity = id_res.stdout.strip()
    if id_res.returncode == 0 and identity:
        age_dir = sys.home / ".config" / "sops" / "age"
        age_file = age_dir / "keys.txt"
        age_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(age_dir, 0o700)
        if not age_file.exists():
            fd = os.open(age_file, os.O_WRONLY | os.O_CREAT, 0o600)
            os.close(fd)
        os.chmod(age_file, 0o600)
        existing = age_file.read_text(encoding="utf-8")
        if identity not in existing:
            with open(age_file, "a", encoding="utf-8") as fh:
                fh.write(f"{identity}\n")
        ui.info(f"age identity available in {age_file}")

    if kind == "private":
        if not host_age:
            ui.warn("this host has no age recipient yet, so it cannot decrypt:")
            ui.warn("add one to sops/.sops.yaml and run 'sops updatekeys sops/secrets.yaml'")
    else:
        if host_age:
            sops_nix = dest / "modules" / "system" / "sops.nix"
            if sops_nix.is_file():
                sops_nix.write_text(
                    sops_nix.read_text(encoding="utf-8").replace(
                        "validateSopsFiles = lib.mkDefault false;",
                        "validateSopsFiles = lib.mkDefault true;",
                    ),
                    encoding="utf-8",
                )
        else:
            ui.warn("left validateSopsFiles = false: add this host's recipient to")
            ui.warn("sops/.sops.yaml, run 'sops updatekeys sops/secrets.yaml', then enable it")

    return True, (password if was_generated else None)


def _git_commit_initial(sys: System, dest: Path, message: str) -> None:
    if sys.run(["git", "-C", str(dest), "diff", "--cached", "--quiet"], capture=True).returncode == 0:
        return
    if sys.run(["git", "-C", str(dest), "commit", "--quiet", "-m", message], capture=True).returncode == 0:
        return
    sys.run(
        [
            "git",
            "-C",
            str(dest),
            "-c",
            f"user.name={sys.user}",
            "-c",
            f"user.email={sys.user}@{sys.detect_hostname() or 'localhost'}",
            "commit",
            "--quiet",
            "-m",
            message,
        ],
        check=True,
    )


def format_template_next_steps(
    dest: Path,
    cls: str,
    host: str,
    user: str,
    secrets_ready: bool,
    *,
    kind: str = "dendritic",
    upstream: str | None = None,
) -> str:
    lines: list[str] = [""]
    if kind == "private":
        lines.append(f"Scaffolded into {dest}: machine '{host}', built from {upstream}.")
    else:
        lines.append(f"Scaffolded into {dest}, with machine '{host}' and user '{user}'.")
    lines.append("")

    if not secrets_ready:
        lines.append("sops/secrets.yaml is not usable yet, so nothing can be switched:")
        lines.append("activation fails until real, encrypted secrets exist.")
        lines.append("")

    lines.append("Remaining steps:")
    n = 1
    if kind == "private":
        lines.append(f"  {n}. cd {dest} && nix develop")
    else:
        lines.append(f"  {n}. cd {dest} && nix develop && nix flake check")
    n += 1
    if cls == "nixos":
        hw_rel = f"machines/{host}/hardware-configuration.nix" if kind == "private" else f"machines/{cls}/{host}/hardware-configuration.nix"
        lines.append(f"  {n}. nixos-generate-config --show-hardware-config \\")
        lines.append(f"       > {hw_rel}")
        n += 1
    if not secrets_ready:
        if kind == "private":
            lines.append(f"  {n}. put age recipients in sops/.sops.yaml, then sops sops/secrets.yaml")
        else:
            lines.append(f"  {n}. follow docs/sops.md, then set validateSopsFiles = true")
        n += 1
    if cls == "nixos":
        if kind == "private":
            lines.append(f"  {n}. nh os switch .")
            lines.append(f"       or: sudo nixos-rebuild switch --flake .#{host}")
        else:
            lines.append(f"  {n}. sudo nixos-rebuild switch --flake .#{host}")
    else:
        if kind == "private":
            lines.append(f"  {n}. nh darwin switch .")
            lines.append(f"       or: sudo darwin-rebuild switch --flake .#{host}")
        else:
            lines.append(f"  {n}. sudo darwin-rebuild switch --flake .#{host}")
    lines.append("")
    if kind == "private":
        lines.append("nh picks the configuration matching the local hostname; -H names")
        lines.append("another, -n is a dry run, and --target-host deploys to a different machine.")
        lines.append("")
        lines.append("docs/upstream-contract.md covers which secret keys the upstream modules")
        lines.append("demand, and what the single input buys and costs.")
        lines.append("")
    return "\n".join(lines)


def scaffold_template(sys: System, ui: UI, flake_dir: Path, kind: str) -> None:
    cls = "nixos" if sys.os_name == "linux" else "darwin"
    plat = sys.template_platform()
    if not plat:
        raise InstallError(f"no template platform for {sys.os_name} {sys.arch}")

    default_dir = str(sys.home / ("nix-private" if kind == "private" else "nix-config"))
    dest = expand_tilde(ui.prompt_value("New configuration directory", default_dir), sys.home)
    upstream = None
    if kind == "private":
        upstream = ui.prompt_value("Upstream config flake", f"github:{sys.user}/dotfiles")
    user = ui.prompt_value("Primary username", sys.user)
    host = ui.prompt_value("Name for this machine", sys.detect_hostname() or f"my-{cls}")
    require_valid_names(user, host)

    if (dest / "flake.nix").exists():
        raise InstallError(f"{dest} already contains a flake.nix")

    rows = [("Directory", str(dest))]
    if upstream is not None:
        rows.append(("Upstream", upstream))
    rows.extend(
        [
            ("User", user),
            ("Machine", f"{host} ({plat})"),
            ("Template", f"{flake_dir}#{kind}"),
        ]
    )
    ui.print_kv_table("scaffold plan", rows)
    ui.confirm("Scaffold this configuration?")

    ui.step(f"Writing the template into {dest}")
    nix_bin = sys.nix_bin()
    res = sys.run(
        [nix_bin, "flake", "new", "-t", f"{flake_dir}#{kind}", str(dest)],
        capture=True,
    )
    if res.returncode != 0:
        if res.stderr:
            ui.err.write(res.stderr)
        raise InstallError("nix flake new failed")

    ui.step("Renaming the example user and machine")
    if upstream is not None:
        private_rename(dest, upstream)
    rename_user(dest, user, kind)
    rename_machine(dest, cls, host, plat, kind)

    secrets_ready = False
    generated_pw: str | None = None
    ui.println()
    ui.println("Secrets can be bootstrapped now: an age recipient from an ed25519 SSH")
    ui.println("key, a password hash, and an encrypted sops/secrets.yaml.")
    if ui.ask_yes_no("Bootstrap secrets?", default=False):
        secrets_ready, generated_pw = bootstrap_template_secrets(sys, ui, dest, user, host, kind)
        if not secrets_ready:
            ui.warn("secrets bootstrap did not complete; nothing encrypted was written")

    ui.step("Initialising git, since flakes only see tracked files")
    sys.run(["git", "-C", str(dest), "init", "--quiet"], check=True)
    sys.run(["git", "-C", str(dest), "add", "-A"], check=True)
    if kind == "private":
        _git_commit_initial(sys, dest, f"Scaffold {host} from the private template")

    ui.println(
        format_template_next_steps(
            dest, cls, host, user, secrets_ready, kind=kind, upstream=upstream
        )
    )
    if generated_pw:
        ui.err.write(f"  {ui.colors.bold}Generated login password: {generated_pw}{ui.colors.reset}\n")
        ui.err.write("  Record it now. Only the hash is stored, so it cannot be recovered.\n\n")
