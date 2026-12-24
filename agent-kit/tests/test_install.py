"""The installer's file edits, against throwaway homes."""

import json
import os

from agent_kit import install


def codex_hooks(home):
    return json.loads((home / ".codex" / "hooks.json").read_text())


def test_codex_install_merges_and_is_idempotent(home, monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    (home / ".codex").mkdir()
    existing = {"hooks": {"SessionStart": [{"matcher": "", "hooks": [{"type": "command", "command": "gh-axi"}]}]}}
    (home / ".codex" / "hooks.json").write_text(json.dumps(existing))
    install.codex("install", install.Report())
    first = codex_hooks(home)
    install.codex("install", install.Report())
    assert codex_hooks(home) == first
    assert first["hooks"]["SessionStart"] == existing["hooks"]["SessionStart"]
    assert [h["command"] for g in first["hooks"]["PreToolUse"] for h in g["hooks"]] == [install.codex_command()]
    assert (home / ".codex" / "hooks.json.agent-kit.bak").exists()


def test_codex_uninstall_leaves_other_hooks(home, monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    (home / ".codex").mkdir()
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "other-guard"}]}
    (home / ".codex" / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [other]}}))
    install.codex("install", install.Report())
    install.codex("uninstall", install.Report())
    assert codex_hooks(home) == {"hooks": {"PreToolUse": [other]}}


