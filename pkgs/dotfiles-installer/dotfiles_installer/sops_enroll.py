"""Per-machine key generation, YubiKey SOPS enrollment, and fleet file helpers."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from io import StringIO
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.scalarstring import PlainScalarString

from .system import System
from .ui import UI, InstallError

CLEAN_SOPS_ENV_UNSET = (
    "SOPS_CONFIG",
    "SOPS_AGE_RECIPIENTS",
    "SOPS_AGE_KEY_CMD",
    "SOPS_PGP_FP",
    "SOPS_KMS_ARN",
)


def make_yaml() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def clean_sops_env(base_env: dict[str, str], *, age_key_file: Path | None = None) -> dict[str, str]:
    env = dict(base_env)
    for var in CLEAN_SOPS_ENV_UNSET:
        env.pop(var, None)
    if age_key_file is not None:
        env["SOPS_AGE_KEY_FILE"] = str(age_key_file)
    return env


@dataclass(frozen=True)
class DarwinKeys:
    host_ssh_pub: str
    host_age: str
    user_ssh_pub: str
    user_age: str
    eth_dev: str | None
    eth_mac: str | None
    eth_port: str | None = None


def ensure_local_darwin_keys(sys: System, ui: UI, host: str) -> DarwinKeys:
    """Idempotently generate host SSH, user SSH, and per-workstation user age keys."""
    host_key = sys.etc_dir / "ssh" / "ssh_host_ed25519_key"
    host_pub_path = Path(f"{host_key}.pub")
    user_ssh_key = sys.home / ".ssh" / "id_ed25519"
    user_ssh_pub_path = Path(f"{user_ssh_key}.pub")
    age_dir = sys.home / ".config" / "sops" / "age"
    age_key_file = age_dir / "keys.txt"

    if host_key.is_file() and host_pub_path.is_file():
        ui.info(f"reusing existing SSH host key at {host_key}")
    else:
        sys.sudo_preflight(ui)
        ui.step(f"Generating system SSH host key at {host_key}")
        sys.run_as_root(["mkdir", "-p", str(host_key.parent)])
        sys.run_as_root(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(host_key), "-q"])

    if user_ssh_key.is_file() and user_ssh_pub_path.is_file():
        ui.info(f"reusing existing user SSH key at {user_ssh_key}")
    else:
        ui.step(f"Generating user SSH key at {user_ssh_key}")
        user_ssh_key.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(user_ssh_key.parent, 0o700)
        sys.run(
            [
                "ssh-keygen",
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                f"{sys.user}@{host}",
                "-f",
                str(user_ssh_key),
                "-q",
            ],
            check=True,
        )
        os.chmod(user_ssh_key, 0o600)

    if age_key_file.is_file():
        ui.info(f"reusing existing user age key at {age_key_file}")
    else:
        ui.step(f"Generating per-workstation user age key at {age_key_file}")
        age_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(age_dir, 0o700)
        age_keygen = sys.resolve_cmd("age-keygen")
        if not age_keygen:
            raise InstallError("age-keygen not found on PATH")
        sys.run([age_keygen, "-o", str(age_key_file)], check=True, capture=True)
        os.chmod(age_key_file, 0o600)

    raw_host_pub = host_pub_path.read_text(encoding="utf-8").strip().split()
    if len(raw_host_pub) < 2:
        raise InstallError(f"unexpected host SSH public key format in {host_pub_path}")
    host_ssh_pub = f"{raw_host_pub[0]} {raw_host_pub[1]}"

    ssh_to_age = sys.resolve_cmd("ssh-to-age")
    if not ssh_to_age:
        raise InstallError("ssh-to-age not found on PATH")
    res_host_age = sys.run([ssh_to_age, "-i", str(host_pub_path)], capture=True)
    host_age = res_host_age.stdout.strip()
    if res_host_age.returncode != 0 or not host_age.startswith("age1"):
        raise InstallError(f"could not derive an age recipient from {host_pub_path}")

    user_ssh_pub = user_ssh_pub_path.read_text(encoding="utf-8").strip()

    age_keygen = sys.resolve_cmd("age-keygen")
    if not age_keygen:
        raise InstallError("age-keygen not found on PATH")
    res_user_age = sys.run([age_keygen, "-y", str(age_key_file)], capture=True)
    user_age = res_user_age.stdout.strip().splitlines()[0] if res_user_age.stdout.strip() else ""
    if res_user_age.returncode != 0 or not user_age.startswith("age1"):
        raise InstallError(f"could not derive a public age recipient from {age_key_file}")

    eth = sys.darwin_ethernet_port()
    eth_dev = eth[0] if eth is not None else None
    eth_port = eth[1] if eth is not None else None
    eth_mac = sys.darwin_ethernet_mac(eth_dev) if eth_dev is not None else None
    return DarwinKeys(
        host_ssh_pub=host_ssh_pub,
        host_age=host_age,
        user_ssh_pub=user_ssh_pub,
        user_age=user_age,
        eth_dev=eth_dev,
        eth_mac=eth_mac,
        eth_port=eth_port,
    )


def detect_yubikey_identities(sys: System) -> list[str]:
    """Return AGE-PLUGIN-YUBIKEY-... identity lines for plugged-in YubiKeys."""
    plugin = sys.resolve_cmd("age-plugin-yubikey")
    if not plugin:
        return []
    res = sys.run([plugin, "--identity"], capture=True)
    if res.returncode != 0:
        return []
    return [
        line.strip()
        for line in res.stdout.splitlines()
        if line.strip().startswith("AGE-PLUGIN-YUBIKEY-")
    ]


def write_yubikey_identities(identity_file: Path, identities: list[str]) -> list[str]:
    """Append unique YubiKey identities into identity_file (mode 0600) and return all stored."""
    identity_file.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(identity_file.parent, 0o700)
    existing: list[str] = []
    if identity_file.is_file():
        existing = [
            line.strip()
            for line in identity_file.read_text(encoding="utf-8").splitlines()
            if line.strip().startswith("AGE-PLUGIN-YUBIKEY-")
        ]
    merged = list(existing)
    for ident in identities:
        if ident not in merged:
            merged.append(ident)
    fd = os.open(identity_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        for ident in merged:
            fh.write(f"{ident}\n")
    os.chmod(identity_file, 0o600)
    return merged


def ensure_yubikey_identity_file(sys: System, ui: UI) -> Path | None:
    """Detect plugged-in admin YubiKey(s) and write ~/.config/sops/age/yubikey-identity.txt."""
    identities = detect_yubikey_identities(sys)
    if not identities:
        return None
    yk_file = sys.home / ".config" / "sops" / "age" / "yubikey-identity.txt"
    stored = write_yubikey_identities(yk_file, identities)
    ui.info(f"detected YubiKey age identity ({len(stored)} stored in {yk_file})")

    if ui.have_tty() and not ui.assume_yes:
        if ui.ask_yes_no(
            "Plug in a second backup YubiKey to add to yubikey-identity.txt too?",
            default=False,
            assume_yes_value=False,
        ):
            ui.prompt_value("Swap in backup YubiKey and press Enter", "")
            more = detect_yubikey_identities(sys)
            if more:
                stored = write_yubikey_identities(yk_file, more)
                ui.info(f"yubikey-identity.txt now holds {len(stored)} YubiKey identity(s)")
            else:
                ui.warn("no additional YubiKey identity detected; continuing with the first")
    return yk_file


def sops_file_recipients(sops_file: Path) -> set[str]:
    """Read plaintext age recipient keys from a SOPS-encrypted YAML file."""
    if not sops_file.is_file():
        return set()
    y = make_yaml()
    data = y.load(sops_file.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return set()
    sops_meta = data.get("sops")
    if not isinstance(sops_meta, dict):
        return set()
    age_entries = sops_meta.get("age")
    if not isinstance(age_entries, list):
        return set()
    return {
        str(entry["recipient"]).strip()
        for entry in age_entries
        if isinstance(entry, dict) and entry.get("recipient")
    }


def _find_key_group(keys_list: list, anchor_name: str) -> list | None:
    for entry in keys_list:
        if isinstance(entry, dict):
            for k, v in entry.items():
                anc = getattr(k, "anchor", None)
                if anc is not None and anc.value == anchor_name and isinstance(v, list):
                    return v
    return None


def _append_preserving_tail_comment(seq: list, item: object) -> None:
    """Append to a ruamel CommentedSeq while keeping any trailing section comment at the tail."""
    ca = getattr(seq, "ca", None)
    prev_last = len(seq) - 1
    seq.append(item)
    if ca is not None and prev_last >= 0 and prev_last in ca.items:
        ca.items[len(seq) - 1] = ca.items.pop(prev_last)


def _upsert_anchored_scalar(group: list, anchor_name: str, recipient: str) -> tuple[PlainScalarString, bool]:
    for idx, item in enumerate(group):
        anc = getattr(item, "anchor", None)
        if anc is not None and anc.value == anchor_name:
            if str(item) == recipient:
                return item, False
            val = PlainScalarString(recipient)
            val.yaml_set_anchor(anchor_name, always_dump=True)
            group[idx] = val
            return val, True
    val = PlainScalarString(recipient)
    val.yaml_set_anchor(anchor_name, always_dump=True)
    _append_preserving_tail_comment(group, val)
    return val, True


def _ensure_rule_has_alias(age_list: list, anchor_name: str, scalar: PlainScalarString) -> bool:
    for idx, item in enumerate(age_list):
        anc = getattr(item, "anchor", None)
        if anc is not None and anc.value == anchor_name:
            if str(item) != str(scalar):
                age_list[idx] = scalar
                return True
            return False
    _append_preserving_tail_comment(age_list, scalar)
    return True


def update_personal_sops_yaml(
    sops_yaml: Path,
    *,
    host: str,
    host_age: str,
    user_age: str | None = None,
    desktop_rule_substr: str = "pperanich-desktop",
) -> bool:
    """Idempotently add/update host (&<host>-ssh) and user (&<host>-user) recipients in sops/.sops.yaml.

    Preserves comments, ordering, and YAML anchor/alias names via ruamel.yaml.
    """
    y = make_yaml()
    raw = sops_yaml.read_text(encoding="utf-8")
    data = y.load(raw)
    if not isinstance(data, dict) or "keys" not in data or "creation_rules" not in data:
        raise InstallError(f"unexpected sops config structure in {sops_yaml}")

    changed = False
    hosts_group = _find_key_group(data["keys"], "hosts")
    users_group = _find_key_group(data["keys"], "users")
    if hosts_group is None:
        raise InstallError(f"could not find &hosts key group in {sops_yaml}")

    host_anchor = f"{host}-ssh"
    host_scalar, did_change = _upsert_anchored_scalar(hosts_group, host_anchor, host_age)
    changed = changed or did_change

    # Find or create creation_rule for machines/<host>.yaml
    host_rule_found = False
    for rule in data["creation_rules"]:
        regex = str(rule.get("path_regex", ""))
        if f"machines/{host}" in regex:
            host_rule_found = True
            age_list = rule["key_groups"][0]["age"]
            if _ensure_rule_has_alias(age_list, host_anchor, host_scalar):
                changed = True
            break
    if not host_rule_found:
        raise InstallError(f"no creation_rules entry for machines/{host}.yaml in {sops_yaml}")

    if user_age and users_group is not None:
        # If the local user age key is already an existing user anchor (e.g. pp-ml1's admin key),
        # do not duplicate it under a second anchor.
        already_in_users = any(str(item) == user_age for item in users_group)
        if not already_in_users:
            user_anchor = f"{host}-user"
            user_scalar, u_changed = _upsert_anchored_scalar(users_group, user_anchor, user_age)
            changed = changed or u_changed
            for rule in data["creation_rules"]:
                regex = str(rule.get("path_regex", ""))
                if desktop_rule_substr in regex:
                    age_list = rule["key_groups"][0]["age"]
                    if _ensure_rule_has_alias(age_list, user_anchor, user_scalar):
                        changed = True
                    break

    if changed:
        buf = StringIO()
        y.dump(data, buf)
        out = buf.getvalue()
        # Validate the emitted YAML round-trips cleanly before writing.
        y.load(out)
        sops_yaml.write_text(out, encoding="utf-8")
    return changed


def run_sops_updatekeys(
    sys: System,
    ui: UI,
    flake_dir: Path,
    key_file: Path,
    rel_targets: list[str],
) -> None:
    sops_bin = sys.resolve_cmd("sops")
    if not sops_bin:
        raise InstallError("sops not found on PATH")
    env = clean_sops_env(sys.env, age_key_file=key_file)
    for rel in rel_targets:
        ui.step(f"Re-encrypting {rel} with sops updatekeys (touch YubiKey if prompted)")
        sys.run(
            [sops_bin, "--config", "sops/.sops.yaml", "updatekeys", "-y", rel],
            cwd=flake_dir,
            env=env,
            check=True,
            use_tty=True,
        )


def update_ssh_host_keys(flake_dir: Path, host: str, host_pub: str) -> bool:
    """Idempotently pin host's SSH public key in lib/ssh-host-keys.nix."""
    path = flake_dir / "lib" / "ssh-host-keys.nix"
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    entry_re = re.compile(rf'^(\s*{re.escape(host)}\s*=\s*)"[^"]*";$', re.MULTILINE)
    new_line = f'  {host} = "{host_pub}";'
    if entry_re.search(text):
        updated = entry_re.sub(new_line, text, count=1)
        if updated == text:
            return False
        path.write_text(updated, encoding="utf-8")
        return True

    # Insert alphabetically among existing `<host> = "...";` lines inside `{ ... }`.
    lines = text.splitlines(keepends=True)
    inserted = False
    out: list[str] = []
    for line in lines:
        m = re.match(r'^\s*([A-Za-z0-9._-]+)\s*=\s*"ssh-', line)
        if not inserted and m and host < m.group(1):
            out.append(new_line + "\n")
            inserted = True
        if not inserted and line.strip() == "}":
            out.append(new_line + "\n")
            inserted = True
        out.append(line)
    if not inserted:
        return False
    path.write_text("".join(out), encoding="utf-8")
    return True


