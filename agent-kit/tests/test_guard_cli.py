"""agent-guard as the harnesses call it: a payload on stdin, an exit code back."""

import json
import os
import subprocess

import pytest
from conftest import GUARD


def run(payload, harness="claude", env=None):
    data = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        [str(GUARD), "pre-tool", "--harness", harness], input=data, capture_output=True, text=True, env=env
    )


def _agy_call(name: str, args: dict, cwd: str):
    return {
        "conversationId": "conv-test",
        "hookEventName": "PreToolUse",
        "cwd": cwd,
        "toolCall": {"id": "toolu_1", "name": name, "args": args},
    }


def test_blocking_exits_2_with_the_reason(home):
    result = run({"tool_name": "Bash", "tool_input": {"command": "sed -i '' s/a/b/ f"}, "cwd": str(home)})
    assert result.returncode == 2
    assert "agent-kit blocked this (gnu-tools)" in result.stderr


def test_allowed_exits_0_silently(home):
    result = run({"tool_name": "Bash", "tool_input": {"command": "ls -la"}, "cwd": str(home)})
    assert (result.returncode, result.stderr) == (0, "")


def test_bad_payload_fails_open(home):
    result = run("{not json")
    assert result.returncode == 0
    assert "internal error" in result.stderr


def test_log_dir_records_payloads(home, tmp_path):
    env = {**os.environ, "AGENT_KIT_LOG_DIR": str(tmp_path / "log")}
    run({"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": "/"}, harness="pi", env=env)
    lines = (tmp_path / "log" / "pi.jsonl").read_text().splitlines()
    assert json.loads(lines[0])["payload"]["tool_input"]["command"] == "ls"


@pytest.mark.parametrize(
    ("tool", "args", "expected_rule"),
    [
        ("run_command", {"CommandLine": "git commit --no-verify -m 'fix: x'"}, "hook-bypass"),
        ("run_command", {"CommandLine": "env"}, "env-dump"),
        ("run_command", {"CommandLine": "sed -i '' s/a/b/ f"}, "gnu-tools"),
        ("read_file", {"Path": "~/.ssh/id_ed25519"}, "secret-read"),
        ("view_file", {"AbsolutePath": "~/.config/sops/age/keys.txt"}, "secret-read"),
        ("write_file", {"Path": "~/.gitconfig", "Content": "[user]\n"}, "machine-config"),
        (
            "edit_file",
            {"Path": "tests/test_app.py", "Target": "x", "Replacement": "@pytest.mark.skip\ndef test_x(): pass\n"},
            "test-cheat",
        ),
    ],
)
def test_agy_blocking_exits_0_with_protojson_deny(home, tool, args, expected_rule):
    result = run(_agy_call(tool, args, str(home)), harness="agy")
    assert result.returncode == 0
    assert result.stderr == ""
    out = json.loads(result.stdout)
    assert set(out) == {"decision", "reason"}
    assert out["decision"] == "deny"
    assert f"agent-kit blocked this ({expected_rule})" in out["reason"]


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("run_command", {"CommandLine": "rg -n needle src/"}),
        ("read_file", {"Path": "~/.ssh/id_ed25519.pub"}),
        ("write_file", {"Path": "notes.txt", "Content": "ok\n"}),
    ],
)
def test_agy_allowed_exits_0_with_empty_json_object(home, tool, args):
    result = run(_agy_call(tool, args, str(home)), harness="agy")
    assert result.returncode == 0
    assert result.stderr == ""
    assert json.loads(result.stdout) == {}


def test_agy_bad_payload_fails_open_with_empty_json_object(home):
    result = run("{not json", harness="agy")
    assert result.returncode == 0
    assert json.loads(result.stdout) == {}
    assert "internal error" in result.stderr


def test_agy_project_kit_block_returns_protojson_deny(home, monkeypatch):
    cfg = home / "agent-kit-config"
    monkeypatch.setenv("AGENT_KIT_CONFIG_DIR", str(cfg))
    repo = home / "widgets"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "config").write_text('[core]\n\tbare = false\n[remote "origin"]\n\turl = git@github.com:a/b.git\n')
    kit_dir = cfg / "projects" / "github.com" / "a" / "b"
    (kit_dir / ".venv" / "bin").mkdir(parents=True)
    (kit_dir / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    runner = kit_dir / ".venv" / "bin" / "agent-kit-run"
    runner.write_text("#!/bin/sh\ncat >/dev/null\necho 'agent-kit blocked this (demo: no-rg): blocked' >&2\nexit 2\n")
    runner.chmod(0o755)
    result = run(_agy_call("run_command", {"CommandLine": "rg foo"}, str(repo)), harness="agy")
    assert result.returncode == 0
    out = json.loads(result.stdout)
    assert out["decision"] == "deny"
    assert "(demo: no-rg)" in out["reason"]