def test_codex_without_a_home_is_skipped(home, monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    install.codex("install", install.Report())
    assert not (home / ".codex").exists()


def test_claude_profiles_sharing_plugins_count_once(home, monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    (home / ".claude" / "plugins").mkdir(parents=True)
    (home / ".claude-work").mkdir()
    (home / ".claude-work" / "plugins").symlink_to(home / ".claude" / "plugins")
    assert install.claude_dirs([]) == [home / ".claude"]


def test_pi_package_entry_is_found_by_relative_path(home):
    profile = home / ".pi" / "agent"
    profile.mkdir(parents=True)
    relative = os.path.relpath(install.PI_PACKAGE, profile.resolve())
    (profile / "settings.json").write_text(json.dumps({"packages": ["npm:x@1", relative]}))
    assert install._pi_has_kit(profile)


def test_pi_entry_is_rewritten_in_tilde_form(home):
    profile = home / ".pi" / "agent"
    profile.mkdir(parents=True)
    relative = os.path.relpath(install.PI_PACKAGE, profile.resolve())
    settings = profile / "settings.json"
    settings.write_text('{\n  "theme": "x",\n  "packages": ["npm:a@1", ' + json.dumps(relative) + "]\n}\n")
    install._pi_tilde_entry(profile, install.Report())
    want = install._short(install.PI_PACKAGE)
    assert install._pi_entry(profile) == want
    assert settings.read_text() == '{\n  "theme": "x",\n  "packages": ["npm:a@1", ' + json.dumps(want) + "]\n}\n"


def test_skill_link_is_idempotent_and_removable(home, monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    (home / ".agents" / "skills").mkdir(parents=True)
    install.skill("install", install.Report())
    install.skill("install", install.Report())
    link = home / ".agents" / "skills" / "write-agent-check"
    assert link.is_symlink() and (link / "SKILL.md").exists()
    install.skill("uninstall", install.Report())
    assert not link.exists()


def test_skill_is_linked_for_claude_code_when_it_is_installed(home, monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    (home / ".claude").mkdir()
    install.skill("install", install.Report())
    for skills in (home / ".agents" / "skills", home / ".claude" / "skills"):
        assert (skills / "write-agent-check" / "SKILL.md").exists()
    report = install.Report()
    install.skill("doctor", report)
    assert report.problems == 0
    install.skill("uninstall", install.Report())
    assert not (home / ".claude" / "skills" / "write-agent-check").exists()


def test_skill_leaves_a_foreign_directory_alone(home, monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    foreign = home / ".agents" / "skills" / "write-agent-check"
    foreign.mkdir(parents=True)
    report = install.Report()
    install.skill("install", report)
    assert report.problems == 1 and not foreign.is_symlink()


def test_skill_refuses_a_folded_skills_directory(home, monkeypatch, tmp_path):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    checkout = tmp_path / "checkout-skills"
    checkout.mkdir()
    (home / ".agents").mkdir()
    (home / ".agents" / "skills").symlink_to(checkout)
    report = install.Report()
    install.skill("install", report)
    assert report.problems == 1 and list(checkout.iterdir()) == []


def test_skill_install_removes_the_old_codex_link(home, monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    old = home / ".codex" / "skills" / "write-agent-check"
    old.parent.mkdir(parents=True)
    old.symlink_to(install.SKILL_DIR)
    install.skill("install", install.Report())
    assert not old.is_symlink()
    assert (home / ".agents" / "skills" / "write-agent-check").is_symlink()


def test_plugin_cache_with_a_dropped_file_is_stale(tmp_path, monkeypatch):
    source = tmp_path / "plugin"
    (source / "hooks").mkdir(parents=True)
    (source / "hooks" / "hooks.json").write_text("{}")
    monkeypatch.setattr(install, "PLUGIN_ROOT", source)
    cache = tmp_path / "cache"
    (cache / "hooks").mkdir(parents=True)
    (cache / "hooks" / "hooks.json").write_text("{}")
    assert not install._cache_stale(str(cache))
    (cache / "skills").mkdir()
    (cache / "skills" / "SKILL.md").write_text("old")
    assert install._cache_stale(str(cache))


def test_agy_install_doctor_uninstall_merges_and_preserves_other_hooks(home, monkeypatch):
    monkeypatch.setenv("AGENT_GUARD", "/nix/store/fake-agent-kit/bin/agent-guard")
    cli_dir = home / ".gemini" / "antigravity-cli"
    cfg_dir = home / ".gemini" / "config"
    cli_dir.mkdir(parents=True)
    cfg_dir.mkdir(parents=True)
    existing = {
        "rex-hooks": {
            "SessionStart": [{"type": "command", "command": "rex hook session-start"}],
        },
        "user-lint": {
            "PostToolUse": [{"matcher": "write_file", "hooks": [{"type": "command", "command": "./lint.sh"}]}],
        },
    }
    (cli_dir / "hooks.json").write_text(json.dumps(existing, indent=2) + "\n")

    assert install.agy_dirs([]) == [cli_dir, cfg_dir]

    rep = install.Report()
    for profile in install.agy_dirs([]):
        install.agy("install", profile, rep)
    assert rep.problems == 0

    first_cli = json.loads((cli_dir / "hooks.json").read_text())
    assert first_cli["rex-hooks"] == existing["rex-hooks"]
    assert first_cli["user-lint"] == existing["user-lint"]
    assert first_cli["agent-kit"] == {
        "PreToolUse": [
            {
                "matcher": "*",
                "hooks": [
                    {
                        "type": "command",
                        "command": "/nix/store/fake-agent-kit/bin/agent-guard pre-tool --harness agy",
                        "timeout": 10,
                    }
                ],
            }
        ]
    }
    assert (cli_dir / "hooks.json.agent-kit.bak").exists()
    assert json.loads((cfg_dir / "hooks.json").read_text()) == {"agent-kit": first_cli["agent-kit"]}
    assert not (cfg_dir / "hooks.json.agent-kit.bak").exists()

    # Idempotent reinstall leaves file unchanged.
    raw_before = (cli_dir / "hooks.json").read_text()
    install.agy("install", cli_dir, install.Report())
    assert (cli_dir / "hooks.json").read_text() == raw_before

    # Doctor passes on both directories.
    doc_rep = install.Report()
    for profile in install.agy_dirs([]):
        install.agy("doctor", profile, doc_rep)
    assert doc_rep.problems == 0

    # Doctor detects drift when AGENT_GUARD moves.
    monkeypatch.setenv("AGENT_GUARD", "/nix/store/other-agent-kit/bin/agent-guard")
    drift_rep = install.Report()
    install.agy("doctor", cli_dir, drift_rep)
    assert drift_rep.problems == 1

    # Uninstall removes only agent-kit and keeps Rex + user hooks intact.
    un_rep = install.Report()
    install.agy("uninstall", cli_dir, un_rep)
    assert un_rep.problems == 0
    assert json.loads((cli_dir / "hooks.json").read_text()) == existing


def test_agy_missing_dirs_skipped_and_explicit_dir_created(home, monkeypatch):
    monkeypatch.setenv("AGENT_GUARD", "/nix/store/fake-agent-kit/bin/agent-guard")
    assert install.agy_dirs([]) == []
    custom = home / "custom-agy"
    assert install.main(["install", "--only", "agy", "--agy-dir", str(custom)]) == 0
    assert (custom / "hooks.json").is_file()
    data = json.loads((custom / "hooks.json").read_text())
    assert data["agent-kit"]["PreToolUse"][0]["matcher"] == "*"


def test_agy_invalid_json_is_not_clobbered(home, monkeypatch):
    monkeypatch.setenv("AGENT_GUARD", "/nix/store/fake-agent-kit/bin/agent-guard")
    cli_dir = home / ".gemini" / "antigravity-cli"
    cli_dir.mkdir(parents=True)
    (cli_dir / "hooks.json").write_text("{broken json")
    rep = install.Report()
    install.agy("install", cli_dir, rep)
    assert rep.problems == 1
    assert (cli_dir / "hooks.json").read_text() == "{broken json"


def test_claude_settings_merges_without_clobbering_rex_or_flags(home, monkeypatch):
    monkeypatch.setenv("AGENT_GUARD", "/nix/store/fake-agent-kit/bin/agent-guard")
    claude_dir = home / ".claude"
    claude_dir.mkdir()
    existing = {
        "skipDangerousModePermissionPrompt": True,
        "hooks": {
            "SessionStart": [{"matcher": "", "hooks": [{"type": "command", "command": "rex hook session-start"}]}],
            "UserPromptSubmit": [{"matcher": "", "hooks": [{"type": "command", "command": "rex hook prompt"}]}],
            "PreToolUse": [{"matcher": "WebFetch", "hooks": [{"type": "command", "command": "other-hook"}]}],
        },
    }
    (claude_dir / "settings.json").write_text(json.dumps(existing, indent=2) + "\n")

    rep = install.Report()
    install.claude_settings("install", claude_dir, rep)
    assert rep.problems == 0
    merged = json.loads((claude_dir / "settings.json").read_text())
    assert merged["skipDangerousModePermissionPrompt"] is True
    assert merged["hooks"]["SessionStart"] == existing["hooks"]["SessionStart"]
    assert merged["hooks"]["UserPromptSubmit"] == existing["hooks"]["UserPromptSubmit"]
    assert len(merged["hooks"]["PreToolUse"]) == 2
    assert merged["hooks"]["PreToolUse"][0] == existing["hooks"]["PreToolUse"][0]
    assert merged["hooks"]["PreToolUse"][1]["hooks"][0]["command"] == (
        "/nix/store/fake-agent-kit/bin/agent-guard pre-tool --harness claude"
    )
    assert (claude_dir / "settings.json.agent-kit.bak").exists()

    # Idempotent second install and clean doctor.
    before = (claude_dir / "settings.json").read_text()
    install.claude_settings("install", claude_dir, install.Report())
    assert (claude_dir / "settings.json").read_text() == before
    doc_rep = install.Report()
    install.claude_settings("doctor", claude_dir, doc_rep)
    assert doc_rep.problems == 0

    # Uninstall leaves Rex + other PreToolUse + flags untouched.
    install.claude_settings("uninstall", claude_dir, install.Report())
    assert json.loads((claude_dir / "settings.json").read_text()) == existing


def test_claude_settings_skips_missing_dir(home, monkeypatch):
    monkeypatch.setenv("AGENT_GUARD", "/nix/store/fake-agent-kit/bin/agent-guard")
    rep = install.Report()
    install.claude_settings("install", home / ".claude", rep)
    assert rep.problems == 0
    assert not (home / ".claude").exists()


def test_doctor_accepts_agent_guard_override_and_check_supports_agy(home, monkeypatch, capsys):
    from conftest import GUARD

    monkeypatch.setenv("AGENT_GUARD", str(GUARD))
    rep = install.Report()
    install.tool("doctor", rep)
    assert rep.problems == 0

    assert install.main(["check", "--harness", "agy", "git commit --no-verify -m x"]) == 2
    assert "hook-bypass" in capsys.readouterr().out
    assert install.main(["check", "--harness", "agy", "rg foo src/"]) == 0
    assert capsys.readouterr().out.strip() == "allowed"