def update_lib_default_ssh_keys(
    flake_dir: Path,
    host: str,
    user_pub: str,
    *,
    add_to_deploy: bool = True,
) -> bool:
    """Idempotently add a workstation user SSH key to lib/default.nix (sshKeys + optional deploySshKeys)."""
    path = flake_dir / "lib" / "default.nix"
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    if user_pub in text:
        return False

    var_name = re.sub(r"[^A-Za-z0-9]", "", host) + "Key"
    if re.search(rf"\b{re.escape(var_name)}\s*=", text):
        return False

    # Add `varName = "...";` inside the top `let ... in` block.
    let_match = re.search(r"(^let\n(?:.*?\n)*?)(^in\n)", text, flags=re.MULTILINE)
    if not let_match:
        return False
    text = (
        text[: let_match.start(2)]
        + f'  {var_name} = "{user_pub}";\n'
        + text[let_match.start(2) :]
    )

    # Add `host = varName;` inside `sshKeys = { ... };`.
    ssh_match = re.search(r"(  sshKeys = \{\n(?:.*?\n)*?)(  \};)", text)
    if not ssh_match:
        return False
    if not re.search(rf"^\s*{re.escape(host)}\s*=", ssh_match.group(1), flags=re.MULTILINE):
        text = (
            text[: ssh_match.start(2)]
            + f"    {host} = {var_name};\n"
            + text[ssh_match.start(2) :]
        )

    if add_to_deploy:
        deploy_match = re.search(r"(  deploySshKeys = \[)([^\]]*)(\];)", text)
        if deploy_match and var_name not in deploy_match.group(2):
            inner = deploy_match.group(2).strip()
            new_inner = f" {inner} {var_name} " if inner else f" {var_name} "
            text = (
                text[: deploy_match.start(2)]
                + new_inner
                + text[deploy_match.end(2) :]
            )

    path.write_text(text, encoding="utf-8")
    return True


