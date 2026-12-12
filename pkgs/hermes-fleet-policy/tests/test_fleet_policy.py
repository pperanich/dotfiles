"""Unit tests for hermes-fleet-policy prompt inheritance and critic merge gate."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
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
    spec = importlib.util.spec_from_file_location("hermes_fleet_policy_entry", _PKG_ROOT / "__init__.py", submodule_search_locations=[str(_PKG_ROOT)])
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
        "\n".join([
            "common_file: all-bots.md",
            "roles:",
            "  orchestrator:",
            "    file: orchestrator.md",
            "    profiles: [default, ferro, feedme, ops]",
            "  critic:",
            "    file: critic-review.md",
            "    profiles: [critic]",
        ]) + "\n",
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

        def register_tool(self, *, name: str, toolset: str, schema: Any, handler: Any, check_fn: Any = None) -> None:
            assert callable(check_fn)
            tools.append((name, toolset))

    mod.register(FakeCtx())
    mod.register(FakeCtx())  # Second profile registration must succeed idempotently.

    assert sorted(sections.keys()) == ["fleet-policy.common", "fleet-policy.role"]
    assert sections["fleet-policy.role"]({"profile_name": "ferro"}).startswith("# Orchestrator Rules")
    assert sections["fleet-policy.role"]({"profile_name": "personal"}) == ""
    assert ("gitea_queue_integration_merge", "fleet_merge") in tools


def test_merge_tool_fail_closed_and_argument_validation(tmp_path: Path) -> None:
    # Missing or false allow_integration_merge refuses before calling git-broker.
    ferro_home = tmp_path / "ferro"
    ferro_home.mkdir()
    (ferro_home / "config.yaml").write_text("plugins:\n  enabled: [fleet-policy]\n", encoding="utf-8")
    assert not is_merge_allowed_for_active_profile(hermes_home=ferro_home)

    called: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        called.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"ok": True, "status": "queued_for_ci", "http_status": 201}), stderr="")

    denied = json.loads(
        handle_gitea_queue_integration_merge(
            {"repo": "pperanich/ferro", "pr_number": 2, "head_sha": "41afecf"},
            hermes_home=ferro_home,
            run_fn=fake_run,
        )
    )
    assert denied["ok"] is False
    assert called == []

    # Critic profile with allow_integration_merge: true succeeds cleanly.
    critic_home = tmp_path / "critic"
    critic_home.mkdir()
    (critic_home / "config.yaml").write_text(
        "plugins:\n  enabled: [fleet-policy]\n  entries:\n    fleet-policy:\n      settings:\n        allow_integration_merge: true\n",
        encoding="utf-8",
    )
    assert is_merge_allowed_for_active_profile(hermes_home=critic_home)

    # Bad SHA rejected before spawning git-broker.
    bad_sha = json.loads(
        handle_gitea_queue_integration_merge(
            {"repo": "pperanich/ferro", "pr_number": 2, "head_sha": "not-a-sha!"},
            hermes_home=critic_home,
            run_fn=fake_run,
        )
    )
    assert bad_sha["ok"] is False
    assert called == []

    # Em dash in title rejected.
    bad_title = json.loads(
        handle_gitea_queue_integration_merge(
            {"repo": "pperanich/ferro", "pr_number": 2, "head_sha": "41afecf", "title": "fix: bad \u2014 dash"},
            hermes_home=critic_home,
            run_fn=fake_run,
        )
    )
    assert bad_title["ok"] is False
    assert called == []

    # Valid call invokes git-broker exec with pull_requests:write and exact args.
    ok_res = json.loads(
        handle_gitea_queue_integration_merge(
            {"repo": "pperanich/ferro", "pr_number": 2, "head_sha": "41afecfe88c76e4bf9a0387c97ae808dbaf92751"},
            hermes_home=critic_home,
            run_fn=fake_run,
        )
    )
    assert ok_res["ok"] is True
    assert ok_res["status"] == "queued_for_ci"
    assert len(called) == 1
    assert called[0][:9] == ["git-broker", "exec", "--forge", "gitea", "--repo", "pperanich/ferro", "--perm", "pull_requests:write", "--ttl"]


def test_merge_runner_http_200_201_and_403(monkeypatch: pytest.MonkeyPatch) -> None:
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    seen: list[tuple[str, str, dict[str, Any]]] = []
    next_code = {"status": 201}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            seen.append((self.path, self.headers.get("Authorization") or "", body))
            code = next_code["status"]
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"code": code}).encode("utf-8"))

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        host, port = srv.server_address
        monkeypatch.setenv("GIT_BROKER_GITEA_PROXY_URL", f"http://{host}:{port}")
        monkeypatch.setenv("GIT_BROKER_TOKEN", "gtb_test_tok")
        monkeypatch.delenv("GIT_BROKER_TLS_CA", raising=False)
        monkeypatch.delenv("GIT_BROKER_TLS_CERT", raising=False)
        monkeypatch.delenv("GIT_BROKER_TLS_KEY", raising=False)

        r201 = run_merge("pperanich/ferro", 2, "41afecf", title="fix(visuals): clean")
        assert r201["ok"] is True and r201["status"] == "queued_for_ci"
        assert seen[-1][0] == "/api/v1/repos/pperanich/ferro/pulls/2/merge"
        assert seen[-1][1] == "token gtb_test_tok"
        assert seen[-1][2]["Do"] == "squash"
        assert seen[-1][2]["merge_when_checks_succeed"] is True
        assert seen[-1][2]["delete_branch_after_merge"] is True
        assert seen[-1][2]["force_merge"] is False

        next_code["status"] = 200
        r200 = run_merge("pperanich/ferro", 2, "41afecf")
        assert r200["ok"] is True and r200["status"] == "merged"

        next_code["status"] = 403
        r403 = run_merge("pperanich/dotfiles", 1, "41afecf")
        assert r403["ok"] is False and r403["status"] == "rejected" and r403["http_status"] == 403
    finally:
        srv.shutdown()
        srv.server_close()
