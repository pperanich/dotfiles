"""agent-kit's built-in kit: the user-wide agent rules as checks.

Each check returns the message the agent reads, so it names the fix, not only
the fault. Project kits use the same Kit API from agent_kit.api.
"""

import os
import re
import subprocess
from pathlib import Path

from . import attribution
from .events import Event
from .kit import Kit, Violation, config_dir, resolve_path, show_path, write_targets
from .shell import Command

kit = Kit("agent-kit")


_PYTHON = re.compile(r"^python(\d+(\.\d+)?)?$")
_PIP = re.compile(r"^pip(\d+(\.\d+)?)?$")
_DATE_ADJUST = re.compile(r"^-v[+-]?\d")
_GIT_GLOBAL_VALUE_FLAGS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
_GIT_CONFIG_VALUE_FLAGS = {"--file", "-f", "--blob", "--type", "--default", "--comment", "--value"}
_GIT_CONFIG_READS = {
    "--get",
    "--get-all",
    "--get-regexp",
    "--get-urlmatch",
    "--get-color",
    "--get-colorbool",
    "--list",
    "-l",
}
_GIT_CONFIG_WRITES = {
    "--unset",
    "--unset-all",
    "--add",
    "--replace-all",
    "--rename-section",
    "--remove-section",
    "--edit",
    "-e",
}
_PKILL_SIGNAL = re.compile(r"^-(\d+|[A-Z][A-Z0-9]+)$")
_PKILL_VALUE_FLAGS = "FGPUdgtu"
_FORGE_CLIS = {"gh", "gh-axi"}
_FORGE_FILE_FLAGS = {"-F", "--body-file", "--input"}
_SECRET_READ_IGNORE_CMDS = {
    "ls",
    "stat",
    "test",
    "[",
    "chmod",
    "ssh-keygen",
    "ssh-add",
    "file",
    "wc",
    "dirname",
    "basename",
    "realpath",
    "readlink",
    "echo",
    "printf",
}


def _home() -> Path:
    return Path(os.path.expanduser("~"))


def protected_paths() -> list[Path]:
    home = _home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    names = [
        ".gitconfig",
        ".ssh",
        ".aws",
        ".zshrc",
        ".zshenv",
        ".zprofile",
        ".bashrc",
        ".bash_profile",
        ".profile",
        ".netrc",
        ".npmrc",
        ".pypirc",
    ]
    return [home / n for n in names] + [config / "git", config_dir() / "trusted.json"]


def _protected(word: str, cwd: str) -> Path | None:
    path = resolve_path(word, cwd)
    if path is None:
        return None
    for root in protected_paths():
        if path == root or root in path.parents:
            return path
    return None


# gnu-tools


def _gnu_tools(cmd: Command) -> str | None:
    argv = cmd.argv
    if cmd.name == "sed":
        for i, arg in enumerate(argv[1:-1], 1):
            short_cluster = arg.startswith("-") and not arg.startswith("--") and arg.endswith("i")
            if (short_cluster or arg == "--in-place") and argv[i + 1] == "":
                return "sed here is GNU: write `sed -i 's/a/b/' file`. The BSD form `sed -i ''` makes GNU sed read '' as the script and your expression as a filename, so nothing is edited."
    if cmd.name == "stat":
        for i, arg in enumerate(argv[1:-1], 1):
            if arg == "-f" and "%" in argv[i + 1]:
                return "stat here is GNU: write `stat -c '%y %n' file`. `stat -f FORMAT` is the BSD spelling; GNU reads -f as --file-system."
    if cmd.name == "date":
        for i, arg in enumerate(argv[1:], 1):
            if _DATE_ADJUST.match(arg) or (arg == "-v" and i + 1 < len(argv)) or arg == "-j":
                return "date here is GNU: write `date -d '2 days ago'` or `date -d '2026-01-31' +%s`. `-v` and `-j` are BSD-only flags."
    return None


# uv-python


def _uv_python(cmd: Command) -> str | None:
    base = os.path.basename(cmd.name)
    args = cmd.argv[1:]
    if _PYTHON.match(base) and args not in (["--version"], ["-V"]):
        return "Run Python through uv, never a bare interpreter: `uv run python script.py`, or `uv run --with <pkg> python script.py` for a one-off with packages. Fresh worktrees have no .venv and the system interpreter has no third-party packages."
    if _PIP.match(base) and "install" in args:
        return "Install Python packages through uv: `uv add <pkg>` in a project, or `uv run --with <pkg> ...` for a one-off. Never pip into an interpreter."
    return None


