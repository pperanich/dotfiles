"""Unit tests for hermes-fleet-policy prompt inheritance and critic merge gate."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

_PKG_ROOT = Path(__file__).resolve().parents[1]
if str(_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(_PKG_ROOT))

from fleet_policy.kanban_attach_tool import (  # noqa: E402
    handle_kanban_attach_file,
)
from fleet_policy.kanban_contract_guard import (  # noqa: E402
    guard_kanban_create_contract,
    is_gitea_completion_contract,
)
from fleet_policy.kanban_promote_tool import (  # noqa: E402
    check_promotion_eligibility,
    handle_kanban_promote_triage,
    is_triage_promote_allowed_for_active_profile,
)
from fleet_policy.loader import (  # noqa: E402
    MAX_SECTION_CHARS,
    PolicyBudgetError,
    main as loader_main,
    render_common_section,
    render_role_section,
    validate_policies_dir,
)
from fleet_policy.merge_runner import (  # noqa: E402
    compare_commits,
    filter_lockfile_diffs,
    get_file_at_ref,
    get_pr_file_diff,
    inspect_ci_jobs,
    inspect_pr,
    run_merge,
    submit_pr_review,
)
from fleet_policy.merge_tool import (  # noqa: E402
    handle_gitea_compare_commits,
    handle_gitea_get_file_at_ref,
    handle_gitea_get_pr_file_diff,
    handle_gitea_inspect_ci_jobs,
    handle_gitea_inspect_pr,
    handle_gitea_queue_integration_merge,
    handle_gitea_submit_pr_review,
    is_gitea_read_allowed_for_active_profile,
    is_merge_allowed_for_active_profile,
    is_submit_review_allowed_for_active_profile,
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
    pdir.mkdir(parents=True)
    (pdir / "all-bots.md").write_text("# Common Rules\nZero em dashes.", encoding="utf-8")
    (pdir / "orchestrator.md").write_text("# Orchestrator Rules\nRebase onto origin/main.", encoding="utf-8")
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
    assert "Rebase onto origin/main" in (
        render_role_section({"profile_name": "ferro"}, policies_dir=pdir) or ""
    )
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
    assert out is not None and len(out) <= MAX_SECTION_CHARS
    assert "[POLICY TRUNCATED: huge.md" in out

    with pytest.raises(PolicyBudgetError, match="huge.md"):
        validate_policies_dir(pdir)
    assert loader_main(["--check", str(pdir)]) == 1

    # Valid manifest passes both validate_policies_dir and CLI --check.
    good_dir = _write_policies(tmp_path / "good")
    checked = validate_policies_dir(good_dir)
    assert [c["file"] for c in checked] == ["all-bots.md", "orchestrator.md", "critic-review.md"]
    assert loader_main(["--check", str(good_dir)]) == 0


def test_red_main_circuit_breaker_banner(tmp_path: Path) -> None:
    pdir = _write_policies(tmp_path)
    health_path = tmp_path / "gitea-main-health.json"
    health_path.write_text(
        json.dumps(
            {
                "repos": {
                    "pperanich/passage": {
                        "state": "red",
                        "sha": "8377211c53708820",
                        "run_url": "https://gitea.example/pperanich/passage/actions/runs/1444",
                    },
                    "pperanich/ferro": {"state": "green", "sha": "a14c3689"},
                }
            }
        ),
        encoding="utf-8",
    )
    (pdir / "roles.yaml").write_text(
        "common_file: all-bots.md\nroles:\n  orchestrator:\n    file: orchestrator.md\n"
        "    profiles: [ferro, passage]\n",
        encoding="utf-8",
    )
    passage_role = render_role_section(
        {"profile_name": "passage"}, policies_dir=pdir, health_path=health_path
    )
    assert passage_role is not None
    assert "[RED MAIN CIRCUIT BREAKER]" in passage_role
    assert "8377211" in passage_role

    ferro_role = render_role_section({"profile_name": "ferro"}, policies_dir=pdir, health_path=health_path)
    assert ferro_role is not None
    assert "[RED MAIN CIRCUIT BREAKER]" not in ferro_role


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
    assert ("gitea_inspect_pr", "fleet_gitea_read") in tools
    assert ("gitea_get_pr_file_diff", "fleet_gitea_read") in tools
    assert ("gitea_compare_commits", "fleet_gitea_read") in tools
    assert ("gitea_get_file_at_ref", "fleet_gitea_read") in tools
    assert ("gitea_inspect_ci_jobs", "fleet_gitea_read") in tools
    assert ("gitea_queue_integration_merge", "fleet_merge") in tools
    assert ("gitea_submit_pr_review", "fleet_merge") in tools
    assert ("kanban_attach_file", "fleet_kanban_attach") in tools
    assert ("kanban_promote_triage", "fleet_kanban_promote") in tools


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
        allowed_branches: tuple[str, ...] = ("main",),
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

    # Missing allowed_integration_repos fails closed even when allow_integration_merge is true.
    bare_critic_home = tmp_path / "bare-critic"
    bare_critic_home.mkdir()
    (bare_critic_home / "config.yaml").write_text(
        "plugins:\n  enabled: [fleet-policy]\n  entries:\n    fleet-policy:\n      settings:\n"
        "        allow_integration_merge: true\n",
        encoding="utf-8",
    )
    no_allowlist = json.loads(
        handle_gitea_queue_integration_merge(
            {"repo": "pperanich/ferro", "pr_number": 2, "head_sha": "41afecf"},
            hermes_home=bare_critic_home,
            merge_fn=fake_merge,
        )
    )
    assert no_allowlist["ok"] is False
    assert called == []

    # Critic profile with explicit allowlist succeeds for allowlisted repos and still blocks dotfiles.
    critic_home = tmp_path / "critic"
    critic_home.mkdir()
    (critic_home / "config.yaml").write_text(
        "plugins:\n  enabled: [fleet-policy]\n  entries:\n    fleet-policy:\n      settings:\n"
        "        allow_integration_merge: true\n"
        "        allowed_integration_branches: [main]\n"
        "        allowed_integration_repos: [pperanich/ferro, pperanich/dotfiles]\n",
        encoding="utf-8",
    )
    assert is_merge_allowed_for_active_profile(hermes_home=critic_home)

    # Hard-denied dotfiles is rejected even if misconfigured into allowed_integration_repos.
    bad_repo = json.loads(
        handle_gitea_queue_integration_merge(
            {"repo": "pperanich/dotfiles", "pr_number": 2, "head_sha": "41afecf"},
            hermes_home=critic_home,
            merge_fn=fake_merge,
        )
    )
    assert bad_repo["ok"] is False
    assert called == []

    # Non-allowlisted repo is rejected before invoking merge_fn.
    unlisted_repo = json.loads(
        handle_gitea_queue_integration_merge(
            {"repo": "pperanich/hermes-wiki", "pr_number": 2, "head_sha": "41afecf"},
            hermes_home=critic_home,
            merge_fn=fake_merge,
        )
    )
    assert unlisted_repo["ok"] is False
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
            {
                "repo": "pperanich/ferro",
                "pr_number": 2,
                "head_sha": "41afecf",
                "title": "fix: bad \u2014 dash",
            },
            hermes_home=critic_home,
            merge_fn=fake_merge,
        )
    )
    assert bad_title["ok"] is False
    assert called == []

    # Valid call invokes merge_fn directly with expected arguments.
    ok_res = json.loads(
        handle_gitea_queue_integration_merge(
            {
                "repo": "pperanich/ferro",
                "pr_number": 2,
                "head_sha": "41afecfe88c76e4bf9a0387c97ae808dbaf92751",
            },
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
            "allowed_branches": ("main",),
        }
    ]

    # Read-only gitea_inspect_pr fails closed for non-critic profiles and allows dotfiles inspection for critic.
    denied_inspect = json.loads(
        handle_gitea_inspect_pr({"repo": "pperanich/dotfiles", "pr_number": 2}, hermes_home=ferro_home)
    )
    assert denied_inspect["ok"] is False

    inspected: list[tuple[str, int, int]] = []
    ok_inspect = json.loads(
        handle_gitea_inspect_pr(
            {"repo": "pperanich/dotfiles", "pr_number": 5, "max_diff_chars": 4000},
            hermes_home=critic_home,
            inspect_fn=lambda r, n, *, max_diff_chars: inspected.append((r, n, max_diff_chars))
            or {"ok": True, "repo": r},
        )
    )
    assert ok_inspect["ok"] is True
    assert inspected == [("pperanich/dotfiles", 5, 4000)]

    # Ops profile with allow_gitea_read: true can use all 4 read tools but cannot queue merges.
    ops_home = tmp_path / "ops"
    ops_home.mkdir()
    (ops_home / "config.yaml").write_text(
        "plugins:\n  enabled: [fleet-policy]\n  entries:\n    fleet-policy:\n      settings:\n"
        "        allow_gitea_read: true\n",
        encoding="utf-8",
    )
    assert is_gitea_read_allowed_for_active_profile(hermes_home=ops_home)
    assert not is_merge_allowed_for_active_profile(hermes_home=ops_home)
    assert (
        json.loads(
            handle_gitea_queue_integration_merge(
                {"repo": "pperanich/ferro", "pr_number": 2, "head_sha": "41afecf"},
                hermes_home=ops_home,
                merge_fn=fake_merge,
            )
        )["ok"]
        is False
    )
    assert (
        json.loads(
            handle_gitea_inspect_pr(
                {"repo": "pperanich/ferro", "pr_number": 2},
                hermes_home=ops_home,
                inspect_fn=lambda r, n, *, max_diff_chars: {"ok": True, "repo": r, "pr": n},
            )
        )["ok"]
        is True
    )
    assert (
        json.loads(
            handle_gitea_get_pr_file_diff(
                {
                    "repo": "pperanich/ferro",
                    "pr_number": 2,
                    "filename": "src/main.rs",
                    "offset": 0,
                    "limit": 512,
                },
                hermes_home=ops_home,
                file_diff_fn=lambda r, n, f, *, offset, limit: {
                    "ok": True,
                    "filename": f,
                    "offset": offset,
                    "limit": limit,
                },
            )
        )["ok"]
        is True
    )
    assert (
        json.loads(
            handle_gitea_get_file_at_ref(
                {
                    "repo": "pperanich/ferro",
                    "ref": "main",
                    "path": "src/lib.rs",
                    "start_line": 1,
                    "end_line": 10,
                },
                hermes_home=ops_home,
                file_fn=lambda r, ref, p, *, start_line, end_line: {"ok": True, "path": p},
            )
        )["ok"]
        is True
    )
    assert (
        json.loads(
            handle_gitea_inspect_ci_jobs(
                {"repo": "pperanich/ferro", "run_id": 123, "include_failed_log_tail": True},
                hermes_home=ops_home,
                ci_jobs_fn=lambda r, **kw: {"ok": True, "run_id": kw["run_id"]},
            )
        )["ok"]
        is True
    )
    # Validation rejections before calling runner.
    assert (
        json.loads(handle_gitea_inspect_ci_jobs({"repo": "pperanich/ferro"}, hermes_home=ops_home))["ok"]
        is False
    )
    assert (
        json.loads(
            handle_gitea_get_file_at_ref(
                {"repo": "pperanich/ferro", "ref": "main", "path": "a.rs", "start_line": 10, "end_line": 2},
                hermes_home=ops_home,
            )
        )["ok"]
        is False
    )


def test_merge_runner_guards_and_http_statuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    full_sha = "41afecfe88c76e4bf9a0387c97ae808dbaf92751"
    pr_payload: dict[str, Any] = {
        "number": 2,
        "title": "fix(visuals): clean",
        "body": "Verified live.",
        "state": "open",
        "draft": False,
        "merged": False,
        "mergeable": True,
        "user": {"login": "hermes-bot"},
        "base": {"ref": "main", "sha": "1111111111111111111111111111111111111111"},
        "head": {"ref": "fix/clean", "sha": full_sha},
        "html_url": "https://gitea.example/pperanich/ferro/pulls/2",
    }
    branch_head = {"id": "2222222222222222222222222222222222222222"}
    status_payload: dict[str, Any] = {
        "state": "success",
        "statuses": [
            {
                "context": "Spec & Rust Conformance / conformance (pull_request)",
                "status": "success",
                "description": "ok",
            }
        ],
    }
    posts: list[tuple[str, str, dict[str, Any]]] = []
    next_post_code = {"status": 201}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            pass

        def do_GET(self) -> None:
            if self.path.endswith(".diff"):
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"diff --git a/a.rs b/a.rs\n+fn ok() {}\n")
                return
            if "/files" in self.path:
                payload: Any = [{"filename": "a.rs", "status": "modified", "additions": 1, "deletions": 0}]
            elif self.path.endswith("/status"):
                payload = status_payload
            elif "/branches/" in self.path:
                payload = {"name": "main", "commit": branch_head}
            else:
                payload = pr_payload
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode("utf-8"))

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

        # Read-only inspect_pr returns metadata, base drift, status_counts, files, bounded diff, and CI status.
        insp = inspect_pr("pperanich/ferro", 2)
        assert insp["ok"] is True
        assert insp["base_branch"] == "main"
        assert insp["base_sha"] == "1111111111111111111111111111111111111111"
        assert insp["base_head_sha"] == "2222222222222222222222222222222222222222"
        assert insp["behind_base"] is True
        assert insp["status_counts"] == {"success": 1, "pending": 0, "failure": 0, "skipped": 0, "other": 0}
        assert insp["head_branch"] == "fix/clean"
        assert insp["head_sha"] == full_sha
        assert insp["ci_state"] == "success"
        assert insp["files"][0]["filename"] == "a.rs"
        assert "+fn ok()" in insp["diff"]

        # Open non-draft main PR matching short SHA queues merge with full head_commit_id and kanban_marker.
        r201 = run_merge("pperanich/ferro", 2, "41afecf", title="fix(visuals): clean")
        assert r201["ok"] is True and r201["status"] == "queued_for_ci"
        assert r201["base_branch"] == "main"
        assert f"repo=pperanich/ferro pr=2 sha={full_sha}" in r201["kanban_marker"]
        assert "kanban_schedule" in r201["next_action"]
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
        assert "kanban_marker" not in r200

        # Legitimate path-filtered skips (feed-me style) are accepted when gate check passes.
        status_payload["statuses"] = [
            {"context": "CI / iOS tests (pull_request)", "status": "skipped", "description": "Skipped"},
            {"context": "CI / Presubmit (pull_request)", "status": "success", "description": "ok"},
        ]
        r_partial = run_merge(
            "pperanich/feed-me",
            2,
            full_sha,
            required_status_contexts=("CI / Presubmit (pull_request)",),
        )
        assert r_partial["ok"] is True and r_partial["status"] == "merged"

        # Upstream 403 surfaces as rejected.
        next_post_code["status"] = 403
        r403 = run_merge("pperanich/ferro", 2, full_sha)
        assert r403["ok"] is False and r403["status"] == "rejected" and r403["http_status"] == 403

        post_count = len(posts)

        # Unmergeable PR is rejected before POST /merge.
        pr_payload["mergeable"] = False
        r_unm = run_merge("pperanich/ferro", 2, full_sha)
        assert r_unm["ok"] is False and "not mergeable" in r_unm["error"]
        assert len(posts) == post_count
        pr_payload["mergeable"] = True

        # Red CI state is rejected before POST /merge.
        status_payload["state"] = "failure"
        r_red = run_merge("pperanich/ferro", 2, full_sha)
        assert r_red["ok"] is False and "failure" in r_red["error"]
        assert len(posts) == post_count

        # All-skipped CI (zero passed, zero pending) is rejected before POST /merge.
        status_payload["state"] = "success"
        status_payload["statuses"] = [
            {"context": "CI / job1 (pull_request)", "status": "skipped", "description": "Skipped"},
            {"context": "CI / job2 (pull_request)", "status": "skipped", "description": "Skipped"},
        ]
        r_all_skip = run_merge("pperanich/ferro", 2, full_sha)
        assert r_all_skip["ok"] is False and "all completed CI checks skipped" in r_all_skip["error"]
        assert len(posts) == post_count

        # Skipped required check is rejected even when another check passed.
        status_payload["statuses"] = [
            {"context": "CI / Classify (pull_request)", "status": "success", "description": "ok"},
            {"context": "CI / Presubmit (pull_request)", "status": "skipped", "description": "Skipped"},
        ]
        r_req_skip = run_merge(
            "pperanich/feed-me",
            2,
            full_sha,
            required_status_contexts=("CI / Presubmit (pull_request)",),
        )
        assert r_req_skip["ok"] is False and "Presubmit" in r_req_skip["error"]
        assert len(posts) == post_count

        # Restore healthy status for remaining guard checks.
        status_payload["statuses"] = [
            {
                "context": "Spec & Rust Conformance / conformance (pull_request)",
                "status": "success",
                "description": "ok",
            }
        ]

        # Hard-denied pperanich/dotfiles is always rejected before POST /merge.
        rdot = run_merge("pperanich/dotfiles", 2, full_sha, allowed_branches=("main",))
        assert rdot["ok"] is False and rdot["status"] == "rejected"
        assert len(posts) == post_count

        # Disallowed base branch is rejected before POST /merge.
        pr_payload["base"] = {"ref": "release"}
        rrel = run_merge("pperanich/ferro", 2, full_sha, allowed_branches=("main",))
        assert rrel["ok"] is False and rrel["status"] == "rejected"
        assert len(posts) == post_count

        # Draft PR is rejected before POST /merge.
        pr_payload["base"] = {"ref": "main"}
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


def test_read_only_gitea_tools_lockfiles_pagination_secrets_and_ci_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    multi_diff = (
        "diff --git a/Cargo.lock b/Cargo.lock\n"
        "index 111..222 100644\n"
        "--- a/Cargo.lock\n"
        "+++ b/Cargo.lock\n"
        "@@ -1 +1 @@\n"
        "-old\n+new\n"
        "diff --git a/src/app.rs b/src/app.rs\n"
        "index 333..444 100644\n"
        "--- a/src/app.rs\n"
        "+++ b/src/app.rs\n"
        "@@ -1 +1 @@\n" + ("+let line = 1;\n" * 40)
    )
    filtered, omitted = filter_lockfile_diffs(multi_diff)
    assert omitted == ["Cargo.lock"]
    assert "src/app.rs" in filtered
    assert "Cargo.lock" not in filtered

    secret_token = "pat_super_secret_987654"
    sample_lines = "\n".join(f"line-{i}" for i in range(1, 21))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            pass

        def do_GET(self) -> None:
            if self.path.endswith(".diff"):
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(multi_diff.encode("utf-8"))
                return
            if "/pulls/9/files" in self.path:
                payload: Any = (
                    [
                        {"filename": "Cargo.lock", "status": "modified", "additions": 1, "deletions": 1},
                        {"filename": "src/app.rs", "status": "modified", "additions": 40, "deletions": 0},
                    ]
                    if "page=1" in self.path
                    else []
                )
            elif self.path.endswith("/pulls/9"):
                payload = {
                    "number": 9,
                    "title": "feat: big PR",
                    "state": "open",
                    "draft": False,
                    "merged": False,
                    "mergeable": True,
                    "user": {"login": "pperanich"},
                    "base": {"ref": "main", "sha": "1111111"},
                    "head": {"ref": "feat/big", "sha": "aaaa1111bbbb2222"},
                }
            elif "/raw/src/app.rs" in self.path:
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(sample_lines.encode("utf-8"))
                return
            elif "/raw/bin.wasm" in self.path:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                self.wfile.write(b"\x00asm\x01\x00\x00\x00")
                return
            elif "/actions/runs?" in self.path:
                payload = {
                    "workflow_runs": [
                        {
                            "id": 77,
                            "name": "CI",
                            "status": "completed",
                            "conclusion": "failure",
                            "head_sha": "aaaa1111bbbb2222",
                            "html_url": "https://gitea.example/runs/77",
                        }
                    ]
                }
            elif self.path.endswith("/actions/runs/77/jobs"):
                payload = {
                    "jobs": [
                        {
                            "id": 501,
                            "name": "test",
                            "status": "completed",
                            "conclusion": "failure",
                            "steps": [{"name": "pytest", "status": "completed", "conclusion": "failure"}],
                        }
                    ]
                }
            elif self.path.endswith("/actions/jobs/501/logs"):
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                log = f"\x1b[31mFAIL\x1b[0m Authorization: Bearer {secret_token} token {secret_token} ghp_abcdef123456\n"
                self.wfile.write(log.encode("utf-8"))
                return
            elif self.path.endswith("/status"):
                payload = {"state": "failure", "statuses": []}
            elif "/branches/" in self.path:
                payload = {"name": "main", "commit": {"id": "1111111"}}
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode("utf-8"))

    tok_file = tmp_path / "gitea-token"
    tok_file.write_text(secret_token, encoding="utf-8")
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        host, port = srv.server_address
        monkeypatch.setenv("HERMES_GITEA_URL", f"http://{host}:{port}")
        monkeypatch.setenv("HERMES_GITEA_TOKEN_FILE", str(tok_file))

        # inspect_pr strips Cargo.lock from diff but keeps it in files + omitted_lockfiles.
        insp = inspect_pr("pperanich/ferro", 9)
        assert insp["ok"] is True
        assert insp["omitted_lockfiles"] == ["Cargo.lock"]
        assert insp["files_total"] == 2
        assert [f["filename"] for f in insp["files"]] == ["Cargo.lock", "src/app.rs"]
        assert "Cargo.lock" not in insp["diff"]
        assert "src/app.rs" in insp["diff"]

        # get_pr_file_diff paginates cleanly and rejects traversal.
        p1 = get_pr_file_diff("pperanich/ferro", 9, "src/app.rs", offset=0, limit=256)
        assert p1["ok"] is True and p1["truncated"] is True and p1["next_offset"] == 256
        p2 = get_pr_file_diff("pperanich/ferro", 9, "src/app.rs", offset=256, limit=1024)
        assert p2["ok"] is True and p2["truncated"] is False and p2["next_offset"] is None
        assert get_pr_file_diff("pperanich/ferro", 9, "missing.rs")["status"] == "not_found"
        assert get_pr_file_diff("pperanich/ferro", 9, "../secret")["status"] == "rejected"

        # get_file_at_ref slices lines, blocks binary, blocks secret paths, and validates ref.
        fres = get_file_at_ref("pperanich/ferro", "main", "src/app.rs", start_line=3, end_line=5)
        assert fres["ok"] is True and fres["total_lines"] == 20
        assert fres["content"] == "3: line-3\n4: line-4\n5: line-5"
        assert get_file_at_ref("pperanich/ferro", "main", "bin.wasm")["status"] == "rejected"
        for bad_path in (".env", "cfg/.env.prod", "keys.txt", "ssh/id_ed25519", "tls/server.pem", "a.key"):
            assert get_file_at_ref("pperanich/ferro", "main", bad_path)["status"] == "rejected"
        for bad_ref in ("../main", "-n", "a..b", "bad ref"):
            assert get_file_at_ref("pperanich/ferro", bad_ref, "src/app.rs")["status"] == "rejected"

        # inspect_ci_jobs resolves by head_sha and redacts failed log tails.
        ci_res = inspect_ci_jobs(
            "pperanich/ferro", head_sha="aaaa1111", include_failed_log_tail=True, max_log_chars=1000
        )
        assert ci_res["ok"] is True and ci_res["run_id"] == 77
        assert len(ci_res["jobs"]) == 1
        tail = ci_res["jobs"][0]["log_tail"]
        assert "FAIL" in tail
        assert secret_token not in tail
        assert "ghp_abcdef123456" not in tail
        assert "\x1b[" not in tail
        assert "[REDACTED]" in tail
    finally:
        srv.shutdown()
        srv.server_close()


def test_submit_pr_review_fail_closed_and_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Profile without allow_integration_merge is rejected before calling review_fn.
    ops_home = tmp_path / "ops"
    ops_home.mkdir()
    (ops_home / "config.yaml").write_text(
        "plugins:\n  enabled: [fleet-policy]\n  entries:\n    fleet-policy:\n      settings:\n"
        "        allow_gitea_read: true\n",
        encoding="utf-8",
    )
    called: list[tuple[Any, ...]] = []
    denied = json.loads(
        handle_gitea_submit_pr_review(
            {
                "repo": "pperanich/feed-me",
                "pr_number": 12,
                "head_sha": "aaaa1111",
                "event": "APPROVED",
                "body": "ok",
            },
            hermes_home=ops_home,
            review_fn=lambda *a: called.append(a) or {"ok": True},
        )
    )
    assert denied["ok"] is False
    assert called == []

    critic_home = tmp_path / "critic"
    critic_home.mkdir()
    (critic_home / "config.yaml").write_text(
        "plugins:\n  enabled: [fleet-policy]\n  entries:\n    fleet-policy:\n      settings:\n"
        "        allow_integration_merge: true\n",
        encoding="utf-8",
    )
    # Empty body on REQUEST_CHANGES and em dashes are rejected.
    assert (
        json.loads(
            handle_gitea_submit_pr_review(
                {
                    "repo": "pperanich/feed-me",
                    "pr_number": 12,
                    "head_sha": "aaaa1111",
                    "event": "REQUEST_CHANGES",
                    "body": "   ",
                },
                hermes_home=critic_home,
                review_fn=lambda *a: called.append(a) or {"ok": True},
            )
        )["ok"]
        is False
    )
    assert (
        json.loads(
            handle_gitea_submit_pr_review(
                {
                    "repo": "pperanich/feed-me",
                    "pr_number": 12,
                    "head_sha": "aaaa1111",
                    "event": "COMMENT",
                    "body": "no \u2014 dashes",
                },
                hermes_home=critic_home,
                review_fn=lambda *a: called.append(a) or {"ok": True},
            )
        )["ok"]
        is False
    )
    assert called == []

    # Missing critic token fails closed even when HERMES_GITEA_TOKEN (hermes-bot) is present.
    monkeypatch.delenv("HERMES_GITEA_CRITIC_TOKEN_FILE", raising=False)
    monkeypatch.delenv("HERMES_GITEA_CRITIC_TOKEN", raising=False)
    no_critic_tok = submit_pr_review(
        "pperanich/feed-me",
        12,
        "aaaa1111bbbb2222",
        "APPROVED",
        "Verified.",
        env={"HERMES_GITEA_URL": "https://gitea.example", "HERMES_GITEA_TOKEN": "bot-should-not-be-used"},
    )
    assert no_critic_tok["ok"] is False
    assert "HERMES_GITEA_CRITIC_TOKEN" in no_critic_tok["error"]

    # Roundtrip against local fake Gitea server.
    posted: list[tuple[str, dict[str, Any], str]] = []
    head_sha = "aaaa1111bbbb2222cccc3333dddd4444eeee5555"
    state = {"state": "open", "sha": head_sha}
    critic_tok = "critic-secret-token-xyz"
    tok_file = tmp_path / "critic-token"
    tok_file.write_text(critic_tok + "\n", encoding="utf-8")

    class ReviewHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/api/v1/repos/pperanich/feed-me/pulls/12":
                body = json.dumps({"state": state["state"], "head": {"sha": state["sha"]}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            auth = self.headers.get("Authorization", "")
            posted.append((self.path, json.loads(raw), auth))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"id": 99}).encode())

    srv = HTTPServer(("127.0.0.1", 0), ReviewHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base_env = {
            "HERMES_GITEA_URL": f"http://127.0.0.1:{port}",
            "HERMES_GITEA_CRITIC_TOKEN_FILE": str(tok_file),
        }
        ok = submit_pr_review("pperanich/feed-me", 12, head_sha[:12], "APPROVED", "LGTM.", env=base_env)
        assert ok["ok"] is True and ok["status"] == "submitted" and ok["review_id"] == 99
        assert posted == [
            (
                "/api/v1/repos/pperanich/feed-me/pulls/12/reviews",
                {"event": "APPROVED", "body": "LGTM.", "commit_id": head_sha},
                f"token {critic_tok}",
            )
        ]

        # SHA mismatch rejected before POST.
        mismatch = submit_pr_review(
            "pperanich/feed-me", 12, "deadbeef1234", "APPROVED", "stale", env=base_env
        )
        assert mismatch["ok"] is False and len(posted) == 1

        # Closed PR rejected before POST.
        state["state"] = "closed"
        closed = submit_pr_review("pperanich/feed-me", 12, head_sha, "COMMENT", "late", env=base_env)
        assert closed["ok"] is False and len(posted) == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_kanban_attach_file_ownership_confinement_and_storage(tmp_path: Path) -> None:
    allowed_dir = tmp_path / "proof"
    allowed_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    proof_log = allowed_dir / "verify.log"
    proof_log.write_bytes(b"all checks green\n")
    outside_file = outside_dir / "escape.txt"
    outside_file.write_text("outside", encoding="utf-8")
    escape_link = allowed_dir / "escape-link.txt"
    escape_link.symlink_to(outside_file)
    secret_file = allowed_dir / ".env"
    secret_file.write_text("API_KEY=secret", encoding="utf-8")
    oversize_file = allowed_dir / "big.bin"
    oversize_file.write_bytes(b"x" * 128)

    stored: list[tuple[str | None, str, str, bytes, str | None]] = []

    def fake_store(
        board: str | None,
        task_id: str,
        filename: str,
        data: bytes,
        content_type: str | None,
    ) -> int:
        stored.append((board, task_id, filename, data, content_type))
        return 77

    # Worker defaults task_id from HERMES_KANBAN_TASK and stores file bytes + MIME type.
    ok_res = json.loads(
        handle_kanban_attach_file(
            {"file_path": str(proof_log), "board": "ferro"},
            env={"HERMES_KANBAN_TASK": "t_11223344"},
            allowed_roots=[allowed_dir],
            store_fn=fake_store,
        )
    )
    assert ok_res == {
        "ok": True,
        "task_id": "t_11223344",
        "attachment_id": 77,
        "filename": "verify.log",
        "size": len(b"all checks green\n"),
        "content_type": "text/plain",
    }
    assert stored == [("ferro", "t_11223344", "verify.log", b"all checks green\n", "text/plain")]

    # Cross-task mutation refused for dispatcher-scoped workers.
    cross = json.loads(
        handle_kanban_attach_file(
            {"file_path": str(proof_log), "task_id": "t_99999999"},
            env={"HERMES_KANBAN_TASK": "t_11223344"},
            allowed_roots=[allowed_dir],
            store_fn=fake_store,
        )
    )
    assert cross["ok"] is False and "refusing to attach" in cross["error"]

    # Delegated child context refused.
    delegated = json.loads(
        handle_kanban_attach_file(
            {"file_path": str(proof_log), "task_id": "t_11223344"},
            env={"HERMES_KANBAN_TASK": "t_11223344", "HERMES_DELEGATED_CHILD_CONTEXT": "1"},
            allowed_roots=[allowed_dir],
            store_fn=fake_store,
        )
    )
    assert delegated["ok"] is False and "delegated" in delegated["error"]

    # Outside path and symlink escape both refused.
    for bad in (outside_file, escape_link):
        escaped = json.loads(
            handle_kanban_attach_file(
                {"file_path": str(bad), "task_id": "t_11223344"},
                env={},
                allowed_roots=[allowed_dir],
                store_fn=fake_store,
            )
        )
        assert escaped["ok"] is False and "outside allowed" in escaped["error"]

    # Sensitive secret files refused even inside allowed root.
    secret = json.loads(
        handle_kanban_attach_file(
            {"file_path": str(secret_file), "task_id": "t_11223344"},
            env={},
            allowed_roots=[allowed_dir],
            store_fn=fake_store,
        )
    )
    assert secret["ok"] is False and "sensitive" in secret["error"]

    # Size cap enforced.
    too_big = json.loads(
        handle_kanban_attach_file(
            {"file_path": str(oversize_file), "task_id": "t_11223344"},
            env={},
            allowed_roots=[allowed_dir],
            max_bytes=64,
            store_fn=fake_store,
        )
    )
    assert too_big["ok"] is False and "limit" in too_big["error"]
    assert len(stored) == 1


def test_compare_commits_tool_gating_incremental_diff_and_rebase_detection(tmp_path: Path) -> None:
    # Profile without allow_gitea_read is rejected.
    denied_home = tmp_path / "ferro"
    denied_home.mkdir()
    (denied_home / "config.yaml").write_text("plugins:\n  enabled: [fleet-policy]\n", encoding="utf-8")
    denied = json.loads(
        handle_gitea_compare_commits(
            {"repo": "pperanich/ferro", "base_sha": "aaaa1111", "head_sha": "bbbb2222"},
            hermes_home=denied_home,
        )
    )
    assert denied["ok"] is False

    # Validation checks on authorized critic profile.
    critic_home = tmp_path / "critic"
    critic_home.mkdir()
    (critic_home / "config.yaml").write_text(
        "plugins:\n  entries:\n    fleet-policy:\n      settings:\n        allow_gitea_read: true\n",
        encoding="utf-8",
    )
    assert (
        json.loads(
            handle_gitea_compare_commits(
                {"repo": "badrepo", "base_sha": "aaaa1111", "head_sha": "bbbb2222"},
                hermes_home=critic_home,
            )
        )["ok"]
        is False
    )
    assert (
        json.loads(
            handle_gitea_compare_commits(
                {"repo": "pperanich/ferro", "base_sha": "not-sha", "head_sha": "bbbb2222"},
                hermes_home=critic_home,
            )
        )["ok"]
        is False
    )
    assert (
        json.loads(
            handle_gitea_compare_commits(
                {
                    "repo": "pperanich/ferro",
                    "base_sha": "aaaa1111",
                    "head_sha": "bbbb2222",
                    "max_diff_chars": 500,
                },
                hermes_home=critic_home,
            )
        )["ok"]
        is False
    )

    # Local fake Gitea HTTP server covering incremental 2-commit diff, lockfile omission,
    # same-SHA no-op, rebase/divergence detection, 404, and diff truncation.
    base_sha = "1111111111111111111111111111111111111111"
    fix1_sha = "2222222222222222222222222222222222222222"
    fix2_sha = "3333333333333333333333333333333333333333"
    rebase_sha = "4444444444444444444444444444444444444444"
    unrelated_parent = "9999999999999999999999999999999999999999"
    diff_fetches: list[str] = []

    class CompareHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path == f"/api/v1/repos/pperanich/ferro/compare/{base_sha}...{fix2_sha}":
                # Newest-first order from Gitea API; compare_commits must normalize chronologically.
                payload = {
                    "total_commits": 2,
                    "commits": [
                        {
                            "sha": fix2_sha,
                            "commit": {"message": "test: cover review fix\n\nbody"},
                            "parents": [{"sha": fix1_sha}],
                            "files": [
                                {"filename": "src/lib.rs", "status": "modified"},
                                {"filename": "tests/fix.rs", "status": "added"},
                            ],
                            "stats": {"additions": 10, "deletions": 1, "total": 11},
                        },
                        {
                            "sha": fix1_sha,
                            "commit": {"message": "fix: address critic finding"},
                            "parents": [{"sha": base_sha}],
                            "files": [
                                {"filename": "src/lib.rs", "status": "modified"},
                                {"filename": "Cargo.lock", "status": "modified"},
                            ],
                            "stats": {"additions": 5, "deletions": 2, "total": 7},
                        },
                    ],
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())
                return
            if self.path == f"/api/v1/repos/pperanich/ferro/compare/{base_sha}...{rebase_sha}":
                # Rebased branch: commits exist via 3-dot merge base, but base_sha is NOT a parent.
                payload = {
                    "total_commits": 1,
                    "commits": [
                        {
                            "sha": rebase_sha,
                            "commit": {"message": "fix: rebased commit"},
                            "parents": [{"sha": unrelated_parent}],
                            "files": [{"filename": "src/lib.rs", "status": "modified"}],
                        }
                    ],
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())
                return
            if self.path == f"/api/v1/repos/pperanich/ferro/git/commits/{fix1_sha}.diff":
                diff_fetches.append(fix1_sha)
                body = (
                    "diff --git a/src/lib.rs b/src/lib.rs\n"
                    "--- a/src/lib.rs\n+++ b/src/lib.rs\n@@ -1 +1 @@\n-old\n+new\n"
                    "diff --git a/Cargo.lock b/Cargo.lock\n"
                    "--- a/Cargo.lock\n+++ b/Cargo.lock\n@@ -1 +1 @@\n-v1\n+v2\n"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(body.encode())
                return
            if self.path == f"/api/v1/repos/pperanich/ferro/git/commits/{fix2_sha}.diff":
                diff_fetches.append(fix2_sha)
                body = (
                    "diff --git a/tests/fix.rs b/tests/fix.rs\n"
                    "--- /dev/null\n+++ b/tests/fix.rs\n@@ -0,0 +1 @@\n+fn test_fix() {}\n"
                    + ("// pad\n" * 200)
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(body.encode())
                return
            self.send_response(404)
            self.end_headers()

    srv = HTTPServer(("127.0.0.1", 0), CompareHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        env = {"HERMES_GITEA_URL": f"http://127.0.0.1:{port}", "HERMES_GITEA_TOKEN": "tok-123"}

        # 1) Normal 2-commit fix range: chronological order, deduplicated files, Cargo.lock stripped.
        res = compare_commits("pperanich/ferro", base_sha, fix2_sha, env=env)
        assert res["ok"] is True
        assert res["rebased_or_diverged"] is False
        assert res["no_changes"] is False
        assert [c["sha"] for c in res["commits"]] == [fix1_sha, fix2_sha]
        assert diff_fetches == [fix1_sha, fix2_sha]
        assert {f["filename"] for f in res["files"]} == {"src/lib.rs", "tests/fix.rs", "Cargo.lock"}
        assert res["omitted_lockfiles"] == ["Cargo.lock"]
        assert "Cargo.lock" not in res["diff"]
        assert "+new" in res["diff"] and "+fn test_fix()" in res["diff"]
        assert res["diff_truncated"] is False

        # 2) Truncation honors max_diff_chars.
        trunc = compare_commits("pperanich/ferro", base_sha, fix2_sha, max_diff_chars=1000, env=env)
        assert trunc["ok"] is True and trunc["diff_truncated"] is True
        assert "truncated at 1000 chars" in trunc["diff"]

        # 3) Same SHA short-circuits with zero HTTP diff fetches.
        before = len(diff_fetches)
        same = compare_commits("pperanich/ferro", base_sha, base_sha[:12], env=env)
        assert same["ok"] is True and same["no_changes"] is True and same["rebased_or_diverged"] is False
        assert len(diff_fetches) == before

        # 4) Rebased/force-pushed branch detected via parent-chain verification.
        rebased = compare_commits("pperanich/ferro", base_sha, rebase_sha, env=env)
        assert rebased["ok"] is True and rebased["rebased_or_diverged"] is True

        # 5) Missing base commit (404) cleanly sets rebased_or_diverged=True.
        missing = compare_commits("pperanich/ferro", "deadbeef1234", fix2_sha, env=env)
        assert missing["ok"] is True and missing["rebased_or_diverged"] is True

        # 6) Tool wrapper delegates cleanly for authorized profile.
        wrapped = json.loads(
            handle_gitea_compare_commits(
                {"repo": "pperanich/ferro", "base_sha": base_sha, "head_sha": fix2_sha},
                hermes_home=critic_home,
                compare_fn=lambda r, b, h, max_diff_chars=32000: compare_commits(
                    r, b, h, max_diff_chars=max_diff_chars, env=env
                ),
            )
        )
        assert wrapped["ok"] is True and wrapped["total_commits"] == 2
    finally:
        srv.shutdown()
        srv.server_close()


def test_kanban_promote_triage_scope_ci_gate_and_args(tmp_path: Path) -> None:
    state_root = tmp_path / ".hermes"
    ferro_home = state_root / "profiles" / "ferro"
    feedme_home = state_root / "profiles" / "feedme"
    golfcoach_home = state_root / "profiles" / "golfcoach"
    passage_home = state_root / "profiles" / "passage"
    for p in (ferro_home, feedme_home, golfcoach_home, passage_home, state_root / "state"):
        p.mkdir(parents=True)

    # Only ferro, feedme, and golfcoach are enabled; other profiles, workers, and delegated children are blocked.
    assert is_triage_promote_allowed_for_active_profile(hermes_home=ferro_home, env={}) is True
    assert is_triage_promote_allowed_for_active_profile(hermes_home=feedme_home, env={}) is True
    assert is_triage_promote_allowed_for_active_profile(hermes_home=golfcoach_home, env={}) is True
    assert is_triage_promote_allowed_for_active_profile(hermes_home=passage_home, env={}) is False
    assert (
        is_triage_promote_allowed_for_active_profile(
            hermes_home=ferro_home, env={"HERMES_KANBAN_TASK": "t_11112222"}
        )
        is False
    )
    assert (
        is_triage_promote_allowed_for_active_profile(
            hermes_home=ferro_home, env={"HERMES_DELEGATED_CHILD_CONTEXT": "1"}
        )
        is False
    )
    # Profile directory wins over spoofed HERMES_PROFILE env.
    assert (
        is_triage_promote_allowed_for_active_profile(
            hermes_home=passage_home, env={"HERMES_PROFILE": "ferro"}
        )
        is False
    )

    promoted_calls: list[tuple[str, str, str, str, int]] = []

    def fake_promote(
        board: str, task_id: str, *, profile: str, reason: str, max_active: int
    ) -> dict[str, Any]:
        promoted_calls.append((board, task_id, profile, reason, max_active))
        return {
            "ok": True,
            "board": board,
            "task_id": task_id,
            "title": "Test card",
            "status": "ready",
            "active_after": 1,
            "cap": max_active,
            "reason": reason,
        }

    # Cross-board promotion refused.
    cross = json.loads(
        handle_kanban_promote_triage(
            {"task_id": "t_aaaabbbb", "board": "feed-me", "reason": "High priority milestone fix"},
            hermes_home=ferro_home,
            env={},
            promote_fn=fake_promote,
        )
    )
    assert cross["ok"] is False and "only promote on board 'ferro'" in cross["error"]

    # Unauthorized profile refused.
    unauth = json.loads(
        handle_kanban_promote_triage(
            {"task_id": "t_aaaabbbb", "reason": "High priority milestone fix"},
            hermes_home=passage_home,
            env={},
            promote_fn=fake_promote,
        )
    )
    assert unauth["ok"] is False and "disabled for profile 'passage'" in unauth["error"]

    # Dispatched worker refused.
    worker = json.loads(
        handle_kanban_promote_triage(
            {"task_id": "t_aaaabbbb", "reason": "High priority milestone fix"},
            hermes_home=ferro_home,
            env={"HERMES_KANBAN_TASK": "t_99998888"},
            promote_fn=fake_promote,
        )
    )
    assert worker["ok"] is False and "dispatched Kanban worker" in worker["error"]

    # Short reason and over-cap max_active refused.
    short = json.loads(
        handle_kanban_promote_triage(
            {"task_id": "t_aaaabbbb", "reason": "short"},
            hermes_home=ferro_home,
            env={},
            promote_fn=fake_promote,
        )
    )
    assert short["ok"] is False and "at least 10 characters" in short["error"]

    over_cap = json.loads(
        handle_kanban_promote_triage(
            {"task_id": "t_aaaabbbb", "reason": "High priority milestone fix", "max_active": 3},
            hermes_home=ferro_home,
            env={},
            promote_fn=fake_promote,
        )
    )
    assert over_cap["ok"] is False and "between 1 and 2" in over_cap["error"]

    # Red main blocks promotion; green main allows it.
    health_path = state_root / "state" / "gitea-main-health.json"
    health_path.write_text(
        json.dumps(
            {
                "repos": {
                    "pperanich/ferro": {"state": "red"},
                    "pperanich/feed-me": {"state": "green"},
                }
            }
        ),
        encoding="utf-8",
    )
    red_res = json.loads(
        handle_kanban_promote_triage(
            {"task_id": "t_aaaabbbb", "reason": "Unblocks conformance wave"},
            hermes_home=ferro_home,
            env={},
            promote_fn=fake_promote,
        )
    )
    assert red_res["ok"] is False and "main CI is currently red" in red_res["error"]

    ok_feedme = json.loads(
        handle_kanban_promote_triage(
            {"task_id": "t_28194e07", "reason": "Restores Android CI and unblocks todo child"},
            hermes_home=feedme_home,
            env={},
            promote_fn=fake_promote,
        )
    )
    assert ok_feedme["ok"] is True
    assert promoted_calls == [
        ("feed-me", "t_28194e07", "feedme", "Restores Android CI and unblocks todo child", 2)
    ]


def test_kanban_promote_triage_sqlite_eligibility_checks() -> None:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT,
            status TEXT,
            assignee TEXT,
            block_recurrences INTEGER DEFAULT 0,
            block_kind TEXT
        );
        CREATE TABLE task_links (
            parent_id TEXT,
            child_id TEXT
        );
        INSERT INTO tasks VALUES ('t_run1', 'Active 1', 'running', 'ferro', 0, NULL);
        INSERT INTO tasks VALUES ('t_elig', 'Eligible code card', 'triage', 'ferro', 0, NULL);
        INSERT INTO tasks VALUES ('t_other', 'Critic followup', 'triage', 'critic', 0, NULL);
        INSERT INTO tasks VALUES ('t_bloop', 'Looped card', 'triage', 'ferro', 2, 'manual');
        INSERT INTO tasks VALUES ('t_child', 'Blocked by parent', 'triage', 'ferro', 0, NULL);
        INSERT INTO tasks VALUES ('t_ready', 'Already ready', 'ready', 'ferro', 0, NULL);
        INSERT INTO task_links VALUES ('t_elig', 't_child');
        """
    )

    # Cap reached (1 running + 1 ready == 2) refuses even eligible card.
    info, err = check_promotion_eligibility(conn, "t_elig", expected_assignee="ferro", max_active=2)
    assert info is None and err is not None and "2 active card(s) (cap 2)" in err

    # Free one active slot -> eligible card passes!
    conn.execute("UPDATE tasks SET status = 'done' WHERE id = 't_ready'")
    info, err = check_promotion_eligibility(conn, "t_elig", expected_assignee="ferro", max_active=2)
    assert err is None and info == {"task_id": "t_elig", "title": "Eligible code card", "active_before": 1}

    # Wrong assignee refused.
    info, err = check_promotion_eligibility(conn, "t_other", expected_assignee="ferro", max_active=2)
    assert info is None and err is not None and "only @ferro cards" in err

    # Prior block recurrences refused.
    info, err = check_promotion_eligibility(conn, "t_bloop", expected_assignee="ferro", max_active=2)
    assert info is None and err is not None and "block history" in err

    # Open parent dependency refused.
    info, err = check_promotion_eligibility(conn, "t_child", expected_assignee="ferro", max_active=2)
    assert info is None and err is not None and "unsatisfied parent dependencies: t_elig (triage)" in err

    # Non-triage status refused.
    info, err = check_promotion_eligibility(conn, "t_run1", expected_assignee="ferro", max_active=2)
    assert info is None and err is not None and "only 'triage' tasks" in err

    # Owner/Operator titles and explicit hold markers (body or comments) refused.
    conn.executescript(
        """
        ALTER TABLE tasks ADD COLUMN body TEXT DEFAULT '';
        CREATE TABLE task_comments (task_id TEXT, body TEXT);
        INSERT INTO tasks VALUES ('t_owner', 'Owner: add Apple Team ID', 'triage', 'ferro', 0, NULL, '');
        INSERT INTO tasks VALUES ('t_holdb', 'Ferro Web backend', 'triage', 'ferro', 0, NULL, '<!-- hermes-hold --> wait');
        INSERT INTO tasks VALUES ('t_holdc', 'Server hardening', 'triage', 'ferro', 0, NULL, '');
        INSERT INTO task_comments VALUES ('t_holdc', 'HOLD before removing WIP draft status');
        """
    )
    for bad_tid in ("t_owner", "t_holdb", "t_holdc"):
        info, err = check_promotion_eligibility(conn, bad_tid, expected_assignee="ferro", max_active=2)
        assert info is None and err is not None

    # Live-queued todo chained behind active t_run1 counts toward the cap (1 active + 1 queued == 2),
    # whereas a todo card blocked on a parked/blocked parent does not freeze promotion.
    conn.executescript(
        """
        INSERT INTO tasks VALUES ('t_blk_p', 'Parked parent', 'blocked', 'ops', 1, 'needs_input', '');
        INSERT INTO tasks VALUES ('t_parked', 'Parked todo', 'todo', 'ferro', 0, NULL, '');
        INSERT INTO task_links VALUES ('t_blk_p', 't_parked');
        """
    )
    info, err = check_promotion_eligibility(conn, "t_elig", expected_assignee="ferro", max_active=2)
    assert err is None and info is not None

    conn.executescript(
        """
        INSERT INTO tasks VALUES ('t_q1', 'Queued PR #80', 'todo', 'ferro', 0, NULL, '');
        INSERT INTO task_links VALUES ('t_run1', 't_q1');
        """
    )
    info, err = check_promotion_eligibility(conn, "t_elig", expected_assignee="ferro", max_active=2)
    assert info is None and err is not None and "1 active + 1 live queued todo card(s)" in err
    conn.close()


