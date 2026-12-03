#!/usr/bin/env python3
"""Pin the eval dataset's judge-gating annotations and the real-tier builder.

``component_vocabulary`` runs only when ``annotations.valid_components`` is
present and ``sme_input_fidelity`` only when ``annotations.sme_substantive``
is true (``if:`` gates in eval/epic-decompose.yaml). A case that loses either
field silently drops out of that judge, so the committed dataset and the
builder that regenerates the real tier are both checked here.
"""

import os
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
CASES = REPO / "eval" / "cases"
REAL_COMPONENTS = REPO / "eval" / "shared" / "real" / "rhai-components.txt"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "eval", "scripts"))
import build_real_cases  # noqa: E402

# Real strategies whose Staff Engineer / SME section is substantive. The flag
# lives in the git-ignored <KEY>.meta.yaml and is reproduced by the builder.
SME_CASES = {
    "case-022-real-kueue-scheduling-visibility-ui",
    "case-024-real-default-vector-store",
    "case-025-real-eval-job-progress-ui",
    "case-030-real-operator-structured-logging",
}


def _case_dirs():
    return sorted(p for p in CASES.iterdir() if p.is_dir() and p.name.startswith("case-"))


def _annotations(case_dir):
    return yaml.safe_load((case_dir / "annotations.yaml").read_text())


def _lines(path):
    return [line.strip() for line in path.read_text().splitlines() if line.strip()]


def _frontmatter(path):
    text = path.read_text()
    assert text.startswith("---\n"), path
    return yaml.safe_load(text.split("---\n", 2)[1])


REAL_DIRS = [p for p in _case_dirs() if _annotations(p)["tier"] == "real"]


@pytest.mark.parametrize("case_dir", _case_dirs(), ids=lambda p: p.name)
def test_annotations_carry_judge_gates(case_dir):
    ann = _annotations(case_dir)
    assert ann["tier"] in ("synthetic", "real")

    strat = case_dir / "artifacts" / "strat-tasks" / f"{ann['strat_id']}.md"
    assert strat.is_file(), f"{case_dir.name}: no strategy file for {ann['strat_id']}"
    assert _frontmatter(strat)["strat_id"] == ann["strat_id"]

    # component_vocabulary grades against this list; it must mirror the
    # component file the case provisions for the skill.
    assert ann["valid_components"] == _lines(case_dir / ".context" / "rhai-components.txt")
    if ann["tier"] == "real":
        assert ann["valid_components"] == _lines(REAL_COMPONENTS)

    if case_dir.name in SME_CASES:
        assert ann.get("sme_substantive") is True
    else:
        assert "sme_substantive" not in ann


def test_tiers_match_strategy_keys():
    """Real snapshots are re-keyed into RHAISTRAT-80xx; synthetic ones use 90xx."""
    anns = {p.name: _annotations(p) for p in _case_dirs()}
    for name, ann in anns.items():
        expected = "real" if ann["strat_id"].startswith("RHAISTRAT-80") else "synthetic"
        assert ann["tier"] == expected, name
    assert sum(a["tier"] == "real" for a in anns.values()) == 10


def test_quick_mode_names_existing_cases():
    names = _lines(CASES / "quick-mode.txt")
    assert names, "quick-mode.txt is empty"
    assert all((CASES / n).is_dir() for n in names), names


_ABSENT = object()


def _write_raw(raw_dir, key, synthetic, slug, notes, sme_substantive=False, **meta):
    """Write a raw snapshot + meta. ``sme_substantive`` is always written
    (the builder requires it); pass ``_ABSENT`` to omit the key."""
    if sme_substantive is not _ABSENT:
        meta["sme_substantive"] = sme_substantive
    (raw_dir / f"{key}.raw.md").write_text(textwrap.dedent(f"""\
        ---
        real_key: {key}
        summary: Example strategy
        status: Refined
        priority: Major
        labels: [refined]
        ---

        ## High Level Requirements

        - HLR-1 (P0): Do the thing.
        """))
    (raw_dir / f"{key}.meta.yaml").write_text(yaml.safe_dump(
        {"real_key": key, "synthetic_key": synthetic, "case_slug": slug,
         "arch_files": [], "links": [], "notes": notes, **meta},
        sort_keys=False))