# env-dump

_ENV_DUMP_FIX = (
    "This prints every environment variable, and the environment holds API keys and tokens that would land in the "
    "transcript. For one variable that is not a secret: `printenv NAME`. To test whether one is set: "
    '`[ -n "${NAME+x}" ] && echo set`. For the names without their values: '
    "`uv run python -I -c 'import os; print(*sorted(os.environ), sep=\"\\n\")'`. "
    "`env NAME=value command` still runs a command with a changed environment."
)


def _env_dump(cmd: Command) -> str | None:
    args = cmd.argv[1:]
    asks_about_itself = args in (["--help"], ["--version"])
    if cmd.name == "env":  # shell._unwrap leaves `env` as the command only when it has none to run
        dumps = not asks_about_itself
    elif cmd.name == "printenv":
        dumps = all(a.startswith("-") for a in args) and not asks_about_itself
    elif cmd.name == "export":
        dumps = args in ([], ["-p"])
    else:
        dumps = cmd.name == "set" and not args
    return _ENV_DUMP_FIX if dumps else None


# machine-config


def _git_split(argv: list[str]) -> tuple[list[str], str, list[str]] | None:
    """A git command as (options before the subcommand, subcommand, its arguments)."""
    if not argv or os.path.basename(argv[0]) != "git":
        return None
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        i += 2 if argv[i] in _GIT_GLOBAL_VALUE_FLAGS else 1
    if i >= len(argv):
        return None
    return argv[1:i], argv[i], argv[i + 1 :]


def _git_config_write(argv: list[str], cwd: str) -> str | None:
    parts = _git_split(argv)
    if parts is None or parts[1] != "config":
        return None
    rest = parts[2]
    scope = None
    positionals: list[str] = []
    flags: set[str] = set()
    j = 0
    while j < len(rest):
        arg = rest[j]
        if arg in ("--global", "--system"):
            scope = arg
        elif arg in ("--file", "-f") and j + 1 < len(rest) and _protected(rest[j + 1], cwd):
            scope = arg
        if arg in _GIT_CONFIG_VALUE_FLAGS:
            j += 2
            continue
        if arg.startswith("-"):
            flags.add(arg.split("=", 1)[0])
        else:
            positionals.append(arg)
        j += 1
    if scope is None or flags & _GIT_CONFIG_READS:
        return None
    if positionals and positionals[0] in ("get", "list"):
        return None
    if (
        len(positionals) <= 1
        and not flags & _GIT_CONFIG_WRITES
        and not (positionals and positionals[0] in ("set", "unset", "edit"))
    ):
        return None
    return f"`git config {scope}` writes user-level git config"


_MACHINE_CONFIG_FIX = (
    "Never change user-level config to make a task work. For a git identity pass "
    "`-c user.name=... -c user.email=...` or set GIT_CONFIG_GLOBAL=<tmpfile>. "
    "If the user asked for this change, stop and say so; they can make it or relaunch with AGENT_KIT_ALLOW=machine-config."
)


def _machine_config(event: Event, commands: list[Command]) -> list[str]:
    found: list[str] = []
    for cmd in commands:
        reason = _git_config_write(cmd.argv, event.cwd) if cmd.argv else None
        if reason:
            found.append(reason)
        for target in write_targets(cmd):
            path = _protected(target, event.cwd)
            if path:
                found.append(f"this command writes {show_path(path)}, which is user-level config")
    if event.kind in ("write", "edit"):
        for target in event.paths:
            path = _protected(target, event.cwd)
            if path:
                found.append(f"{show_path(path)} is user-level config")
    return found


# secret-read


def _secret_path(word: str, cwd: str) -> Path | None:
    path = resolve_path(word, cwd)
    if path is None:
        return None
    home = _home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    age_keys = config / "sops" / "age" / "keys.txt"
    if path == age_keys or path == home / ".config" / "sops" / "age" / "keys.txt":
        return path
    if path.parent == home / ".ssh" and path.name.startswith("id_") and not path.name.endswith(".pub"):
        return path
    return None


