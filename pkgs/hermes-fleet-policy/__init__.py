"""Hermes Agent plugin entrypoint for fleet-policy."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

if __package__:
    from .fleet_policy.kanban_attach_tool import (
        KANBAN_ATTACH_FILE_TOOL_SCHEMA,
        handle_kanban_attach_file,
        is_kanban_attach_allowed,
    )
    from .fleet_policy.kanban_contract_guard import guard_kanban_create_contract
    from .fleet_policy.kanban_promote_tool import (
        KANBAN_PROMOTE_TRIAGE_TOOL_SCHEMA,
        handle_kanban_promote_triage,
        is_triage_promote_allowed_for_active_profile,
    )
    from .fleet_policy.loader import (
        MAX_SECTION_CHARS,
        render_common_section,
        render_role_section,
        resolve_policies_dir,
    )
    from .fleet_policy.merge_tool import (
        COMPARE_COMMITS_TOOL_SCHEMA,
        FILE_AT_REF_TOOL_SCHEMA,
        INSPECT_CI_JOBS_TOOL_SCHEMA,
        INSPECT_PR_TOOL_SCHEMA,
        MERGE_TOOL_SCHEMA,
        PR_FILE_DIFF_TOOL_SCHEMA,
        SUBMIT_REVIEW_TOOL_SCHEMA,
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
else:
    from fleet_policy.kanban_attach_tool import (
        KANBAN_ATTACH_FILE_TOOL_SCHEMA,
        handle_kanban_attach_file,
        is_kanban_attach_allowed,
    )
    from fleet_policy.kanban_contract_guard import guard_kanban_create_contract
    from fleet_policy.kanban_promote_tool import (
        KANBAN_PROMOTE_TRIAGE_TOOL_SCHEMA,
        handle_kanban_promote_triage,
        is_triage_promote_allowed_for_active_profile,
    )
    from fleet_policy.loader import (
        MAX_SECTION_CHARS,
        render_common_section,
        render_role_section,
        resolve_policies_dir,
    )
    from fleet_policy.merge_tool import (
        COMPARE_COMMITS_TOOL_SCHEMA,
        FILE_AT_REF_TOOL_SCHEMA,
        INSPECT_CI_JOBS_TOOL_SCHEMA,
        INSPECT_PR_TOOL_SCHEMA,
        MERGE_TOOL_SCHEMA,
        PR_FILE_DIFF_TOOL_SCHEMA,
        SUBMIT_REVIEW_TOOL_SCHEMA,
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

_LOG = logging.getLogger(__name__)


def _register_section_idempotent(ctx: Any, section_id: str, content_fn: Any) -> None:
    fn = getattr(ctx, "register_system_prompt_section", None)
    if not callable(fn):
        _LOG.debug("fleet-policy: PluginContext lacks register_system_prompt_section")
        return
    try:
        fn(section_id, content_fn, position="after_memory", max_chars=MAX_SECTION_CHARS)
    except ValueError as exc:
        if "already registered" not in str(exc).lower():
            raise


def register(ctx: Any) -> None:
    """Register live shared policy prompt sections and scoped Gitea read/merge tools."""
    cfg = getattr(ctx, "config", None)
    configured_dir = str(cfg.get("policies_dir") or "").strip() if isinstance(cfg, Mapping) else ""

    def _common(session_info: Mapping[str, Any]) -> str:
        pdir = resolve_policies_dir(configured_dir or None)
        return render_common_section(session_info, policies_dir=pdir) or ""

    def _role(session_info: Mapping[str, Any]) -> str:
        pdir = resolve_policies_dir(configured_dir or None)
        return render_role_section(session_info, policies_dir=pdir) or ""

    _register_section_idempotent(ctx, "fleet-policy.common", _common)
    _register_section_idempotent(ctx, "fleet-policy.role", _role)

    def _on_pre_tool_call(tool_name: str = "", args: Any = None, **_: Any) -> dict[str, Any] | None:
        pdir = resolve_policies_dir(configured_dir or None)
        return guard_kanban_create_contract(tool_name=tool_name, args=args, policies_dir=pdir)

    register_hook = getattr(ctx, "register_hook", None)
    if callable(register_hook):
        register_hook("pre_tool_call", _on_pre_tool_call)

    ctx.register_tool(
        name="gitea_inspect_pr",
        toolset="fleet_gitea_read",
        schema=INSPECT_PR_TOOL_SCHEMA,
        handler=lambda params, **_: handle_gitea_inspect_pr(params),
        check_fn=is_gitea_read_allowed_for_active_profile,
    )
    ctx.register_tool(
        name="gitea_get_pr_file_diff",
        toolset="fleet_gitea_read",
        schema=PR_FILE_DIFF_TOOL_SCHEMA,
        handler=lambda params, **_: handle_gitea_get_pr_file_diff(params),
        check_fn=is_gitea_read_allowed_for_active_profile,
    )
    ctx.register_tool(
        name="gitea_compare_commits",
        toolset="fleet_gitea_read",
        schema=COMPARE_COMMITS_TOOL_SCHEMA,
        handler=lambda params, **_: handle_gitea_compare_commits(params),
        check_fn=is_gitea_read_allowed_for_active_profile,
    )
    ctx.register_tool(
        name="gitea_get_file_at_ref",
        toolset="fleet_gitea_read",
        schema=FILE_AT_REF_TOOL_SCHEMA,
        handler=lambda params, **_: handle_gitea_get_file_at_ref(params),
        check_fn=is_gitea_read_allowed_for_active_profile,
    )
    ctx.register_tool(
        name="gitea_inspect_ci_jobs",
        toolset="fleet_gitea_read",
        schema=INSPECT_CI_JOBS_TOOL_SCHEMA,
        handler=lambda params, **_: handle_gitea_inspect_ci_jobs(params),
        check_fn=is_gitea_read_allowed_for_active_profile,
    )
    ctx.register_tool(
        name="gitea_queue_integration_merge",
        toolset="fleet_merge",
        schema=MERGE_TOOL_SCHEMA,
        handler=lambda params, **_: handle_gitea_queue_integration_merge(params),
        check_fn=is_merge_allowed_for_active_profile,
    )
    ctx.register_tool(
        name="gitea_submit_pr_review",
        toolset="fleet_merge",
        schema=SUBMIT_REVIEW_TOOL_SCHEMA,
        handler=lambda params, **_: handle_gitea_submit_pr_review(params),
        check_fn=is_submit_review_allowed_for_active_profile,
    )
    ctx.register_tool(
        name="kanban_attach_file",
        toolset="fleet_kanban_attach",
        schema=KANBAN_ATTACH_FILE_TOOL_SCHEMA,
        handler=lambda params, **_: handle_kanban_attach_file(params),
        check_fn=is_kanban_attach_allowed,
    )
    ctx.register_tool(
        name="kanban_promote_triage",
        toolset="fleet_kanban_promote",
        schema=KANBAN_PROMOTE_TRIAGE_TOOL_SCHEMA,
        handler=lambda params, **_: handle_kanban_promote_triage(params),
        check_fn=is_triage_promote_allowed_for_active_profile,
    )