@pytest.fixture
def builder_env(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    cases = tmp_path / "cases"
    comps = tmp_path / "rhai-components.txt"
    comps.write_text("AI Core Dashboard\nName: With Colon\nAI Evaluations\n")
    monkeypatch.setattr(build_real_cases, "RAW_DIR", raw)
    monkeypatch.setattr(build_real_cases, "CASES_DIR", cases)
    monkeypatch.setattr(build_real_cases, "REAL_COMPONENTS", comps)
    monkeypatch.setattr(build_real_cases, "ARCH_SRC", tmp_path / "no-arch")
    return raw, cases, comps


def _build_all(raw):
    return {r["key"]: r for r in (
        build_real_cases.build_case(p, {}) for p in sorted(raw.glob("*.raw.md")))}


def test_builder_emits_judge_gates(builder_env):
    raw, cases, _ = builder_env
    _write_raw(raw, "RHAISTRAT-1", "RHAISTRAT-7001", "case-091-real-sme", "SME notes\n",
               sme_substantive=True)
    _write_raw(raw, "RHAISTRAT-2", "RHAISTRAT-7002", "case-092-real-plain", "Plain notes\n")
    _write_raw(raw, "RHAISTRAT-3", "RHAISTRAT-7003", "case-093-real-triage", "Triage notes\n",
               expected_triage="below-threshold")

    results = _build_all(raw)
    assert {r["status"] for r in results.values()} == {"BUILT"}

    sme = yaml.safe_load((cases / "case-091-real-sme" / "annotations.yaml").read_text())
    assert list(sme) == ["strat_id", "tier", "sme_substantive", "notes", "valid_components"]
    assert sme["sme_substantive"] is True
    assert sme["valid_components"] == ["AI Core Dashboard", "Name: With Colon", "AI Evaluations"]
    assert sme["strat_id"] == "RHAISTRAT-7001" and sme["tier"] == "real"

    plain = yaml.safe_load((cases / "case-092-real-plain" / "annotations.yaml").read_text())
    assert list(plain) == ["strat_id", "tier", "notes", "valid_components"]
    assert "sme_substantive" not in plain
    # The provisioned component file and the annotation mirror stay in lockstep.
    assert plain["valid_components"] == _lines(cases / "case-092-real-plain" / ".context" / "rhai-components.txt")

    triage = yaml.safe_load((cases / "case-093-real-triage" / "annotations.yaml").read_text())
    assert list(triage) == ["strat_id", "tier", "expected_triage", "notes", "valid_components"]
    assert triage["expected_triage"] == "below-threshold"


def test_builder_rejects_non_bool_sme_flag(builder_env):
    raw, _, _ = builder_env
    _write_raw(raw, "RHAISTRAT-1", "RHAISTRAT-7001", "case-091-real-sme", "notes\n",
               sme_substantive="false")
    with pytest.raises(SystemExit, match="sme_substantive must be a YAML bool"):
        _build_all(raw)


def test_builder_rejects_absent_sme_flag(builder_env):
    raw, _, _ = builder_env
    _write_raw(raw, "RHAISTRAT-1", "RHAISTRAT-7001", "case-091-real-sme", "notes\n",
               sme_substantive=_ABSENT)
    with pytest.raises(SystemExit, match="sme_substantive is required"):
        _build_all(raw)


def test_check_only_validates_without_writing(builder_env):
    """--check-only runs the same validation as a build and never writes."""
    raw, cases, _ = builder_env
    _write_raw(raw, "RHAISTRAT-1", "RHAISTRAT-7001", "case-091-real-sme", "notes\n",
               sme_substantive=True)
    _write_raw(raw, "RHAISTRAT-2", "RHAISTRAT-7002", "case-092-real-plain", "notes\n",
               sme_substantive=_ABSENT)
    ok = build_real_cases.build_case(raw / "RHAISTRAT-1.raw.md", {}, check_only=True)
    assert ok["status"] == "OK(check)"
    with pytest.raises(SystemExit, match="sme_substantive is required"):
        build_real_cases.build_case(raw / "RHAISTRAT-2.raw.md", {}, check_only=True)
    assert not cases.exists()


def test_builder_rejects_empty_component_list(builder_env):
    raw, _, comps = builder_env
    comps.write_text("\n   \n")
    _write_raw(raw, "RHAISTRAT-2", "RHAISTRAT-7002", "case-092-real-plain", "notes\n")
    with pytest.raises(SystemExit, match="empty component list"):
        _build_all(raw)


@pytest.mark.parametrize("rejection", ["absent-sme", "non-bool-sme", "empty-components"])
def test_rejected_case_leaves_existing_files_untouched(builder_env, rejection):
    """Validation runs before the first write, so a rejected case is not clobbered."""
    raw, cases, comps = builder_env
    sme = {"absent-sme": _ABSENT, "non-bool-sme": "true"}.get(rejection, False)
    if rejection == "empty-components":
        comps.write_text("\n")
    _write_raw(raw, "RHAISTRAT-1", "RHAISTRAT-7001", "case-091-real-sme", "notes\n",
               sme_substantive=sme)

    case_dir = cases / "case-091-real-sme"
    seeded = {
        case_dir / "artifacts" / "strat-tasks" / "RHAISTRAT-7001.md": "old strategy\n",
        case_dir / "input.yaml": "old input\n",
        case_dir / "annotations.yaml": "old annotations\n",
    }
    for path, content in seeded.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    with pytest.raises(SystemExit):
        _build_all(raw)

    for path, content in seeded.items():
        assert path.read_text() == content
    written = {p for p in case_dir.rglob("*") if p.is_file()}
    assert written == set(seeded)


@pytest.mark.parametrize("case_dir", REAL_DIRS, ids=lambda p: p.name)
def test_render_matches_committed_layout(case_dir):
    """The renderer reproduces every committed real case byte for byte."""
    committed = (case_dir / "annotations.yaml").read_text()
    ann = yaml.safe_load(committed)
    meta = {"notes": ann["notes"], "sme_substantive": ann.get("sme_substantive", False)}
    if "expected_triage" in ann:
        meta["expected_triage"] = ann["expected_triage"]
    rendered = build_real_cases.render_annotations(ann["strat_id"], meta, _lines(REAL_COMPONENTS))
    assert rendered == committed