def _is_sops_decrypt(cmd: Command) -> bool:
    if os.path.basename(cmd.name) != "sops":
        return False
    for arg in _before_dashes(cmd.argv[1:]):
        if arg in ("-d", "--decrypt", "decrypt"):
            return True
        if _short(arg) and "d" in arg[1:]:
            return True
    return False


def _secret_read(event: Event) -> str | None:
    hit: str | None = None
    if event.kind == "read":
        for target in event.paths:
            if p := _secret_path(target, event.cwd):
                hit = f"reading {show_path(p)}"
                break
    elif event.kind == "shell":
        for cmd in event.commands:
            if _is_sops_decrypt(cmd):
                hit = "decrypting SOPS secrets with `sops -d` / `decrypt`"
                break
            for target in cmd.inputs:
                if p := _secret_path(target, event.cwd):
                    hit = f"reading {show_path(p)}"
                    break
            if hit:
                break
            if os.path.basename(cmd.name) in _SECRET_READ_IGNORE_CMDS:
                continue
            for arg in cmd.argv[1:]:
                if arg.startswith("-"):
                    continue
                if p := _secret_path(arg, event.cwd):
                    hit = f"reading {show_path(p)}"
                    break
            if hit:
                break
    if not hit:
        return None
    return (
        f"Blocked {hit}: never read private keyfiles (`~/.config/sops/age/keys.txt`, `~/.ssh/id_*`) "
        "or print decrypted SOPS output. Refer to secrets by name or path. If the task is specifically "
        "about key setup or rotation, stop and ask the user to inspect it or relaunch with "
        "AGENT_KIT_ALLOW=secret-read."
    )


# forge-attribution and forge-em-dash


def _forge_texts(event: Event, commands: list[Command]) -> list[str]:
    texts: list[str] = []
    for cmd in commands:
        base = os.path.basename(cmd.name)
        is_forge = base in _FORGE_CLIS and len(cmd.argv) > 1 and cmd.argv[1] in ("pr", "issue", "api", "release")
        is_commit = base == "git" and "commit" in cmd.argv[1:4]
        if not (is_forge or is_commit):
            continue
        texts.append(event.command)
        argv = cmd.argv
        for i, arg in enumerate(argv[:-1]):
            if arg in _FORGE_FILE_FLAGS or (is_commit and arg in ("-F", "--file")):
                value = argv[i + 1]
                value = value.split("=@", 1)[1] if "=@" in value else value
                path = resolve_path(value, event.cwd)
                if path and path.is_file() and path.stat().st_size < 1_000_000:
                    texts.append(path.read_text(errors="replace"))
    return texts


def _forge_all_texts(event: Event, commands: list[Command]) -> list[str]:
    texts = _forge_texts(event, commands)
    if event.kind == "other" and "github" in event.tool.lower():
        texts += event.strings
    return texts


def _forge_attribution(event: Event, commands: list[Command]) -> str | None:
    for text in _forge_all_texts(event, commands):
        phrase = attribution.find(text)
        if phrase:
            return (
                f"This text announces machine authorship ('{phrase}'). Commits, pull requests, issues and "
                "comments are written as the account owner: the request, the finding, the result. Remove the "
                "attribution line, footer or emoji and send it again."
            )
    return None


def _forge_em_dash(event: Event, commands: list[Command]) -> str | None:
    for text in _forge_all_texts(event, commands):
        if "\u2014" in text:
            return (
                "This commit or forge text contains an em dash (U+2014). Use commas, colons, parentheses, "
                "or separate sentences instead. If an upstream template requires it, relaunch with "
                "AGENT_KIT_ALLOW=forge-em-dash."
            )
    return None


# sleep-loop


def _sleep_loop(commands: list[Command]) -> str | None:
    if any(c.loop for c in commands) and any(c.name == "sleep" for c in commands):
        return (
            "Don't wait with sleep in a loop. Run the long command in the background and wait on its "
            "condition, or bound the poll: `timeout 300 bash -c 'until <condition>; do sleep 2; done'`."
        )
    return None


# pkill-order


