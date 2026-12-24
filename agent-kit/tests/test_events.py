from agent_kit.events import normalize


def test_codex_argv_command_unwraps_bash_c():
    event = normalize({"tool_name": "shell", "tool_input": {"command": ["bash", "-lc", "python3 x.py"]}}, "codex")
    assert (event.kind, event.command) == ("shell", "python3 x.py")


def test_codex_argv_command_without_shell_is_joined():
    event = normalize({"tool_name": "exec_command", "tool_input": {"cmd": ["sed", "-i", "", "s/a/b/", "f"]}}, "codex")
    assert event.command == "sed -i '' s/a/b/ f"


def test_apply_patch_yields_paths_and_added_lines():
    patch = "*** Begin Patch\n*** Update File: ~/.ssh/config\n@@\n-old\n+Host x\n*** Add File: notes.md\n+hello\n*** End Patch"
    event = normalize({"tool_name": "apply_patch", "tool_input": {"input": patch}}, "codex")
    assert event.kind == "edit"
    assert event.paths == ["~/.ssh/config", "notes.md"]
    assert event.new_text == "Host x\nhello"


def test_claude_multiedit_collects_new_strings():
    payload = {
        "tool_name": "MultiEdit",
        "tool_input": {
            "file_path": "a.py",
            "edits": [{"old_string": "a", "new_string": "b"}, {"old_string": "c", "new_string": "d"}],
        },
    }
    event = normalize(payload, "claude")
    assert (event.kind, event.paths, event.new_text) == ("edit", ["a.py"], "b\nd")


def test_read_tool_sets_read_kind_and_path():
    event = normalize({"tool_name": "Read", "tool_input": {"file_path": "~/.ssh/id_ed25519"}}, "claude")
    assert (event.kind, event.paths) == ("read", ["~/.ssh/id_ed25519"])


def test_unknown_tool_keeps_its_strings():
    event = normalize(
        {"tool_name": "mcp__github__add_comment", "tool_input": {"body": "x", "meta": {"n": 1}}}, "claude"
    )
    assert (event.kind, event.strings) == ("other", ["x"])


def _agy_payload(name: str, args: dict, **extra):
    return {
        "conversationId": "conv-1",
        "hookEventName": "PreToolUse",
        "cwd": "/work",
        "toolCall": {"id": "toolu_01", "name": name, "args": args},
        **extra,
    }


def test_agy_run_command_normalizes_command_line_and_lowercase_fallback():
    ev = normalize(_agy_payload("run_command", {"CommandLine": "git commit --no-verify -m x"}), "agy")
    assert (ev.kind, ev.tool, ev.cwd, ev.command) == ("shell", "run_command", "/work", "git commit --no-verify -m x")

    ev2 = normalize(_agy_payload("run_command", {"command": "rg foo src/"}), "agy")
    assert (ev2.kind, ev2.command) == ("shell", "rg foo src/")


def test_agy_read_tools_normalize_path_and_absolute_path():
    ev = normalize(_agy_payload("read_file", {"Path": "~/.ssh/id_ed25519"}), "agy")
    assert (ev.kind, ev.paths) == ("read", ["~/.ssh/id_ed25519"])

    ev2 = normalize(_agy_payload("view_file", {"AbsolutePath": "/home/user/.config/sops/age/keys.txt"}), "agy")
    assert (ev2.kind, ev2.paths) == ("read", ["/home/user/.config/sops/age/keys.txt"])


def test_agy_write_tools_normalize_path_and_content():
    ev = normalize(_agy_payload("write_file", {"Path": "tests/test_x.py", "Content": "assert 1\n"}), "agy")
    assert (ev.kind, ev.paths, ev.new_text, ev.added) == (
        "write",
        ["tests/test_x.py"],
        "assert 1\n",
        {"tests/test_x.py": "assert 1\n"},
    )

    ev2 = normalize(_agy_payload("write_to_file", {"TargetFile": "a.py", "CodeContent": "x = 1\n"}), "agy")
    assert (ev2.kind, ev2.paths, ev2.new_text, ev2.added) == ("write", ["a.py"], "x = 1\n", {"a.py": "x = 1\n"})


def test_agy_edit_tools_normalize_single_and_multi_replacements():
    ev = normalize(_agy_payload("edit_file", {"Path": "a.py", "Target": "a", "Replacement": "b"}), "agy")
    assert (ev.kind, ev.paths, ev.new_text, ev.added) == ("edit", ["a.py"], "b", {"a.py": "b"})

    ev_multi = normalize(
        _agy_payload(
            "edit_file",
            {"Path": "a.py", "Edits": [{"Target": "a", "Replacement": "b"}, {"Target": "c", "Replacement": "d"}]},
        ),
        "agy",
    )
    assert (ev_multi.kind, ev_multi.paths, ev_multi.new_text, ev_multi.added) == (
        "edit",
        ["a.py"],
        "b\nd",
        {"a.py": "b\nd"},
    )

    ev_rfc = normalize(
        _agy_payload("replace_file_content", {"TargetFile": "b.py", "TargetContent": "old", "ReplacementContent": "new"}),
        "agy",
    )
    assert (ev_rfc.kind, ev_rfc.paths, ev_rfc.new_text, ev_rfc.added) == ("edit", ["b.py"], "new", {"b.py": "new"})

    ev_mrfc = normalize(
        _agy_payload(
            "multi_replace_file_content",
            {
                "TargetFile": "c.py",
                "ReplacementChunks": [
                    {"TargetContent": "x", "ReplacementContent": "y"},
                    {"TargetContent": "p", "ReplacementContent": "q"},
                ],
            },
        ),
        "agy",
    )
    assert (ev_mrfc.kind, ev_mrfc.paths, ev_mrfc.new_text, ev_mrfc.added) == (
        "edit",
        ["c.py"],
        "y\nq",
        {"c.py": "y\nq"},
    )


def test_agy_other_tool_and_missing_tool_call_fallback():
    ev = normalize(_agy_payload("mcp__github__create_issue", {"title": "Hi", "meta": {"n": 2}}), "agy")
    assert (ev.kind, ev.strings) == ("other", ["Hi"])

    missing = normalize({"hookEventName": "PreToolUse", "workspacePaths": ["/ws"]}, "agy")
    assert (missing.kind, missing.tool, missing.cwd, missing.strings) == ("other", "", "/ws", [])

    malformed = normalize({"toolCall": "not-a-dict", "cwd": "/work"}, "agy")
    assert (malformed.kind, malformed.tool, malformed.cwd) == ("other", "", "/work")