def next_free_static_ip(router_text: str, preferred: int = 50) -> int:
    used = {int(m) for m in re.findall(r"\bip\s*=\s*(\d+);", router_text)}
    if preferred not in used:
        return preferred
    for cand in range(50, 100):
        if cand not in used:
            return cand
    raise InstallError("no free static LAN IP found in 50..99")


def update_router_dhcp_reservation(
    flake_dir: Path,
    host: str,
    mac: str,
    *,
    preferred_ip: int = 50,
) -> tuple[bool, int | None]:
    """Idempotently add a static Ethernet DHCP reservation under main.reservations in pp-router1."""
    path = flake_dir / "machines" / "pp-router1" / "configuration.nix"
    if not path.is_file():
        return False, None
    text = path.read_text(encoding="utf-8")
    if re.search(rf'hostname\s*=\s*"{re.escape(host)}";', text):
        return False, None

    # Scope to the `main = { ... reservations = [ ... ]; };` block.
    main_res = re.search(
        r"(main\s*=\s*\{.*?reservations\s*=\s*\[\n(?:.*?\n)*?)(\s*\];)",
        text,
        flags=re.DOTALL,
    )
    if not main_res:
        return False, None
    ip = next_free_static_ip(main_res.group(1), preferred=preferred_ip)
    block = (
        "              {\n"
        f'                hostname = "{host}";\n'
        f'                mac = "{mac.lower()}";\n'
        f"                ip = {ip};\n"
        "              }\n"
    )
    updated = text[: main_res.start(2)] + block + text[main_res.start(2) :]
    path.write_text(updated, encoding="utf-8")
    return True, ip