def _pkill_order(cmd: Command) -> str | None:
    tool = os.path.basename(cmd.name)
    if tool not in ("pkill", "pgrep"):
        return None
    args = cmd.argv[1:]
    if tool == "pkill" and args and _PKILL_SIGNAL.match(args[0]):
        args = args[1:]
    i = 0
    while i < len(args) and args[i].startswith("-") and args[i] != "-":
        if args[i] == "--":
            return None
        value = next((n for n, letter in enumerate(args[i]) if letter in _PKILL_VALUE_FLAGS), None)
        i += 2 if value == len(args[i]) - 1 else 1  # a value flag at the end of a cluster takes the next word
    late = next((a for a in args[i + 1 :] if a.startswith("-")), None)
    if late is None:
        return None
    return (
        f"Put every option of {tool} before the pattern: `{tool} -u \"$USER\" -f '<pattern>'`. macOS {tool} stops reading "
        f"options at the first pattern, so `{late}` and each word after it become patterns too, and `{tool} -f x -u $USER` "
        "matches every process with the user name in its command line. List the matches with `pgrep -lf` first, or stop "
        "your own process by its pid."
    )


# source-text-test and test-cheat

_TEST_FILE = re.compile(
    r"(^|/)(test_[^/]*\.py|[^/]*_test\.(py|go|rb)|conftest\.py|[^/]*\.(test|spec)\.[cm]?[jt]sx?|[^/]*_spec\.rb|[^/]*Tests?\.swift)$"
    r"|(^|/)(tests?|__tests__|spec)/.*\.(py|[cm]?[jt]sx?|go|rb|rs|swift)$"
)
_GETSOURCE = re.compile(r"\bgetsource(lines)?\(")
_READ_CALL = re.compile(
    r"\.read_text\(|\.read_bytes\(|\.read\(\)|readFileSync\(|readFile\(|Deno\.readTextFile\(|Bun\.file\("
    r"|os\.ReadFile\(|ioutil\.ReadFile\(|File\.read\(|read_to_string\("
)
_SOURCE_LITERAL = re.compile(
    r"""["'][^"'\s]*\.(py|pyi|[cm]?[jt]sx?|go|rs|rb|java|kt|swift|c|cc|cpp|h|hpp|cs|php|lua|sh)["']"""
)
_OUTPUT_HINT = re.compile(r"tmp|fixture|golden|expected|snapshot|testdata", re.I)
_COMMENT = re.compile(r"^\s*(#(?!\[|!)|//|/\*|\*)")
_TEST_CHEAT = re.compile(
    r"@pytest\.mark\.(?:skip|skipif|xfail)\b"
    r"|\bpytest\.(?:skip|xfail)\("
    r"|@unittest\.skip(?:If|Unless)?\b"
    r"|#\[ignore(?:\s*=|\s*\(|\s*\])"
    r"|\b(?:it|test|describe)\.skip\("
    r"|^\s*x(?:it|test|describe)\("
    r"|\bt\.Skipf?\("
    r"|\bXCTSkip\("
)


def is_test_file(path: str) -> bool:
    return bool(_TEST_FILE.search(path.replace("\\", "/")))


def _source_text_line(line: str) -> bool:
    """A line that reads code as text: inspect.getsource, or reading a source file by its path."""
    if _COMMENT.match(line):
        return False
    if _GETSOURCE.search(line):
        return True
    return bool(_READ_CALL.search(line) and _SOURCE_LITERAL.search(line) and not _OUTPUT_HINT.search(line))


def _test_cheat_line(line: str) -> bool:
    """A line that skips, ignores, or xfails a test instead of fixing or asking."""
    return not _COMMENT.match(line) and bool(_TEST_CHEAT.search(line))


def _new_lines(path: str, text: str, cwd: str, whole_file: bool) -> list[str]:
    """Lines this call adds; for a whole-file write, lines the file does not already have."""
    lines = text.splitlines()
    target = resolve_path(path, cwd)
    if whole_file and target and target.is_file():
        existing = set(target.read_text(errors="replace").splitlines())
        lines = [line for line in lines if line not in existing]
    return lines


def _matching_test_lines(event: Event, pred) -> list[str]:
    texts = event.added or {p: event.new_text for p in event.paths}
    if event.kind in ("write", "edit"):
        return [
            ln
            for path, text in texts.items()
            if is_test_file(path)
            for ln in _new_lines(path, text, event.cwd, event.kind == "write")
            if pred(ln)
        ]
    if event.kind == "shell" and any(is_test_file(t) for c in event.commands for t in write_targets(c)):
        return [ln for ln in event.command.splitlines() if pred(ln)]
    return []


