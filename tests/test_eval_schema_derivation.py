#!/usr/bin/env python3
"""Pin the schema-derived key sets of the artifact_contract / dag_valid judges.

Both judges in eval/epic-decompose.yaml read the frontmatter contract from
SCHEMAS in $EPIC_CREATOR_DIR/scripts/artifact_utils.py at runtime instead of
holding hand-copied key lists. A copied EPIC_TOP drifted when repository_key /
repository_resolution joined the epic-task schema and failed every eval case
(issue #101). The checks are executed the way score.py / try_judge.py run them:
wrapped in ``def _check(outputs, arguments)`` and exec'd.
"""

import os
import shutil
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
EVAL_CONFIG = REPO / "eval" / "epic-decompose.yaml"

sys.path.insert(0, str(REPO / "scripts"))
from artifact_utils import SCHEMAS  # noqa: E402

STRAT = "RHAISTRAT-9999"


def _compile(judge_name):
    judges = yaml.safe_load(EVAL_CONFIG.read_text())["judges"]
    check = next(j["check"] for j in judges if j["name"] == judge_name)
    wrapped = "def _check(outputs, arguments):\n" + textwrap.indent(check, "    ")
    ns = {"__builtins__": __builtins__}
    exec(compile(wrapped, f"<check:{judge_name}>", "exec"), ns)  # noqa: S102
    return ns["_check"]


def _run(judge_name, outputs):
    """Run a check judge; return (result, the check's locals at return)."""
    fn = _compile(judge_name)
    captured = {}

    def profiler(frame, event, arg):
        if event == "return" and frame.f_code is fn.__code__:
            captured.update(frame.f_locals)

    previous = sys.getprofile()
    sys.setprofile(profiler)
    try:
        result = fn(outputs, {})
    finally:
        sys.setprofile(previous)
    return result, captured


def _md(frontmatter, body=""):
    return "---\n" + yaml.safe_dump(frontmatter, sort_keys=False) + "---\n" + body


def _epic_frontmatter(**extra):
    fm = {
        "epic_id": f"{STRAT}-E001",
        "title": "Add the widget API",
        "parent_strat": STRAT,
        "component": "Widgets",
        "team": "Widget Team",
        "type": "Implementation",
        "priority": "P0",
        "dependencies": [],
        "ai_signals": {f: 0 for f in SCHEMAS["epic-task"]["ai_signals"]["fields"]},
        "ai_implementability": "Medium",
        "ai_implementability_score": 0,
    }
    fm.update(extra)
    return fm


EPIC_BODY = (
    "## Description\n\nAdd the widget API.\n\n"
    "## Scope\n\nThe API only.\n\n"
    "## Acceptance Criteria\n\n- The API responds.\n\n"
    "## HLR Traceability\n\n- HLR-1\n"
)


def _outputs(epic_fm):
    files = {
        f"artifacts/epic-tasks/{STRAT}-decomposition.md": _md({
            "parent_strat": STRAT,
            "epic_count": 1,
            "critical_path_length": 1,
            "decompose_complete": True,
            "revised": False,
        }, "# Decomposition\n"),
        f"artifacts/epic-reviews/{STRAT}-decomp-review.md": _md({
            "strat_id": STRAT,
            "score": 12,
            "pass": True,
            "recommendation": "accept",
            "issues": [],
        }, "# Review\n"),
        f"artifacts/epic-tasks/{STRAT}-E001.md": _md(epic_fm, EPIC_BODY),
        f"artifacts/epic-tasks/{STRAT}-E001-ai-signals.md": "# Signals\n",
    }
    return {"annotations": {"strat_id": STRAT}, "files": files}


@pytest.fixture
def epic_creator_dir(monkeypatch):
    monkeypatch.setenv("EPIC_CREATOR_DIR", str(REPO))
    return REPO


def test_artifact_contract_key_sets_match_schemas(epic_creator_dir):
    _, ns = _run("artifact_contract", {"annotations": {"strat_id": STRAT}, "files": {}})
    epic = SCHEMAS["epic-task"]

    assert ns["EPIC_TOP"] == set(epic)
    assert ns["SUM_TOP"] == set(SCHEMAS["decomp-summary"])
    assert ns["REV_TOP"] == set(SCHEMAS["decomp-review"])
    assert ns["AI_F"] == list(epic["ai_signals"]["fields"])
    assert ns["AI_E"] == {k: v["enum"]
                          for k, v in epic["ai_signals"]["fields"].items()}
    assert ns["INV_F"] == {k: v["enum"]
                           for k, v in epic["investigation_signals"]["fields"].items()}
    assert ns["GFI_F"] == set(epic["gate_failure_impact"]["fields"])
    assert ns["EPIC_REQ_STR"] == [k for k, v in epic.items()
                                  if v.get("required") and v["type"] == "string"]
    for name in ("EPIC_TOP", "SUM_TOP", "REV_TOP", "AI_F", "AI_E", "INV_F", "GFI_F",
                 "EPIC_REQ_STR"):
        assert ns[name], f"{name} derived empty"
    assert {"repository_key", "repository_resolution"} <= ns["EPIC_TOP"]