def update_rex_init_lua(flake_dir: Path, host: str) -> bool:
    """Idempotently register ssh://<host>.pp-ts in home/.config/rex/init.lua."""
    path = flake_dir / "home" / ".config" / "rex" / "init.lua"
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    if f'label = "{host}"' in text or f'"{host}"' in text:
        return False
    snippet = (
        "rex.host({\n"
        f'\tlabel = "{host}",\n'
        f'\tendpoints = {{ "ssh://{host}.pp-ts" }},\n'
        "})\n\n"
    )
    bind_pos = text.find('rex.bind(')
    if bind_pos != -1:
        updated = text[:bind_pos] + snippet + text[bind_pos:]
    else:
        updated = text.rstrip() + "\n\n" + snippet
    path.write_text(updated, encoding="utf-8")
    return True


def print_darwin_enrollment_facts(
    ui: UI,
    host: str,
    keys: DarwinKeys,
    *,
    show_next_steps: bool = True,
) -> None:
    ui.println()
    ui.println(
        f"{ui.colors.bold}Darwin enrollment facts for {host}{ui.colors.reset} "
        "(all public — safe to copy to your admin Mac):"
    )
    ui.println()
    ui.println(f"  1. Host SSH pubkey:  {keys.host_ssh_pub}")
    ui.println(f"  2. Host age recip:   {keys.host_age}")
    ui.println(f"  3. User SSH pubkey:  {keys.user_ssh_pub}")
    ui.println(f"  4. User age recip:   {keys.user_age}")
    if keys.eth_mac:
        port_desc = f"{keys.eth_dev}, {keys.eth_port}" if keys.eth_port else str(keys.eth_dev)
        ui.println(f"  5. Ethernet MAC:     {keys.eth_mac} ({port_desc})")
    elif keys.eth_dev:
        ui.println(
            f"  5. Ethernet MAC:     (not detected on {keys.eth_dev} — "
            "check networksetup -listallhardwareports)"
        )
    else:
        ui.println(
            "  5. Ethernet MAC:     (no physical Ethernet interface detected — "
            "check networksetup -listallhardwareports)"
        )
    if show_next_steps:
        ui.println()
        ui.println("Next steps:")
        ui.println(
            "  1. Plug in an admin YubiKey and re-run to self-enroll, OR register these values"
        )
        ui.println(
            "     on your admin Mac (lib/ssh-host-keys.nix, lib/default.nix, pp-router1 DHCP,"
        )
        ui.println("     sops/.sops.yaml + sops updatekeys, GitHub/Gitea) and push.")
        ui.println(
            "  2. Re-run: curl -fsSL https://raw.githubusercontent.com/pperanich/dotfiles/main/bin/install.sh "
            f"| bash -s -- --host {host}"
        )
        ui.println()
