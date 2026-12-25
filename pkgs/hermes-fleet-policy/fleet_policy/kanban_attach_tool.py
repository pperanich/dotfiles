"""Path-based Kanban attachment tool for Hermes workers and orchestrators."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

DEFAULT_MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024

_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})
_SENSITIVE_NAME_RE = re.compile(
    r"(?:^\.env(?:\..+)?$|^keys\.txt$|^id_(?:rsa|ed25519|ecdsa|dsa)(?:\.pub)?$"
    r"|\.pem$|\.key$|\.p12$|\.pfx$|^\.netrc$|^auth\.json$)",
    re.IGNORECASE,
)
_SENSITIVE_PATH_PARTS = frozenset({".ssh", ".gnupg", ".aws", "sops"})
_EXTRA_MIME_TYPES: dict[str, str] = {
    ".log": "text/plain",
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".json": "application/json",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".xz": "application/x-xz",
    ".gz": "application/gzip",
    ".tgz": "application/gzip",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

KANBAN_ATTACH_FILE_TOOL_SCHEMA: dict[str, Any] = {
    "name": "kanban_attach_file",
    "description": (
        "Attach an existing local file (verification log, screenshot, archive, or report) "
        "to a Kanban task by path without base64-encoding it into LLM tokens. Enforces worker "
        "task ownership, safe directory confinement, sensitive-file blocking, and the 25 MiB cap."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Absolute or ~-expanded path to the local file to attach.",
            },
            "task_id": {
                "type": "string",
                "description": (
                    "Kanban task ID (optional inside a dispatcher-spawned worker, where it "
                    "defaults to HERMES_KANBAN_TASK)."
                ),
            },
            "board": {
                "type": "string",
                "description": "Optional Kanban board slug (defaults to the active board).",
            },
            "filename": {
                "type": "string",
                "description": "Optional attachment display filename (defaults to the file basename).",
            },
            "content_type": {
                "type": "string",
                "description": "Optional MIME type (auto-detected from filename when omitted).",
            },
        },
        "required": ["file_path"],
    },
}


def is_kanban_attach_allowed() -> bool:
    """Enabled on every profile that loads fleet-policy."""
    return True


def _err(message: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": message, **extra})


def _is_delegated_child(env: Mapping[str, str]) -> bool:
    raw = str(env.get("HERMES_DELEGATED_CHILD_CONTEXT") or "").strip().lower()
    return raw in _TRUTHY_ENV


def _resolve_task_id(raw_task_id: Any, env: Mapping[str, str]) -> tuple[str | None, str | None]:
    if _is_delegated_child(env):
        return None, "kanban_attach_file is unavailable to delegated child contexts"
    env_tid = str(env.get("HERMES_KANBAN_TASK") or "").strip()
    arg_tid = str(raw_task_id or "").strip()
    if env_tid:
        if arg_tid and arg_tid != env_tid:
            return None, (
                f"worker is scoped to task {env_tid}; refusing to attach file to {arg_tid}"
            )
        return env_tid, None
    if not arg_tid:
        return None, "task_id is required when no dispatcher-assigned HERMES_KANBAN_TASK is active"
    return arg_tid, None


def _default_allowed_roots(env: Mapping[str, str]) -> list[Path]:
    home = Path(env.get("HOME") or str(Path.home())).expanduser()
    hermes_home = Path(env.get("HERMES_HOME") or str(home / ".hermes")).expanduser()
    candidates = [
        home / "repos",
        home / "workspace",
        hermes_home / "kanban",
        Path("/tmp"),
        Path("/private/tmp"),
        Path(tempfile.gettempdir()),
    ]
    roots: list[Path] = []
    seen: set[Path] = set()
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)
    return roots


def _is_sensitive_path(path: Path) -> bool:
    if _SENSITIVE_NAME_RE.search(path.name):
        return True
    parts = {p.lower() for p in path.parts}
    if parts & _SENSITIVE_PATH_PARTS:
        return True
    if "tea" in parts and path.name.lower() == "config.yml":
        return True
    return False


def _guess_content_type(filename: str, explicit: Any) -> str | None:
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    suffix = Path(filename).suffix.lower()
    if suffix in _EXTRA_MIME_TYPES:
        return _EXTRA_MIME_TYPES[suffix]
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


def _read_bounded_file(path: Path, max_bytes: int) -> bytes:
    st = path.stat()
    if st.st_size > max_bytes:
        raise ValueError(
            f"attachment exceeds {max_bytes // (1024 * 1024)} MiB limit ({st.st_size} bytes)"
        )
    with path.open("rb") as fh:
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"attachment exceeds {max_bytes // (1024 * 1024)} MiB limit")
    return data


def _default_store_attachment(
    board: str | None,
    task_id: str,
    filename: str,
    data: bytes,
    content_type: str | None,
) -> tuple[int, str | None]:
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    conn = kbc.connect(board=board)
    try:
        task = kb.get_task(conn, task_id)
        if task is None:
            raise LookupError(f"task {task_id} not found")
        att_id = kb.store_attachment_bytes(
            conn,
            task_id,
            filename,
            data,
            content_type=content_type,
            uploaded_by="agent",
            board=board,
        )
        return int(att_id), getattr(task, "workspace_path", None)
    finally:
        conn.close()


def _resolve_task_workspace(board: str | None, task_id: str) -> Path | None:
    try:
        from hermes_cli import kanban_db as kb
        from hermes_cli import kanban_db_connect as kbc

        conn = kbc.connect(board=board)
        try:
            task = kb.get_task(conn, task_id)
            ws = getattr(task, "workspace_path", None) if task is not None else None
            return Path(ws).expanduser().resolve() if ws else None
        finally:
            conn.close()
    except Exception:
        return None


def handle_kanban_attach_file(
    params: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    allowed_roots: Sequence[Path] | None = None,
    max_bytes: int = DEFAULT_MAX_ATTACHMENT_BYTES,
    store_fn: Callable[[str | None, str, str, bytes, str | None], int] | None = None,
) -> str:
    """Validate ownership, path confinement, and size, then store a local file attachment."""
    source_env = os.environ if env is None else env
    tid, tid_err = _resolve_task_id(params.get("task_id"), source_env)
    if tid_err or not tid:
        return _err(tid_err or "invalid task_id")

    raw_path = params.get("file_path")
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        return _err("file_path must be a non-empty local file path")

    board_raw = params.get("board")
    board = str(board_raw).strip() if isinstance(board_raw, str) and board_raw.strip() else None

    try:
        resolved = Path(raw_path.strip()).expanduser().resolve(strict=True)
    except OSError as exc:
        return _err(f"file_path does not exist or is unreadable: {exc}")

    if not resolved.is_file():
        return _err(f"file_path must point to a regular file: {raw_path.strip()}")

    if _is_sensitive_path(resolved):
        return _err(f"refusing to attach sensitive file: {resolved.name}")

    roots = (
        [Path(r).expanduser().resolve() for r in allowed_roots]
        if allowed_roots is not None
        else _default_allowed_roots(source_env)
    )
    if allowed_roots is None and store_fn is None:
        task_ws = _resolve_task_workspace(board, tid)
        if task_ws is not None and task_ws not in roots:
            roots.append(task_ws)

    if not any(resolved.is_relative_to(root) for root in roots):
        return _err(
            "file_path is outside allowed attachment roots (repos, workspace, kanban, or /tmp)"
        )

    raw_filename = params.get("filename")
    if raw_filename is not None:
        if not isinstance(raw_filename, str) or not raw_filename.strip():
            return _err("filename must be a non-empty string when provided")
        clean_name = Path(raw_filename.strip()).name
        if not clean_name or clean_name in {".", ".."} or "/" in raw_filename or "\\" in raw_filename:
            return _err("filename must be a plain basename without directory separators")
    else:
        clean_name = resolved.name

    try:
        effective_max = int(max_bytes)
        if store_fn is None:
            try:
                from hermes_cli import kanban_db as kb

                effective_max = int(getattr(kb, "KANBAN_ATTACHMENT_MAX_BYTES", effective_max))
            except Exception:
                pass
        data = _read_bounded_file(resolved, effective_max)
    except (OSError, ValueError) as exc:
        return _err(str(exc))

    content_type = _guess_content_type(clean_name, params.get("content_type"))

    try:
        if store_fn is not None:
            att_id = int(store_fn(board, tid, clean_name, data, content_type))
        else:
            att_id, _ = _default_store_attachment(board, tid, clean_name, data, content_type)
    except Exception as exc:
        return _err(f"failed to store attachment: {exc}")

    return json.dumps(
        {
            "ok": True,
            "task_id": tid,
            "attachment_id": att_id,
            "filename": clean_name,
            "size": len(data),
            "content_type": content_type,
        }
    )
