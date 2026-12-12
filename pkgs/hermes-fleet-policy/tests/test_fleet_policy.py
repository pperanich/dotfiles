"""Unit tests for hermes-fleet-policy prompt inheritance and critic merge gate."""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

_PKG_ROOT = Path(__file__).resolve().parents[1]
if str(_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(_PKG_ROOT))

from fleet_policy.loader import MAX_SECTION_CHARS, render_common_section, render_role_section  # noqa: E402
from fleet_policy.merge_runner import run_merge  # noqa: E402
from fleet_policy.merge_tool import (  # noqa: E402
    handle_gitea_queue_integration_merge,
    is_merge_allowed_for_active_profile,
)


def _load_plugin_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "hermes_fleet_policy_entry",
        _PKG_ROOT / "__init__.py",
        submodule_search_locations=[str(_PKG_ROOT)],
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _write_policies(tmp_path: Path) -> Path:
    pdir = tmp_path / "policies"
    pdir.mkdir()
    (pdir / "all-bots.md").write_text("# Common Rules\nZero em dashes.", encoding="utf-8")
    (pdir / "orchestrator.md").write_text("# Orchestrator Rules\nRebase onto origin/dev.", encoding="utf-8")
    (pdir / "critic-review.md").write_text("# Critic Rules\nRequire RED/GREEN proof.", encoding="utf-8")
    (pdir / "roles.yaml").write_text(
        "\n".join(
            [
                "common_file: all-bots.md",
                "roles:",
                "  orchestrator:",
                "    file: orchestrator.md",
                "    profiles: [default, ferro, feedme, ops]",
                "  critic:",
                "    file: critic-review.md",
                "    profiles: [critic]",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return pdir


def test_role_routing_and_live_reload(tmp_path: Path) -> None:
    pdir = _write_policies(tmp_path)

    assert "Common Rules" in (render_common_section({"profile_name": "personal"}, policies_dir=pdir) or "")
    assert render_role_section({"profile_name": "personal"}, policies_dir=pdir) is None
    assert "Rebase onto origin/dev" in (render_role_section({"profile_name": "ferro"}, policies_dir=pdir) or "")
    assert "RED/GREEN" in (render_role_section({"profile_name": "critic"}, policies_dir=pdir) or "")

    # Editing the single policy file updates the next render with zero reload/restart.
    (pdir / "orchestrator.md").write_text("# Orchestrator Rules\nUpdated live rule.", encoding="utf-8")
    assert "Updated live rule" in (render_role_section({"profile_name": "ferro"}, policies_dir=pdir) or "")


def test_path_traversal_refused_and_budget_enforced(tmp_path: Path) -> None:
    pdir = _write_policies(tmp_path)
    (tmp_path / "secret.md").write_text("TOP SECRET", encoding="utf-8")
    (pdir / "roles.yaml").write_text("common_file: ../secret.md\nroles: {}\n", encoding="utf-8")
    assert render_common_section({"profile_name": "ferro"}, policies_dir=pdir) is None

    (pdir / "roles.yaml").write_text("common_file: huge.md\nroles: {}\n", encoding="utf-8")
    (pdir / "huge.md").write_text("x" * (MAX_SECTION_CHARS + 500), encoding="utf-8")
    out = render_common_section({"profile_name": "ferro"}, policies_dir=pdir)
    assert out is not None and len(out) == MAX_SECTION_CHARS


def test_multiplex_idempotent_registration(tmp_path: Path) -> None:
    pdir = _write_policies(tmp_path)
    mod = _load_plugin_module()
    sections: dict[str, Any] = {}
    tools: list[tuple[str, str]] = []

    class FakeCtx:
        config = {"policies_dir": str(pdir)}

        def register_system_prompt_section(self, section_id: str, fn: Any, **kwargs: Any) -> None:
            if section_id in sections:
                raise ValueError(f"system prompt section {section_id!r} is already registered")
            sections[section_id] = fn

        def register_tool(
            self, *, name: str, toolset: str, schema: Any, handler: Any, check_fn: Any = None
        ) -> None:
            assert callable(check_fn)
            tools.append((name, toolset))

    mod.register(FakeCtx())
    mod.register(FakeCtx())  # Second profile registration must succeed idempotently.

    assert sorted(sections.keys()) == ["fleet-policy.common", "fleet-policy.role"]
    assert sections["fleet-policy.role"]({"profile_name": "ferro"}).startswith("# Orchestrator Rules")
    assert sections["fleet-policy.role"]({"profile_name": "personal"}) == ""
    assert ("gitea_queue_integration_merge", "fleet_merge") in tools


def test_merge_tool_fail_closed_and_argument_validation(tmp_path: Path) -> None:
    # Missing or false allow_integration_merge refuses before calling merge_fn.
    ferro_home = tmp_path / "ferro"
    ferro_home.mkdir()
    (ferro_home / "config.yaml").write_text("plugins:\n  enabled: [fleet-policy]\n", encoding="utf-8")
    assert not is_merge_allowed_for_active_profile(hermes_home=ferro_home)

    called: list[dict[str, Any]] = []

    def fake_merge(
        repo: str,
        pr_number: int,
        head_sha: str,
        *,
        title: str | None = None,
        message: str | None = None,
        allowed_branches: tuple[str, ...] = ("dev",),
    ) -> dict[str, Any]:
        called.append(
            {
                "repo": repo,
                "pr_number": pr_number,
                "head_sha": head_sha,
                "title": title,
                "message": message,
                "allowed_branches": allowed_branches,
            }
        )
        return {"ok": True, "status": "queued_for_ci", "http_status": 201}

    denied = json.loads(
        handle_gitea_queue_integration_merge(
            {"repo": "pperanich/ferro", "pr_number": 2, "head_sha": "41afecf"},
            hermes_home=ferro_home,
            merge_fn=fake_merge,
        )
    )
    assert denied["ok"] is False
    assert called == []

    # Critic profile with allow_integration_merge: true succeeds cleanly.
    critic_home = tmp_path / "critic"
    critic_home.mkdir()
    (critic_home / "config.yaml").write_text(
        "plugins:\n  enabled: [fleet-policy]\n  entries:\n    fleet-policy:\n      settings:\n"
        "        allow_integration_merge: true\n"
        "        allowed_integration_repos: [pperanich/ferro]\n",
        encoding="utf-8",
    )
    assert is_merge_allowed_for_active_profile(hermes_home=critic_home)

    # Disallowed repo rejected before invoking merge_fn.
    bad_repo = json.loads(
        handle_gitea_queue_integration_merge(
            {"repo": "pperanich/dotfiles", "pr_number": 2, "head_sha": "41afecf"},
            hermes_home=critic_home,
            merge_fn=fake_merge,
        )
    )
    assert bad_repo["ok"] is False
    assert called == []

    # Bad SHA rejected before invoking merge_fn.
    bad_sha = json.loads(
        handle_gitea_queue_integration_merge(
            {"repo": "pperanich/ferro", "pr_number": 2, "head_sha": "not-a-sha!"},
            hermes_home=critic_home,
            merge_fn=fake_merge,
        )
    )
    assert bad_sha["ok"] is False
    assert called == []

    # Em dash in title rejected.
    bad_title = json.loads(
        handle_gitea_queue_integration_merge(
            {"repo": "pperanich/ferro", "pr_number": 2, "head_sha": "41afecf", "title": "fix: bad \u2014 dash"},
            hermes_home=critic_home,
            merge_fn=fake_merge,
        )
    )
    assert bad_title["ok"] is False
    assert called == []

    # Valid call invokes merge_fn directly with expected arguments.
    ok_res = json.loads(
        handle_gitea_queue_integration_merge(
            {"repo": "pperanich/ferro", "pr_number": 2, "head_sha": "41afecfe88c76e4bf9a0387c97ae808dbaf92751"},
            hermes_home=critic_home,
            merge_fn=fake_merge,
        )
    )
    assert ok_res["ok"] is True
    assert ok_res["status"] == "queued_for_ci"
    assert called == [
        {
            "repo": "pperanich/ferro",
            "pr_number": 2,
            "head_sha": "41afecfe88c76e4bf9a0387c97ae808dbaf92751",
            "title": None,
            "message": None,
            "allowed_branches": ("dev",),
        }
    ]


def test_merge_runner_guards_and_http_statuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    full_sha = "41afecfe88c76e4bf9a0387c97ae808dbaf92751"
    pr_payload: dict[str, Any] = {
        "number": 2,
        "state": "open",
        "draft": False,
        "base": {"ref": "dev"},
        "head": {"sha": full_sha},
    }
    posts: list[tuple[str, str, dict[str, Any]]] = []
    next_post_code = {"status": 201}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(pr_payload).encode("utf-8"))

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            posts.append((self.path, self.headers.get("Authorization") or "", body))
            code = next_post_code["status"]
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"code": code}).encode("utf-8"))

    tok_file = tmp_path / "gitea-token"
    tok_file.write_text("pat_direct_test\n", encoding="utf-8")

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        host, port = srv.server_address
        monkeypatch.setenv("HERMES_GITEA_URL", f"http://{host}:{port}")
        monkeypatch.setenv("HERMES_GITEA_TOKEN_FILE", str(tok_file))
        monkeypatch.delenv("HERMES_GITEA_TOKEN", raising=False)

        # Open non-draft dev PR matching short SHA queues merge with full head_commit_id.
        r201 = run_merge("pperanich/ferro", 2, "41afecf", title="fix(visuals): clean")
        assert r201["ok"] is True and r201["status"] == "queued_for_ci"
        assert posts[-1][0] == "/api/v1/repos/pperanich/ferro/pulls/2/merge"
        assert posts[-1][1] == "token pat_direct_test"
        assert posts[-1][2]["Do"] == "squash"
        assert posts[-1][2]["head_commit_id"] == full_sha
        assert posts[-1][2]["merge_when_checks_succeed"] is True
        assert posts[-1][2]["delete_branch_after_merge"] is True
        assert posts[-1][2]["force_merge"] is False

        next_post_code["status"] = 200
        r200 = run_merge("pperanich/ferro", 2, full_sha)
        assert r200["ok"] is True and r200["status"] == "merged"

        # Upstream 403 surfaces as rejected.
        next_post_code["status"] = 403
        r403 = run_merge("pperanich/ferro", 2, full_sha)
        assert r403["ok"] is False and r403["status"] == "rejected" and r403["http_status"] == 403

        post_count = len(posts)

        # Target branch main is always rejected before POST /merge, even if listed in allowed_branches.
        pr_payload["base"] = {"ref": "main"}
        rmain = run_merge("pperanich/ferro", 2, full_sha, allowed_branches=("main", "dev"))
        assert rmain["ok"] is False and rmain["status"] == "rejected"
        assert len(posts) == post_count

        # Draft PR is rejected before POST /merge.
        pr_payload["base"] = {"ref": "dev"}
        pr_payload["draft"] = True
        rdraft = run_merge("pperanich/ferro", 2, full_sha)
        assert rdraft["ok"] is False and rdraft["status"] == "rejected"
        assert len(posts) == post_count

        # Closed PR is rejected before POST /merge.
        pr_payload["draft"] = False
        pr_payload["state"] = "closed"
        rclosed = run_merge("pperanich/ferro", 2, full_sha)
        assert rclosed["ok"] is False and rclosed["status"] == "rejected"
        assert len(posts) == post_count

        # Head SHA mismatch is rejected before POST /merge.
        pr_payload["state"] = "open"
        rsha = run_merge("pperanich/ferro", 2, "deadbeef")
        assert rsha["ok"] is False and rsha["status"] == "rejected"
        assert len(posts) == post_count
    finally:
        srv.shutdown()
        srv.server_close()
