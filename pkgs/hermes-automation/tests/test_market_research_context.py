"""Unit tests for the weekly market-research pre-filter context generator."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from hermes_automation.jobs import market_research_context as mrc


def _ts(year: int, month: int, day: int, hour: int = 9) -> float:
    return datetime(year, month, day, hour, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()


def _create_kanban_board(
    state_root: Path,
    board: str,
    rows: list[tuple[str, str, str, int, str, str, float]],
) -> None:
    db_path = state_root / "kanban" / "boards" / board / "kanban.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE tasks ("
            "id TEXT PRIMARY KEY, title TEXT, status TEXT, priority INTEGER, "
            "assignee TEXT, body TEXT, created_at REAL)"
        )
        conn.executemany("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        conn.commit()
    finally:
        conn.close()


def test_project_resolution_precedence_and_errors() -> None:
    # Explicit CLI arg overrides env vars and HERMES_HOME.
    proj = mrc.resolve_project(
        "passage",
        env={"HERMES_MARKET_PROJECT": "ferro", "HERMES_PROFILE": "feedme"},
        hermes_home=Path("/Users/hermes/.hermes/profiles/brightframe"),
    )
    assert proj.slug == "passage"
    assert proj.board == "passage"
    assert proj.repo == "pperanich/passage"

    # HERMES_MARKET_PROJECT overrides HERMES_HOME and HERMES_PROFILE.
    proj_env = mrc.resolve_project(
        None,
        env={"HERMES_MARKET_PROJECT": "feedme", "HERMES_PROFILE": "ferro"},
        hermes_home=Path("/Users/hermes/.hermes/profiles/ferro"),
    )
    assert proj_env.slug == "feedme"
    assert proj_env.board == "feed-me"
    assert proj_env.repo == "pperanich/feed-me"

    # Multiplexed Hermes cron sets HERMES_HOME to profiles/<project> even if HERMES_PROFILE is default.
    proj_home = mrc.resolve_project(
        None,
        env={"HERMES_PROFILE": "default"},
        hermes_home=Path("/Users/hermes/.hermes/profiles/brightframe"),
    )
    assert proj_home.slug == "brightframe"
    assert proj_home.repo == "pperanich/fuji-recipe-lab"

    # HERMES_PROFILE works when HERMES_HOME is the root ~/.hermes directory.
    proj_prof = mrc.resolve_project(
        None,
        env={"HERMES_PROFILE": "ferro"},
        hermes_home=Path("/Users/hermes/.hermes"),
    )
    assert proj_prof.slug == "ferro"

    # Script directory cwd fallback works when env vars are absent.
    proj_cwd = mrc.resolve_project(
        None,
        env={},
        hermes_home=Path("/Users/hermes/.hermes"),
        cwd=Path("/Users/hermes/.hermes/profiles/feedme/scripts"),
    )
    assert proj_cwd.slug == "feedme"

    # Aliases normalize cleanly.
    assert mrc.resolve_project("feed-me", env={}).slug == "feedme"
    assert mrc.resolve_project("fuji-recipe-lab", env={}).slug == "brightframe"
    assert mrc.resolve_project("golf-swing-coach", env={}).slug == "golfcoach"
    assert mrc.resolve_project("golfcoach", env={}).board == "golf-swing-coach"

    # Unknown or missing projects raise clear ValueError.
    with pytest.raises(ValueError, match="Unknown market-research project"):
        mrc.resolve_project("nonexistent", env={})
    with pytest.raises(ValueError, match="not a market-research project"):
        mrc.resolve_project(None, env={}, hermes_home=Path("/Users/hermes/.hermes/profiles/ops"))
    with pytest.raises(ValueError, match="Could not determine"):
        mrc.resolve_project(None, env={}, hermes_home=Path("/Users/hermes/.hermes"), cwd=Path("/tmp"))


def test_parse_frontmatter_handles_inline_and_multiline_lists() -> None:
    text = (
        "---\n"
        'title: "Strong: Workout Tracker"\n'
        "category: market\n"
        "project: ferro\n"
        "confidence: high\n"
        "last_verified: 2026-11-15\n"
        "tags: [market, ferro, strength]\n"
        "sources:\n"
        '  - "https://strong.app/pricing"\n'
        "  - https://apps.apple.com/us/app/strong/id464254577\n"
        "---\n\n"
        "# Strong\n"
    )
    fm = mrc.parse_frontmatter(text)
    assert fm["title"] == "Strong: Workout Tracker"
    assert fm["confidence"] == "high"
    assert fm["last_verified"] == "2026-11-15"
    assert fm["tags"] == ["market", "ferro", "strength"]
    assert fm["sources"] == [
        "https://strong.app/pricing",
        "https://apps.apple.com/us/app/strong/id464254577",
    ]
    assert mrc.parse_frontmatter("# No frontmatter\n") == {}


def test_bootstrap_mode_when_landscape_missing(tmp_path: Path) -> None:
    wiki_dir = tmp_path / "wiki"
    state_root = tmp_path / "hermes"
    state_root.mkdir()

    # Even if a stray competitor file exists, missing landscape.md still forces bootstrap mode.
    comp = wiki_dir / "market" / "ferro" / "competitors" / "hevy.md"
    comp.parent.mkdir(parents=True)
    comp.write_text("# Hevy Draft\n", encoding="utf-8")

    out = mrc.build_market_research_context(
        mrc.PROJECTS["ferro"],
        wiki_dir,
        state_root,
        now_ts=_ts(2026, 12, 22),
    )
    assert "BOOTSTRAP (landscape.md missing" in out
    assert "`bootstrap`: Initial Competitive Landscape Bootstrap" in out
    assert "`competitors/hevy.md`" in out
    assert "last_verified=missing" in out
    assert "\u2014" not in out


def test_rotating_four_lens_selection_matches_iso_week_mod_4() -> None:
    # Verify consecutive ISO weeks map deterministically to slots 0, 1, 2, 3.
    dates = [
        date(2026, 12, 1),  # ISO week 49 -> 49 % 4 == 1
        date(2026, 12, 8),  # ISO week 50 -> 50 % 4 == 2
        date(2026, 12, 15),  # ISO week 51 -> 51 % 4 == 3
        date(2026, 12, 22),  # ISO week 52 -> 52 % 4 == 0
    ]
    expected = [
        (1, "pain-points-reviews"),
        (2, "emerging-entrants"),
        (3, "feature-teardown"),
        (0, "competitor-refresh"),
    ]
    for day, (slot, key) in zip(dates, expected, strict=True):
        lens = mrc.select_research_lens(day, bootstrap_mode=False)
        assert lens.slot == slot
        assert lens.key == key
        assert day.isocalendar().week % 4 == slot

    boot = mrc.select_research_lens(date(2026, 12, 22), bootstrap_mode=True)
    assert boot.key == "bootstrap"
    assert boot.slot is None


def test_stale_competitor_detection_and_ordering(tmp_path: Path) -> None:
    wiki_dir = tmp_path / "wiki"
    proj_dir = wiki_dir / "market" / "brightframe"
    (proj_dir / "competitors").mkdir(parents=True)
    (proj_dir / "patterns").mkdir(parents=True)

    (proj_dir / "landscape.md").write_text(
        "---\n"
        'title: "Brightframe Competitive Landscape"\n'
        "category: market\n"
        "confidence: high\n"
        "last_verified: 2026-12-20\n"
        "tags: [market, brightframe]\n"
        'sources: ["https://fujifilm-x.com"]\n'
        "---\n# Landscape\n",
        encoding="utf-8",
    )
    # Missing last_verified -> stalest (first).
    (proj_dir / "competitors" / "no-date.md").write_text(
        "---\n"
        'title: "FujiXWeekly"\n'
        "category: market\n"
        "confidence: medium\n"
        "tags: [market, brightframe]\n"
        "---\n# FujiXWeekly\n",
        encoding="utf-8",
    )
    # 60 days old -> second stalest.
    (proj_dir / "competitors" / "older.md").write_text(
        "---\n"
        'title: "Cascable"\n'
        "category: market\n"
        "confidence: high\n"
        "last_verified: 2026-10-25\n"
        "tags: [market, brightframe]\n"
        'sources: ["https://cascable.se"]\n'
        "---\n# Cascable\n",
        encoding="utf-8",
    )
    # 31 days old -> stale (> 30d).
    (proj_dir / "competitors" / "borderline-stale.md").write_text(
        "---\n"
        'title: "Fujifilm XApp"\n'
        "category: market\n"
        "confidence: high\n"
        "last_verified: 2026-11-23\n"
        "tags: [market, brightframe]\n"
        "---\n# XApp\n",
        encoding="utf-8",
    )
    # Exactly 30 days old -> fresh (not older than 30d).
    (proj_dir / "competitors" / "fresh.md").write_text(
        "---\n"
        'title: "Capture One Mobile"\n'
        "category: market\n"
        "confidence: high\n"
        "last_verified: 2026-11-24\n"
        "tags: [market, brightframe]\n"
        'sources: ["https://captureone.com"]\n'
        "---\n# Capture One\n",
        encoding="utf-8",
    )

    out = mrc.build_market_research_context(
        mrc.PROJECTS["brightframe"],
        wiki_dir,
        tmp_path / "hermes",
        now_ts=_ts(2026, 12, 24),
    )
    assert "STEADY-STATE" in out
    stale_section = out.split("**Stale competitor pages")[1].split("**Upcoming Kanban")[0]
    assert "`competitors/no-date.md`" in stale_section
    assert "`competitors/older.md`" in stale_section
    assert "`competitors/borderline-stale.md`" in stale_section
    assert "`competitors/fresh.md`" not in stale_section
    assert stale_section.index("no-date.md") < stale_section.index("older.md")
    assert stale_section.index("older.md") < stale_section.index("borderline-stale.md")


def test_kanban_roadmap_injection_uses_project_board_and_priority(tmp_path: Path) -> None:
    wiki_dir = tmp_path / "wiki"
    proj_dir = wiki_dir / "market" / "feedme"
    proj_dir.mkdir(parents=True)
    (proj_dir / "landscape.md").write_text(
        "---\ntitle: Landscape\ncategory: market\nconfidence: high\nlast_verified: 2026-12-20\ntags: [market]\n---\n",
        encoding="utf-8",
    )

    state_root = tmp_path / "hermes"
    _create_kanban_board(
        state_root,
        "feed-me",
        [
            ("t_done", "Already shipped", "done", 10, "feedme", "Should be excluded", 100.0),
            (
                "t_triage",
                "Grocery aisle grouping",
                "triage",
                5,
                "feedme",
                "Auto-group by store layout",
                200.0,
            ),
            ("t_ready_hi", "Shared family meal calendar", "ready", 9, "feedme", "Multi-member sync", 300.0),
            ("t_ready_lo", "Receipt OCR import", "ready", 5, "feedme", "Scan store receipts", 150.0),
            ("t_blocked", "Blocked item", "blocked", 10, "feedme", "Excluded status", 50.0),
        ],
    )
    # Unrelated board must never leak into feedme digest.
    _create_kanban_board(
        state_root,
        "ferro",
        [("t_other", "Ferro-only Watch sync", "ready", 10, "ferro", "Wrong board", 100.0)],
    )

    out = mrc.build_market_research_context(
        mrc.PROJECTS["feedme"],
        wiki_dir,
        state_root,
        now_ts=_ts(2026, 12, 16),  # ISO week 51 -> slot 3 (feature-teardown)
    )
    assert "`feature-teardown`" in out
    assert "Shared family meal calendar" in out
    assert "Receipt OCR import" in out
    assert "Grocery aisle grouping" in out
    assert "Already shipped" not in out
    assert "Blocked item" not in out
    assert "Ferro-only Watch sync" not in out
    # Higher priority first; at equal priority, ready precedes triage.
    assert out.index("#t_ready_hi") < out.index("#t_ready_lo") < out.index("#t_triage")


def test_digest_budget_truncation_respects_ceiling_and_closes_code_fence(tmp_path: Path) -> None:
    wiki_dir = tmp_path / "wiki"
    comp_dir = wiki_dir / "market" / "passage" / "competitors"
    comp_dir.mkdir(parents=True)
    (wiki_dir / "market" / "passage" / "landscape.md").write_text(
        "---\ntitle: Passage Landscape\ncategory: market\nconfidence: high\nlast_verified: 2026-12-20\ntags: [market]\n---\n",
        encoding="utf-8",
    )
    for idx in range(45):
        (comp_dir / f"competitor-{idx:02d}.md").write_text(
            f'---\ntitle: "Competitor App Number {idx:02d} With A Verbose Descriptive Title"\n'
            f"category: market\nconfidence: medium\nlast_verified: 2026-09-01\ntags: [market]\n---\n",
            encoding="utf-8",
        )

    state_root = tmp_path / "hermes"
    _create_kanban_board(
        state_root,
        "passage",
        [
            (f"t_{i}", f"Upcoming travel roadmap epic {i}", "ready", 10 - i, "passage", "x" * 140, float(i))
            for i in range(8)
        ],
    )

    out_default = mrc.build_market_research_context(
        mrc.PROJECTS["passage"],
        wiki_dir,
        state_root,
        now_ts=_ts(2026, 12, 25),
    )
    assert len(out_default) <= mrc.MAX_DIGEST_CHARS
    assert "[digest truncated to budget]" in out_default
    assert out_default.count("```") % 2 == 0

    # Also verify truncation directly inside the fenced Kanban block closes the fence cleanly.
    out_small = mrc.build_market_research_context(
        mrc.PROJECTS["passage"],
        wiki_dir,
        state_root,
        max_chars=1200,
        now_ts=_ts(2026, 12, 25),
    )
    assert len(out_small) <= 1200
    assert out_small.count("```") % 2 == 0


def test_cli_main_success_and_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wiki_dir = tmp_path / "wiki"
    state_root = tmp_path / "hermes"
    state_root.mkdir()
    monkeypatch.setenv("HERMES_WIKI_DIR", str(wiki_dir))
    monkeypatch.setenv("HERMES_STATE_ROOT", str(state_root))
    monkeypatch.setenv("HERMES_HOME", str(state_root / "profiles" / "ferro"))
    monkeypatch.delenv("HERMES_PROFILE", raising=False)
    monkeypatch.delenv("HERMES_MARKET_PROJECT", raising=False)

    assert mrc.main([]) == 0
    stdout = capsys.readouterr().out
    assert "Weekly Market Research Context: Ferro (`ferro`)" in stdout
    assert "BOOTSTRAP" in stdout

    assert mrc.main(["--project", "invalid-proj"]) == 2
    stderr = capsys.readouterr().err
    assert "Unknown market-research project" in stderr