def test_dag_valid_signal_fields_match_schemas(epic_creator_dir):
    result, ns = _run("dag_valid", {"annotations": {"strat_id": STRAT}, "files": {}})
    epic = SCHEMAS["epic-task"]

    assert result == (False, "no epic files to validate")
    assert ns["AI_FIELDS"] == list(epic["ai_signals"]["fields"])
    assert ns["INV_DOMAIN"] == {k: tuple(v["enum"])
                                for k, v in epic["investigation_signals"]["fields"].items()}
    assert ns["AI_FIELDS"] and ns["INV_DOMAIN"]


def test_dag_valid_still_rejects_out_of_domain_investigation_signal(epic_creator_dir):
    inv = {f: 0 for f in SCHEMAS["epic-task"]["investigation_signals"]["fields"]}
    inv["source_accessibility"] = 5
    fm = _epic_frontmatter(type="Investigation", ai_signals=None,
                           investigation_signals=inv)
    ok, msg = _run("dag_valid", _outputs(fm))[0]
    assert ok is False
    assert "investigation_signals.source_accessibility=5 outside [0, 1]" in msg


def test_no_frozen_key_lists_remain():
    text = EVAL_CONFIG.read_text()
    for frozen in ('"change_specificity", "pattern_precedent"',
                   '"question_specificity": [', '"question_specificity": (',
                   '"epic_id", "title", "parent_strat"',
                   '"decompose_complete", "revised"',
                   '"recommendation", "issues"',
                   '{"action", "fallback_approach"}'):
        assert frozen not in text, f"hand-copied schema list remains: {frozen}"


def test_artifact_contract_accepts_repository_keys(epic_creator_dir):
    ok, msg = _run("artifact_contract", _outputs(_epic_frontmatter()))[0]
    assert ok, msg

    # Repository mode off: agents write both keys as null (issue #101).
    ok, msg = _run("artifact_contract", _outputs(_epic_frontmatter(
        repository_key=None, repository_resolution=None)))[0]
    assert ok, msg


def test_artifact_contract_rejects_out_of_enum_ai_signal(epic_creator_dir):
    fm = _epic_frontmatter()
    fm["ai_signals"]["human_process_gates"] = -2
    ok, msg = _run("artifact_contract", _outputs(fm))[0]
    assert ok is False
    assert "ai_signals.human_process_gates=-2 not in [-1, 0, 1]" in msg


def test_artifact_contract_still_rejects_unknown_key(epic_creator_dir):
    ok, msg = _run("artifact_contract", _outputs(_epic_frontmatter(estimate=3)))[0]
    assert ok is False
    assert "unknown frontmatter key 'estimate'" in msg


def test_artifact_contract_still_rejects_missing_required(epic_creator_dir):
    fm = _epic_frontmatter()
    del fm["team"]
    ok, msg = _run("artifact_contract", _outputs(fm))[0]
    assert ok is False
    assert "missing/blank required 'team'" in msg


def test_artifact_contract_follows_the_tested_revisions_schema(tmp_path, monkeypatch):
    """A schema-key addition needs no eval-config change."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("artifact_utils.py", "repository_paths.py"):
        shutil.copy(REPO / "scripts" / name, scripts / name)
    with open(scripts / "artifact_utils.py", "a") as fh:
        fh.write('\nSCHEMAS["epic-task"]["estimate"] = '
                 '{"type": "int", "required": False, "default": None}\n')
    monkeypatch.setenv("EPIC_CREATOR_DIR", str(tmp_path))

    ok, msg = _run("artifact_contract", _outputs(_epic_frontmatter(estimate=3)))[0]
    assert ok, msg


@pytest.mark.parametrize("judge", ["artifact_contract", "dag_valid"])
@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_epic_creator_dir_fails_loudly(judge, value, monkeypatch):
    if value is None:
        monkeypatch.delenv("EPIC_CREATOR_DIR", raising=False)
    else:
        monkeypatch.setenv("EPIC_CREATOR_DIR", value)
    ok, msg = _run(judge, _outputs(_epic_frontmatter()))[0]
    assert ok is False
    assert "EPIC_CREATOR_DIR is not set" in msg


@pytest.mark.parametrize("judge", ["artifact_contract", "dag_valid"])
def test_wrong_epic_creator_dir_fails_loudly(judge, tmp_path, monkeypatch):
    monkeypatch.setenv("EPIC_CREATOR_DIR", str(tmp_path))
    ok, msg = _run(judge, _outputs(_epic_frontmatter()))[0]
    assert ok is False
    assert "EPIC_CREATOR_DIR" in msg and "artifact_utils.py" in msg


def test_try_judge_defaults_epic_creator_dir(monkeypatch):
    monkeypatch.delenv("EPIC_CREATOR_DIR", raising=False)
    monkeypatch.syspath_prepend(str(REPO / "eval" / "scripts"))
    sys.modules.pop("try_judge", None)
    try:
        import try_judge  # noqa: F401
        assert Path(os.environ["EPIC_CREATOR_DIR"]) == REPO
    finally:
        sys.modules.pop("try_judge", None)