def _source_text_test(event: Event) -> str | None:
    found = _matching_test_lines(event, _source_text_line)
    if not found:
        return None
    return (
        f"this test reads code as text instead of running it: `{found[0].strip()[:120]}`. "
        "A test that matches source text fails on a rename and still passes when the behavior breaks. "
        "Call the function, command or endpoint and assert its result. If the file is output of the code "
        "under test (a generator or formatter), write and read it under tmp_path or a fixtures directory. "
        "If the user wants this test anyway, stop and say so; they can relaunch with AGENT_KIT_ALLOW=source-text-test."
    )


def _test_cheat(event: Event) -> str | None:
    found = _matching_test_lines(event, _test_cheat_line)
    if not found:
        return None
    return (
        f"this test skips or disables coverage: `{found[0].strip()[:120]}`. "
        "Never get to green by skipping, ignoring, or xfailing a failing test. Fix the root cause or, "
        "if an existing test contradicts the requirement, tell the user and ask. To allow intentionally, "
        "relaunch with AGENT_KIT_ALLOW=test-cheat."
    )


# hook-bypass

_HOOKS_PATH = re.compile(r"core\.hookspath(=|$)", re.I)
_COMMIT_VALUE_FLAGS = {
    "-m",
    "--message",
    "-F",
    "--file",
    "-C",
    "--reuse-message",
    "-c",
    "--reedit-message",
    "-t",
    "--template",
    "--fixup",
    "--squash",
    "--author",
    "--date",
    "--cleanup",
    "--trailer",
    "--pathspec-from-file",
}


def _before_dashes(args: list[str]) -> list[str]:
    return args[: args.index("--")] if "--" in args else args


def _short(arg: str) -> bool:
    return arg.startswith("-") and not arg.startswith("--")


def _commit_no_verify(args: list[str]) -> bool:
    """--no-verify or its short form -n, which may sit in a cluster such as -anm."""
    value_next = False
    for arg in _before_dashes(args):
        if value_next:
            value_next = False
        elif arg == "--no-verify":
            return True
        elif arg in _COMMIT_VALUE_FLAGS:
            value_next = True
        elif _short(arg):
            for pos, flag in enumerate(arg[1:], 1):
                if flag == "n":
                    return True
                if flag in "mFCctSu":
                    value_next = flag in "mFCct" and pos == len(arg) - 1
                    break
    return False


def _hooks_path_override(options: list[str]) -> bool:
    for i, opt in enumerate(options):
        value = ""
        if opt.startswith("--config-env="):
            value = opt.removeprefix("--config-env=")
        elif opt in ("-c", "--config-env") and i + 1 < len(options):
            value = options[i + 1]
        if _HOOKS_PATH.match(value):
            return True
    return False


def _hook_bypass(cmd: Command) -> str | None:
    parts = _git_split(cmd.argv)
    if parts is None:
        return None
    options, sub, args = parts
    if _hooks_path_override(options):
        how = "core.hooksPath is overridden on the command line"
    elif _commit_no_verify(args) if sub == "commit" else "--no-verify" in _before_dashes(args):
        how = "--no-verify"
    else:
        return None
    return (
        f"This runs git with its hooks switched off ({how}). The hooks carry the user's commit-message and "
        "formatting checks. Run the command without that option and fix what the hook reports. If the hook "
        "itself is broken, stop and say so; the user can fix it or relaunch with AGENT_KIT_ALLOW=hook-bypass."
    )


# commit-identity

_CONFIG_IDENTITY_KEYS = r"^(user\.(name|email)|include(if\..*)?\.path)$"
_IDENT = re.compile(r"^(.*) <([^>]*)>")
_PUSH_VALUE_FLAGS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}


def _git_out(args: list[str], cwd: str | None) -> str | None:
    try:
        result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def _user_identities() -> tuple[set[str], set[str]]:
    """Every user.name and user.email in the user-level git config, the files it includes among them.

    Repos may set a work email locally on purpose, so the test is "one of the user's identities",
    not "the global one".
    """
    home = Path(os.path.expanduser("~"))
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    explicit = os.environ.get("GIT_CONFIG_GLOBAL")
    queue = [Path(explicit)] if explicit else [home / ".gitconfig", xdg / "git" / "config"]
    names: set[str] = set()
    emails: set[str] = set()
    seen: set[Path] = set()
    while queue:
        path = queue.pop()
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        out = _git_out(["config", "--file", str(path), "--get-regexp", _CONFIG_IDENTITY_KEYS], None) or ""
        for line in out.splitlines():
            key, _, value = line.partition(" ")
            if key == "user.name":
                names.add(value)
            elif key == "user.email":
                emails.add(value)
            elif value:
                included = Path(os.path.expanduser(value))
                queue.append(included if included.is_absolute() else path.parent / included)
    return names, emails