def test_submit_review_tool_hidden_without_critic_token(tmp_path: Path) -> None:
    critic_home = tmp_path / "critic"
    critic_home.mkdir()
    (critic_home / "config.yaml").write_text(
        "plugins:\n  enabled: [fleet-policy]\n  entries:\n    fleet-policy:\n      settings:\n"
        "        allow_integration_merge: true\n",
        encoding="utf-8",
    )
    assert is_merge_allowed_for_active_profile(hermes_home=critic_home) is True
    assert is_submit_review_allowed_for_active_profile(hermes_home=critic_home, env={}) is False
    assert (
        is_submit_review_allowed_for_active_profile(
            hermes_home=critic_home,
            env={"HERMES_GITEA_CRITIC_TOKEN": "critic-tok-123"},
        )
        is True
    )


def test_run_merge_auto_refreshes_outdated_green_branch() -> None:
    old_sha = "1111111111111111111111111111111111111111"
    new_sha = "2222222222222222222222222222222222222222"
    old_base = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    main_tip = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    state = {"head": old_sha, "merge_base": old_base, "ops": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/api/v1/repos/pperanich/feed-me/pulls/200":
                self._send(
                    200,
                    {
                        "state": "open",
                        "draft": False,
                        "mergeable": True,
                        "base": {"ref": "main"},
                        "head": {"sha": state["head"]},
                        "merge_base": state["merge_base"],
                    },
                )
            elif self.path == f"/api/v1/repos/pperanich/feed-me/commits/{old_sha}/status":
                self._send(200, {"state": "success", "statuses": [{"context": "CI / Presubmit", "status": "success"}]})
            elif self.path == "/api/v1/repos/pperanich/feed-me/branches/main":
                self._send(200, {"name": "main", "commit": {"id": main_tip}})
            else:
                self._send(404, {"message": "not found"})

        def do_DELETE(self) -> None:
            if self.path == "/api/v1/repos/pperanich/feed-me/pulls/200/merge":
                state["ops"].append("DELETE /merge")
                self._send(204, {})
            else:
                self._send(404, {})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if self.path == "/api/v1/repos/pperanich/feed-me/pulls/200/merge":
                state["ops"].append(f"POST /merge {body.get('head_commit_id', '')[:7]}")
                self._send(201, {"queued": True})
            elif self.path == "/api/v1/repos/pperanich/feed-me/pulls/200/update?style=merge":
                state["ops"].append("POST /update")
                state["head"] = new_sha
                state["merge_base"] = main_tip
                self._send(200, {})
            else:
                self._send(404, {})

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        res = run_merge(
            "pperanich/feed-me",
            200,
            old_sha,
            env={"HERMES_GITEA_URL": f"http://127.0.0.1:{port}", "HERMES_GITEA_TOKEN": "tok-1"},
        )
        assert res["ok"] is True
        assert res["status"] == "queued_for_ci"
        assert res["branch_updated"] is True
        assert res["head_sha"] == new_sha
        assert res["previous_head_sha"] == old_sha
        assert f"sha={new_sha}" in res["kanban_marker"]
        assert state["ops"] == [
            f"POST /merge {old_sha[:7]}",
            "DELETE /merge",
            "POST /update",
            f"POST /merge {new_sha[:7]}",
        ]
    finally:
        srv.shutdown()
        srv.server_close()


def test_run_merge_queues_in_flight_pending_ci_without_premature_refresh() -> None:
    head_sha = "3333333333333333333333333333333333333333"
    old_base = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    main_tip = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    ops: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/api/v1/repos/pperanich/golf-swing-coach/pulls/7":
                self._send(
                    200,
                    {
                        "state": "open",
                        "draft": False,
                        "mergeable": True,
                        "base": {"ref": "main"},
                        "head": {"sha": head_sha},
                        "merge_base": old_base,
                    },
                )
            elif self.path == f"/api/v1/repos/pperanich/golf-swing-coach/commits/{head_sha}/status":
                self._send(
                    200,
                    {
                        "state": "pending",
                        "statuses": [{"context": "CI / Presubmit (pull_request)", "status": "pending"}],
                    },
                )
            elif self.path == "/api/v1/repos/pperanich/golf-swing-coach/branches/main":
                self._send(200, {"name": "main", "commit": {"id": main_tip}})
            else:
                self._send(404, {"message": "not found"})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if self.path == "/api/v1/repos/pperanich/golf-swing-coach/pulls/7/merge":
                ops.append(f"POST /merge {body.get('head_commit_id', '')[:7]}")
                self._send(201, {"queued": True})
            else:
                ops.append(f"UNEXPECTED POST {self.path}")
                self._send(404, {})

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        res = run_merge(
            "pperanich/golf-swing-coach",
            7,
            head_sha,
            required_status_contexts=("CI / Presubmit (pull_request)",),
            env={"HERMES_GITEA_URL": f"http://127.0.0.1:{port}", "HERMES_GITEA_TOKEN": "tok-1"},
        )
        assert res["ok"] is True
        assert res["status"] == "queued_for_ci"
        assert res["ci_state"] == "pending"
        assert "branch_updated" not in res
        assert f"repo=pperanich/golf-swing-coach pr=7 sha={head_sha}" in res["kanban_marker"]
        assert ops == [f"POST /merge {head_sha[:7]}"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_kanban_contract_guard_rewrites_first_party_gitea_contracts(tmp_path: Path) -> None:
    pdir = _write_policies(tmp_path)
    (pdir / "roles.yaml").write_text(
        "common_file: all-bots.md\nauto_merge_repos:\n  - pperanich/custom-gitea-app\nroles: {}\n",
        encoding="utf-8",
    )

    for raw in (
        "pperanich/ferro",
        "pperanich/golf-swing-coach",
        "pperanich/custom-gitea-app",
        "gitea:pperanich/ferro",
        "https://gitea.prestonperanich.com:8444/pperanich/ferro/pulls/85",
    ):
        assert is_gitea_completion_contract(raw, policies_dir=pdir) is True
        res = guard_kanban_create_contract(
            tool_name="kanban_create",
            args={"title": "Fix CI", "completion_contract": raw},
            policies_dir=pdir,
        )
        assert res == {"action": "modify", "args": {"completion_contract": "local-only"}}

    for allowed in (
        "",
        "local-only",
        "NousResearch/hermes-agent",
        "https://github.com/pperanich/ferro/pull/12",
    ):
        assert is_gitea_completion_contract(allowed, policies_dir=pdir) is False
        assert (
            guard_kanban_create_contract(
                tool_name="kanban_create",
                args={"title": "External PR", "completion_contract": allowed},
                policies_dir=pdir,
            )
            is None
        )

    assert (
        guard_kanban_create_contract(
            tool_name="kanban_complete",
            args={"completion_contract": "pperanich/ferro"},
            policies_dir=pdir,
        )
        is None
    )


def test_plugin_register_wires_pre_tool_call_contract_guard(tmp_path: Path) -> None:
    pdir = _write_policies(tmp_path)
    mod = _load_plugin_module()
    hooks: dict[str, Any] = {}

    class FakeCtx:
        config = {"policies_dir": str(pdir)}

        def register_system_prompt_section(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def register_hook(self, name: str, callback: Any, **_kwargs: Any) -> None:
            hooks[name] = callback

        def register_tool(self, **_kwargs: Any) -> None:
            return None

    mod.register(FakeCtx())
    assert "pre_tool_call" in hooks
    res = hooks["pre_tool_call"](
        tool_name="kanban_create",
        args={"title": "Repair CI", "completion_contract": "pperanich/ferro"},
    )
    assert res == {"action": "modify", "args": {"completion_contract": "local-only"}}
