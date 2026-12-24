"""Turn each harness's pre-tool payload into one event shape."""

import re
import shlex
from dataclasses import dataclass, field
from functools import cached_property

from .shell import Command, simple_commands

_SHELL_TOOLS = {"bash", "shell", "exec_command", "local_shell", "unified_exec", "container.exec", "run_command"}
_READ_TOOLS = {"read", "read_file", "view_file"}
_WRITE_TOOLS = {"write", "create_file", "write_file", "write_to_file"}
_EDIT_TOOLS = {
    "edit",
    "multiedit",
    "str_replace_based_edit_tool",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
}
_PATCH_FILE = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", re.M)


@dataclass
class Event:
    harness: str
    tool: str
    kind: str  # "shell", "read", "write", "edit" or "other"
    cwd: str
    command: str = ""
    paths: list[str] = field(default_factory=list)
    new_text: str = ""
    strings: list[str] = field(default_factory=list)  # every string field, for "other" tools
    added: dict[str, str] = field(default_factory=dict)  # path -> text a write, edit or patch adds there

    @cached_property
    def commands(self) -> list[Command]:
        """The shell command split into simple commands; empty for other tools or an unparseable script."""
        return (simple_commands(self.command) or []) if self.kind == "shell" else []


def _command_text(value) -> str:
    if isinstance(value, list):
        words = [str(w) for w in value]
        if (
            len(words) >= 3
            and words[0].rsplit("/", 1)[-1] in ("bash", "sh", "zsh")
            and words[1] in ("-c", "-lc", "-ic")
        ):
            return words[2]
        return shlex.join(words)
    return value if isinstance(value, str) else ""


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _patch(text: str) -> tuple[list[str], dict[str, str]]:
    """Paths a patch touches, and the lines it adds to each one."""
    paths: list[str] = []
    added: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        match = _PATCH_FILE.match(line)
        if match:
            current = match.group(1).strip()
            paths.append(current)
        elif line.startswith("+") and current is not None:
            added.setdefault(current, []).append(line[1:])
    return paths, {path: "\n".join(lines) for path, lines in added.items()}


def normalize(payload: dict, harness: str) -> Event:
    if harness == "agy":
        tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        tool = str(tool_call.get("name") or payload.get("tool_name") or "")
        raw_input = tool_call.get("args") if "args" in tool_call else payload.get("tool_input")
    else:
        tool = str(payload.get("tool_name") or "")
        raw_input = payload.get("tool_input")
    tool_input = raw_input if isinstance(raw_input, dict) else {}
    cwd = str(payload.get("cwd") or "")
    if not cwd and harness == "agy":
        workspaces = payload.get("workspacePaths")
        if isinstance(workspaces, list) and workspaces:
            cwd = str(workspaces[0] or "")
    event = Event(harness=harness, tool=tool, kind="other", cwd=cwd)
    name = tool.lower()
    patch = next((s for s in _strings(raw_input) if s.lstrip().startswith("*** Begin Patch")), None)

    if patch is not None:
        event.kind = "edit"
        event.paths, event.added = _patch(patch)
        event.new_text = "\n".join(event.added.values())
    elif name in _SHELL_TOOLS:
        event.kind = "shell"
        event.command = _command_text(
            tool_input.get("CommandLine") or tool_input.get("command") or tool_input.get("cmd") or ""
        )
    elif name in _READ_TOOLS:
        event.kind = "read"
        event.paths = [
            str(
                tool_input.get("Path")
                or tool_input.get("AbsolutePath")
                or tool_input.get("file_path")
                or tool_input.get("path")
                or ""
            )
        ]
    elif name in _WRITE_TOOLS:
        event.kind = "write"
        event.paths = [
            str(
                tool_input.get("Path")
                or tool_input.get("TargetFile")
                or tool_input.get("file_path")
                or tool_input.get("path")
                or ""
            )
        ]
        event.new_text = str(
            tool_input.get("Content") or tool_input.get("CodeContent") or tool_input.get("content") or ""
        )
    elif name in _EDIT_TOOLS:
        event.kind = "edit"
        event.paths = [
            str(
                tool_input.get("Path")
                or tool_input.get("TargetFile")
                or tool_input.get("file_path")
                or tool_input.get("path")
                or ""
            )
        ]
        raw_edits = tool_input.get("edits") or tool_input.get("Edits") or tool_input.get("ReplacementChunks")
        edits = raw_edits if isinstance(raw_edits, list) and raw_edits else [tool_input]
        event.new_text = "\n".join(
            str(
                e.get("new_string")
                or e.get("newText")
                or e.get("Replacement")
                or e.get("ReplacementContent")
                or ""
            )
            for e in edits
            if isinstance(e, dict)
        )
    else:
        event.strings = _strings(raw_input)
    event.paths = [p for p in event.paths if p]
    if event.kind in ("write", "edit") and not event.added and len(event.paths) == 1:
        event.added = {event.paths[0]: event.new_text}
    return event
