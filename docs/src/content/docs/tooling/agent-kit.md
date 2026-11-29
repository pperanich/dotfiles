---
title: agent-kit
description: Deterministic PreToolUse guards, commit-msg hooks, per-project kits, and harness installers for Claude Code, Codex, pi, and git.
---

`agent-kit` (`agent-kit/`) turns user-wide agent conventions from `home/.config/agents/AGENTS.md` into deterministic command, file-write, and commit checks across **Claude Code**, **Codex**, **pi**, and **git**. Rules that can be decided programmatically fail closed with an actionable fix message; missing or crashing adapters fail open so a broken guard never locks out a session.

It is a standard-library-only Python package (`Python >= 3.11`) exposing three console scripts: `agent-guard` (hook runner), `agent-kit` (CLI installer and kit manager), and `agent-kit-run` (isolated per-kit runner).

## Built-in `PreToolUse` Rules

`agent-guard pre-tool` inspects every shell, write, and edit call (`agent-kit/src/agent_kit/rules.py`). Exit `2` blocks the tool call; exit `0` allows it.

| Rule                | Blocks                                                                                                                                                                    | Allows                                                                                                               |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| `gnu-tools`         | BSD spellings `sed -i ''`, `stat -f '%...'`, `date -v` / `date -j`                                                                                                        | GNU flags, `/usr/bin/sed` called by explicit path                                                                    |
| `uv-python`         | Bare `python3 ...`, `.venv/bin/python ...`, `pip install`                                                                                                                 | `uv run python ...`, `python3 --version`                                                                             |
| `machine-config`    | Writes to `~/.gitconfig`, `~/.config/git`, `~/.ssh`, `~/.aws`, shell rc files, `~/.netrc`, `~/.npmrc`, `~/.pypirc`, `trusted.json`; `git config --global/--system` writes | Reads, and edits to dotfiles source files                                                                            |
| `forge-attribution` | AI attribution in `git commit`, `gh pr/issue/api/release` (including `--body-file`/`-F` and heredocs), and GitHub MCP tools                                               | Human `Co-authored-by` trailers, prose discussing AI features                                                        |
| `sleep-loop`        | `while` / `until` loops calling `sleep`                                                                                                                                   | Bounded `timeout ... bash -c '...'` or async waits                                                                   |
| `source-text-test`  | Test files (`test_*.py`, `*_test.*`, `tests/`, `__tests__/`, `spec/`) adding `inspect.getsource` or direct source reads (`readFileSync`, `.read_text()`)                  | Production code, comments, reads under `tmp`/`fixtures`/`golden`/`expected`/`snapshot`/`testdata`, preexisting lines |
| `hook-bypass`       | `--no-verify` on git commands, `git commit -n` (including clustered flags like `-anm`), `git -c core.hooksPath=...` / `--config-env`                                      | Non-hook `-n` flags (`git log -n 5`, `git push -n`), quoted strings in commit messages                               |
| `destructive-git`   | `git reset --hard`, `git clean -f`, `git checkout -- <path>` / `.`, `git restore` of worktree, `git push --force` / `-f` / `+refspec`, `git add -A` / `.`                 | `git reset --soft`, `git clean -n`, `git restore --staged`, `git push --force-with-lease`, `git add <path>`          |

To temporarily bypass specific rules for one session, launch the harness with `AGENT_KIT_ALLOW` set in the **parent harness environment** (shell calls inside the agent cannot inject it):

```bash
AGENT_KIT_ALLOW=machine-config claude
```

## Global `commit-msg` Hook

`agent-kit/git-hooks/_dispatch` points `core.hooksPath` to `agent-guard commit-msg`, which:

1. Rejects AI attribution trailers and em dashes (`exit 1`).
2. Warns when the commit subject does not follow Conventional Commits.
3. Chains through any `@kit.commit_check` checks and the repository's local `.git/hooks/<hook>`.

Repositories that override `core.hooksPath` locally bypass the global hook.

## Project Kits (`user-side` vs `in-repo`)

Project kits define repository-specific rules in `src/<package>/checks.py` using `agent_kit.api` (`API_VERSION = 1`: `block_command`, `block_paths`, `@kit.check`, `@kit.commit_check`). Each kit executes inside its own `.venv/bin/agent-kit-run` so third-party dependencies stay isolated, and untrusted, incomplete, or crashing kits are skipped rather than blocking work.