def _unknown(idents: list[tuple[str, str]], names: set[str], emails: set[str]) -> list[str]:
    return [
        f"{name} <{email}>"
        for name, email in idents
        if (names and name not in names) or (emails and email not in emails)
    ]


def _commit_idents(options: list[str], args: list[str], cwd: str | None) -> list[tuple[str, str]]:
    """The author and committer this commit would record."""
    idents = []
    for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        out = _git_out([*options, "var", var], cwd)
        if out and (m := _IDENT.match(out.strip())):
            idents.append((m.group(1), m.group(2)))
    for i, arg in enumerate(args):
        value = arg.removeprefix("--author=") if arg.startswith("--author=") else None
        if arg == "--author" and i + 1 < len(args):
            value = args[i + 1]
        if value and (m := _IDENT.match(value + " ")):
            idents.append((m.group(1), m.group(2)))
    return idents


def _push_committers(options: list[str], args: list[str], cwd: str | None) -> list[tuple[str, str]]:
    """The committer of every commit this push would send that no remote-tracking ref holds yet."""
    if {"--delete", "-d"} & set(args):
        return []
    positionals: list[str] = []
    value_next = False
    for arg in _before_dashes(args):
        if value_next:
            value_next = False
        elif arg in _PUSH_VALUE_FLAGS:
            value_next = True
        elif not arg.startswith("-"):
            positionals.append(arg)
    if {"--all", "--branches", "--mirror"} & set(args):
        sources = ["--branches"]
    else:
        sources = [src for spec in positionals[1:] if (src := spec.lstrip("+").split(":")[0])] or ["HEAD"]
    out = _git_out([*options, "log", "--format=%cn%x00%ce", *sources, "--not", "--remotes"], cwd)
    return [tuple(line.split("\0", 1)) for line in (out or "").splitlines() if "\0" in line]


def _commit_identity(commands: list[Command], cwd: str) -> str | None:
    identities: tuple[set[str], set[str]] | None = None
    for cmd in commands:
        if cmd.argv and cmd.argv[0] == "cd" and len(cmd.argv) > 1:
            target = resolve_path(cmd.argv[1], cwd)
            cwd = str(target) if target else cwd
            continue
        parts = _git_split(cmd.argv)
        if parts is None or parts[1] not in ("commit", "push"):
            continue
        options, sub, args = parts
        identities = identities or _user_identities()
        names, emails = identities
        if not names and not emails:
            return None
        run_in = cwd or None
        if sub == "commit":
            if not (_git_out([*options, "remote"], run_in) or "").strip():
                continue
            bad = _unknown(_commit_idents(options, args, run_in), names, emails)
            if bad:
                return (
                    f"This commit would be recorded as `{bad[0]}`, which is none of the user's git identities "
                    f"(names {sorted(names)}, emails {sorted(emails)}). A repo-local `user.name`/`user.email`, "
                    "a `-c user.*` option or `--author` is overriding them. Remove the override "
                    "(`git config --local --unset user.name`, or drop the option) and commit again. If this repo "
                    "should use another identity, stop and ask the user."
                )
        else:
            bad = _unknown(_push_committers(options, args, run_in), names, emails)
            if bad:
                return (
                    f"{len(bad)} outgoing commit(s) carry committer `{bad[0]}`, which is none of the user's git "
                    f"identities (names {sorted(names)}, emails {sorted(emails)}). Do not push them. Fix the "
                    "repo's identity (`git config --local --unset user.name` / `user.email`), rewrite the "
                    "unpushed commits with `git rebase --exec 'git commit --amend --no-edit --reset-author' "
                    "<base>`, then push again. If the identity looks intended, stop and ask the user."
                )
    return None


# destructive-git


