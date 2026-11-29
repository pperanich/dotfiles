"""OS detection, command execution, Nix queries, and testable system seams."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .ui import UI, InstallError

VALID_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")

DEFAULT_ETC_CANDIDATES: tuple[str, ...] = (
    "nix/nix.custom.conf",
    "determinate/config.json",
    "bashrc",
    "zshrc",
    "zshenv",
    "zprofile",
)

NIX_INSTALLER_URL_DEFAULT = "https://install.determinate.systems/nix"
HOMEBREW_INSTALLER_URL_DEFAULT = (
    "https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh"
)


def valid_name(name: str) -> bool:
    if not name or name in (".", ".."):
        return False
    return bool(VALID_NAME_RE.match(name))


def require_valid_names(*names: str) -> None:
    for name in names:
        if not valid_name(name):
            raise InstallError(
                f"invalid name: '{name}' (use letters, digits, dot, underscore or hyphen)"
            )


def expand_tilde(raw: str, home: Path) -> Path:
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return home / raw[2:]
    return Path(raw)


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class System:
    """Encapsulates host state and subprocess execution for clean testing."""

    def __init__(
        self,
        *,
        os_name: str | None = None,
        arch: str | None = None,
        home: Path | None = None,
        user: str | None = None,
        etc_dir: Path | None = None,
        rosetta_path: Path | None = None,
        no_default_paths: bool | None = None,
        env: dict[str, str] | None = None,
        euid: int | None = None,
    ) -> None:
        self.env = dict(os.environ if env is None else env)
        raw_os = os_name or platform.system()
        if raw_os.lower().startswith("darwin"):
            self.os_name = "darwin"
        elif raw_os.lower().startswith("linux"):
            self.os_name = "linux"
        else:
            self.os_name = ""
        self.arch = arch or platform.machine()
        self.home = Path(home) if home is not None else Path(self.env.get("HOME", str(Path.home())))
        self.user = user or self.env.get("USER") or os.environ.get("USER") or "root"
        self.etc_dir = Path(
            etc_dir if etc_dir is not None else self.env.get("INSTALL_ETC_DIR", "/etc")
        )
        self.rosetta_path = Path(
            rosetta_path
            if rosetta_path is not None
            else self.env.get("INSTALL_ROSETTA_PATH", "/Library/Apple/usr/share/rosetta/rosetta")
        )
        self.no_default_paths = (
            self.env.get("INSTALL_NO_DEFAULT_PATHS") == "1"
            if no_default_paths is None
            else no_default_paths
        )
        self._euid = os.geteuid() if euid is None else euid
        self.bootstrapped = False

    @property
    def is_root(self) -> bool:
        return self._euid == 0

    @property
    def profile_dirs(self) -> list[Path]:
        if self.no_default_paths:
            return []
        return [
            Path(f"/etc/profiles/per-user/{self.user}/bin"),
            Path("/run/current-system/sw/bin"),
            self.home / ".nix-profile" / "bin",
            Path("/nix/var/nix/profiles/default/bin"),
        ]

    def is_nixos(self) -> bool:
        return (self.etc_dir / "NIXOS").exists()

    def which(self, cmd: str) -> str | None:
        return shutil.which(cmd, path=self.env.get("PATH"))

    def resolve_cmd(self, name: str) -> str | None:
        found = self.which(name)
        if found:
            return found
        for pdir in self.profile_dirs:
            cand = pdir / name
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
        return None

    def resolve_brew(self) -> str | None:
        found = self.which("brew")
        if found:
            return found
        if not self.no_default_paths:
            for cand in (Path("/opt/homebrew/bin/brew"), Path("/usr/local/bin/brew")):
                if cand.is_file() and os.access(cand, os.X_OK):
                    return str(cand)
        return None

    def run(
        self,
        argv: Sequence[str],
        *,
        check: bool = False,
        capture: bool = False,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        input_text: str | None = None,
        use_tty: bool = False,
    ) -> CommandResult:
        run_env = self.env if env is None else env
        tty_file = None
        stdin_arg: object = None
        if input_text is not None:
            stdin_arg = None
        elif use_tty and not sys.stdin.isatty() and os.path.exists("/dev/tty"):
            try:
                tty_file = open("/dev/tty", "rb")
                stdin_arg = tty_file
            except OSError:
                tty_file = None

        try:
            proc = subprocess.run(
                list(argv),
                cwd=str(cwd) if cwd is not None else None,
                env=run_env,
                input=input_text,
                stdin=stdin_arg if input_text is None else None,
                capture_output=capture,
                text=True,
                check=False,
            )
        finally:
            if tty_file is not None:
                tty_file.close()

        res = CommandResult(
            returncode=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
        )
        if check and res.returncode != 0:
            detail = f": {res.stderr.strip()}" if capture and res.stderr.strip() else ""
            raise InstallError(
                f"command failed (exit {res.returncode}): {' '.join(argv)}{detail}"
            )
        return res

    def run_as_root(
        self,
        argv: Sequence[str],
        *,
        check: bool = True,
        capture: bool = False,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        use_tty: bool = True,
        set_home: bool = False,
    ) -> CommandResult:
        if self.is_root:
            cmd = list(argv)
        elif set_home:
            cmd = ["sudo", "-H", *argv]
        else:
            cmd = ["sudo", *argv]
        return self.run(cmd, check=check, capture=capture, env=env, cwd=cwd, use_tty=use_tty)

    def sudo_preflight(self, ui: UI) -> None:
        if self.is_root:
            return
        if not self.which("sudo"):
            raise InstallError("sudo is required to switch the system configuration")
        if self.run(["sudo", "-n", "true"], capture=True).returncode == 0:
            return
        ui.step("Requesting sudo up front so the build is not interrupted")
        self.run(["sudo", "-v"], check=True, use_tty=True)

    def detect_hostname(self) -> str:
        if self.os_name == "darwin" and self.which("scutil"):
            res = self.run(["scutil", "--get", "LocalHostName"], capture=True)
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        if self.which("hostname"):
            res = self.run(["hostname", "-s"], capture=True)
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        return platform.node().split(".")[0]

    def template_platform(self) -> str | None:
        mapping = {
            ("darwin", "arm64"): "aarch64-darwin",
            ("darwin", "x86_64"): "x86_64-darwin",
            ("linux", "x86_64"): "x86_64-linux",
            ("linux", "aarch64"): "aarch64-linux",
            ("linux", "arm64"): "aarch64-linux",
        }
        return mapping.get((self.os_name, self.arch))

    def nix_bin(self) -> str:
        found = self.resolve_cmd("nix")
        if not found:
            raise InstallError("nix was not found on PATH")
        return found

    def nix_version(self) -> str | None:
        nix = self.resolve_cmd("nix")
        if not nix:
            return None
        res = self.run([nix, "--version"], capture=True)
        return res.stdout.strip() if res.returncode == 0 else None

    def nix_can_eval(self) -> bool:
        nix = self.resolve_cmd("nix")
        if not nix:
            return False
        res = self.run([nix, "eval", "--impure", "--expr", "1"], capture=True)
        return res.returncode == 0

    def current_system(self) -> str | None:
        nix = self.resolve_cmd("nix")
        if not nix:
            return None
        res = self.run([nix, "eval", "--raw", "--impure", "--expr", "builtins.currentSystem"], capture=True)
        return res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else None

    def nix_eval_raw(self, flake_ref: str, *, apply: str | None = None) -> str | None:
        nix = self.resolve_cmd("nix")
        if not nix:
            return None
        cmd = [nix, "eval", "--raw", flake_ref]
        if apply is not None:
            cmd.extend(["--apply", apply])
        res = self.run(cmd, capture=True)
        return res.stdout.strip() if res.returncode == 0 else None

    def nix_eval_json(self, flake_ref: str, *, apply: str | None = None) -> object | None:
        nix = self.resolve_cmd("nix")
        if not nix:
            return None
        cmd = [nix, "eval", "--json", flake_ref]
        if apply is not None:
            cmd.extend(["--apply", apply])
        res = self.run(cmd, capture=True)
        if res.returncode != 0 or not res.stdout.strip():
            return None
        try:
            return json.loads(res.stdout)
        except json.JSONDecodeError:
            return None

    def flake_attr_names(self, flake_dir: Path, output: str) -> list[str]:
        val = self.nix_eval_json(f"{flake_dir}#{output}", apply="builtins.attrNames")
        if isinstance(val, list):
            return [str(x) for x in val]
        return []

    def darwin_has_clt(self) -> bool:
        if not self.which("xcode-select"):
            return False
        return self.run(["xcode-select", "-p"], capture=True).returncode == 0

    def darwin_needs_rosetta(self) -> bool:
        return self.os_name == "darwin" and self.arch == "arm64" and not self.rosetta_path.is_file()

    def darwin_etc_conflicts(self, built_system: Path | None = None) -> list[str]:
        conflicts: list[str] = []
        for rel in DEFAULT_ETC_CANDIDATES:
            if built_system is not None and not (built_system / "etc" / rel).exists():
                continue
            target = self.etc_dir / rel
            if target.is_file() and not target.is_symlink():
                conflicts.append(rel)
        return conflicts

    def darwin_ethernet_port(self) -> tuple[str, str] | None:
        """Return (device, hardware_port) for the first enabled physical Ethernet port, skipping Apple virtual adapters."""
        if not self.which("networksetup"):
            return None
        res = self.run(["networksetup", "-listnetworkserviceorder"], capture=True)
        if res.returncode != 0:
            return None
        enabled = False
        for line in res.stdout.splitlines():
            if re.match(r"^\(\d+\) ", line):
                enabled = True
            elif line.startswith("(*) "):
                enabled = False
            elif enabled:
                m = re.match(r"^\(Hardware Port:\s*([^,]+),\s*Device:\s*(en\d+)\)$", line)
                if not m:
                    continue
                port_name = m.group(1).strip()
                dev = m.group(2)
                # Ignore Apple Silicon internal virtual DFU/USB-C adapters ("Ethernet Adapter (en5)").
                if re.match(r"^Ethernet Adapter \(en\d+\)$", port_name):
                    continue
                lowered = port_name.lower()
                if "ethernet" in lowered or re.search(r"\blan\b", lowered):
                    return dev, port_name
        return None

    def darwin_ethernet_device(self) -> str | None:
        port = self.darwin_ethernet_port()
        return port[0] if port is not None else None

    def darwin_ethernet_mac(self, dev: str) -> str | None:
        # Prefer networksetup -listallhardwareports: macOS masks unprivileged ifconfig MACs to 02:00:00:00:00:00.
        if self.which("networksetup"):
            res = self.run(["networksetup", "-listallhardwareports"], capture=True)
            if res.returncode == 0:
                matched_dev = False
                for line in res.stdout.splitlines():
                    stripped = line.strip()
                    if stripped.startswith("Device: "):
                        matched_dev = stripped == f"Device: {dev}"
                    elif matched_dev and stripped.startswith("Ethernet Address: "):
                        mac = stripped.split(":", 1)[1].strip().lower()
                        if re.fullmatch(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", mac) and mac != "02:00:00:00:00:00":
                            return mac
                        matched_dev = False
                    elif not stripped:
                        matched_dev = False
        if not self.which("ifconfig"):
            return None
        res = self.run(["ifconfig", dev], capture=True)
        if res.returncode != 0:
            return None
        for line in res.stdout.splitlines():
            m = re.search(r"\bether\s+([0-9a-fA-F:]{17})\b", line)
            if m and m.group(1).lower() != "02:00:00:00:00:00":
                return m.group(1).lower()
        return None