| Kit Mode                                 | Location                                              | Trust & Updates                                                                                                                                        |
| ---------------------------------------- | ----------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **User-side** (default, `agent-kit new`) | `~/.config/agent-kit/projects/<host>/<owner>/<repo>/` | Keyed by origin remote across clones/worktrees; runs immediately without touching the repo; own git repo updated via `agent-kit update-kits` (Copier). |
| **In-repo** (`agent-kit new --repo`)     | `.agent-kit/` committed in repository                 | Requires interactive terminal approval via `agent-kit trust` (hashes files in `trusted.json`); any edit requires re-trusting.                          |

```bash
agent-kit new                                      # Create user-side kit (editable agent-kit dep)
agent-kit new --repo                               # Create committed .agent-kit/ kit
agent-kit kits                                     # List active/untrusted kits and rules for $PWD
agent-kit check 'kubectl --context prod get pods'  # Evaluate verdict without executing
agent-kit trust                                    # Approve an in-repo kit from an interactive TTY
agent-kit update-kits                              # Run copier update across user-side kits
```

## `write-agent-check` Skill

`agent-kit/skills/write-agent-check/SKILL.md` routes behavioral corrections to the narrowest deterministic layer:

1. Repository linter or tests for project code rules.
2. `agent-kit/src/agent_kit/rules.py` for universal agent rules.
3. A project kit (`checks.py`) for repository-specific agent constraints.

Every new rule requires explicit `BLOCKED` and `ALLOWED` test cases plus a passing `agent-kit check '...'` verification.

:::note[Why `write-agent-check` Is Not in `home/.agents/skills/`]
Dotfiles-managed skills in `home/.agents/skills/` are verified by `checks.{claude,antigravity}-skills-linked` (`modules/flake-parts/agent-skills-check.nix`). `write-agent-check` lives inside `agent-kit/skills/` and is symlinked into `~/.agents/skills` and `~/.claude/skills` by `agent-kit install` instead, so it tracks the `agent-kit` package directly.
:::

## Harness Installation and `doctor`

```bash
# First-time setup on a workstation
uv run --project ~/dotfiles/agent-kit agent-kit install

# Verify installation and check for drift
agent-kit doctor

# Narrow scope or preview
agent-kit install --only tool,skill,claude,codex,pi,git --dry-run
```

| Step     | Mechanism                                                                         | Notes                                                                                                                                       |
| -------- | --------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `tool`   | `uv tool install --editable --force`                                              | Installs `agent-guard`, `agent-kit`, `agent-kit-run` into `~/.local/bin`; edits take effect immediately. Override binary via `AGENT_GUARD`. |
| `skill`  | Symlinks `write-agent-check` into `~/.agents/skills` and `~/.claude/skills`       | Refuses if either target directory is itself a folded Stow symlink.                                                                         |
| `claude` | Installs plugin `agent-kit@agent-kit` from `agent-kit/claude/`                    | Re-run `install` after editing plugin manifests to refresh Claude's cache.                                                                  |
| `codex`  | Merges `PreToolUse` entry into `$CODEX_HOME/hooks.json` (writes `.agent-kit.bak`) | Requires approving the hook inside Codex `/hooks`.                                                                                          |
| `pi`     | Runs `pi install` targeting `~/dotfiles/agent-kit/pi`                             | Loaded in place per pi profile (`~/.pi/agent`, `$PI_CODING_AGENT_DIR`).                                                                     |
| `git`    | Sets global `core.hooksPath` to `agent-kit/git-hooks`                             | Resolves symlinked git configs to the underlying dotfiles source.                                                                           |

## Fixtures and Test Suite

To capture real harness payloads for regression testing, launch an agent with `AGENT_KIT_LOG_DIR=<dir>` and convert the resulting `<harness>.jsonl` into redacted fixtures:

```bash
agent-kit fixtures /path/to/claude.jsonl
cd ~/dotfiles/agent-kit && uv run pytest && uv run ruff check .
```

`tests/test_template.py` exercises Copier and `uv` end-to-end by generating a fresh kit, adding a rule, and asserting that `agent-guard` blocks matching calls.