def _destructive_git(cmd: Command) -> str | None:
    parts = _git_split(cmd.argv)
    if parts is None:
        return None
    _, sub, args = parts
    opts = _before_dashes(args)
    paths = [a for a in args if not a.startswith("-")]
    reason = None
    if sub == "reset" and "--hard" in opts:
        reason = (
            "`git reset --hard` throws away every uncommitted change in the worktree. To move HEAD and keep "
            "the work, use `git reset --soft <commit>` or plain `git reset <commit>`."
        )
    elif sub == "clean":
        force = any(a == "--force" or (_short(a) and "f" in a) for a in opts)
        dry_run = any(a == "--dry-run" or (_short(a) and "n" in a) for a in opts)
        if force and not dry_run:
            reason = (
                "`git clean -f` deletes untracked files for good. List them with `git clean -n`, then remove "
                "the ones you created by name."
            )
    elif sub == "checkout" and ("." in opts or ("--" in args and args[args.index("--") + 1 :])):
        reason = (
            "`git checkout -- <path>` overwrites the uncommitted changes in those files. Undo your own edit "
            "with the edit tool instead."
        )
    elif sub == "restore":
        staged = any(a == "--staged" or (_short(a) and "S" in a) for a in opts)
        worktree = any(a == "--worktree" or (_short(a) and "W" in a) for a in opts)
        if worktree or not staged:
            reason = (
                "`git restore <path>` overwrites the uncommitted changes in those files. Undo your own edit "
                "with the edit tool instead; `git restore --staged <path>` only unstages."
            )
    elif sub == "push" and any(a == "--force" or (_short(a) and "f" in a) or a.startswith("+") for a in args):
        reason = (
            "A forced push overwrites commits on the remote that you have not seen. Use "
            "`git push --force-with-lease`, and only on a branch you created."
        )
    elif sub == "add":
        stage_all = any(a == "--all" or (_short(a) and "A" in a) for a in opts)
        if (stage_all and not paths) or any(p in (".", "./", ":/") for p in paths):
            reason = (
                "`git add -A` and `git add .` stage every change in the tree, including ones you did not "
                "make. Stage files by name: `git add path/to/file`."
            )
    if reason is None:
        return None
    return (
        reason + " If the user asked for exactly this, stop and say so; they can run it or relaunch with "
        "AGENT_KIT_ALLOW=destructive-git."
    )


@kit.check("gnu-tools")
def gnu_tools(event: Event) -> str | None:
    return next((m for cmd in event.commands if (m := _gnu_tools(cmd))), None)


@kit.check("uv-python")
def uv_python(event: Event) -> str | None:
    return next((m for cmd in event.commands if (m := _uv_python(cmd))), None)


@kit.check("env-dump")
def env_dump(event: Event) -> str | None:
    return next((m for cmd in event.commands if (m := _env_dump(cmd))), None)


@kit.check("machine-config")
def machine_config(event: Event) -> str | None:
    reasons = _machine_config(event, event.commands)
    return "; ".join(dict.fromkeys(reasons)) + ". " + _MACHINE_CONFIG_FIX if reasons else None


@kit.check("secret-read")
def secret_read(event: Event) -> str | None:
    return _secret_read(event)


@kit.check("forge-attribution")
def forge_attribution(event: Event) -> str | None:
    return _forge_attribution(event, event.commands)


@kit.check("forge-em-dash")
def forge_em_dash(event: Event) -> str | None:
    return _forge_em_dash(event, event.commands)


@kit.check("source-text-test")
def source_text_test(event: Event) -> str | None:
    return _source_text_test(event)


@kit.check("test-cheat")
def test_cheat(event: Event) -> str | None:
    return _test_cheat(event)


@kit.check("sleep-loop")
def sleep_loop(event: Event) -> str | None:
    return _sleep_loop(event.commands)


@kit.check("pkill-order")
def pkill_order(event: Event) -> str | None:
    return next((m for cmd in event.commands if (m := _pkill_order(cmd))), None)


@kit.check("hook-bypass")
def hook_bypass(event: Event) -> str | None:
    return next((m for cmd in event.commands if (m := _hook_bypass(cmd))), None)


@kit.check("destructive-git")
def destructive_git(event: Event) -> str | None:
    return next((m for cmd in event.commands if (m := _destructive_git(cmd))), None)


@kit.check("commit-identity")
def commit_identity(event: Event) -> str | None:
    return _commit_identity(event.commands, event.cwd)


def check(event: Event) -> list[Violation]:
    return kit.run(event)
