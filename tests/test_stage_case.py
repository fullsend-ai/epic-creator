#!/usr/bin/env python3
"""Tests for eval/scripts/stage-case.sh — the eval's before_each staging hook.

The pipeline resolves workloads/ (the registry and every POLICY_FILE) relative
to the case workspace, but the harness only symlinks scripts/, skills/,
CLAUDE.md and .claude/* into it. Without the hook staging workloads/, every
case decomposes without the policy that defines the judged artifact contract.
"""
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
STAGE_CASE = REPO_ROOT / "eval" / "scripts" / "stage-case.sh"
POLICY = Path("workloads/policies/rhai/v1/decompose.md")


def _project(tmp_path, with_workloads=True):
    root = tmp_path / "root"
    for name in ("scripts", "skills"):
        (root / name).mkdir(parents=True)
        (root / name / "x.txt").write_text(name)
    (root / "CLAUDE.md").write_text("claude")
    if with_workloads:
        (root / POLICY).parent.mkdir(parents=True)
        (root / POLICY).write_text("policy")
        (root / POLICY.parent / "artifacts.md").write_text("artifacts")
    return root


def _workspace(tmp_path, root):
    ws = tmp_path / "ws"
    (ws / ".context").mkdir(parents=True)
    (ws / ".context" / "rhai-components.txt").write_text("comp\n")
    (ws / "artifacts" / "strat-tasks").mkdir(parents=True)
    (ws / "input.yaml").write_text("strat_id: RHAISTRAT-9001\n")
    for name in ("scripts", "skills", "CLAUDE.md"):
        (ws / name).symlink_to(root / name)
    return ws


def _run(root, ws):
    env = {k: v for k, v in os.environ.items()
           if k not in ("AGENT_EVAL_PROJECT_ROOT", "CASE_WORKSPACE", "CASE_ID")}
    env.update(AGENT_EVAL_PROJECT_ROOT=str(root), CASE_WORKSPACE=str(ws),
               CASE_ID="case-test")
    return subprocess.run(["bash", str(STAGE_CASE)], env=env,
                          capture_output=True, text=True)


def test_workloads_copied_as_real_directory(tmp_path):
    root = _project(tmp_path)
    ws = _workspace(tmp_path, root)
    r = _run(root, ws)
    assert r.returncode == 0, r.stderr
    assert (ws / "workloads").is_dir()
    assert not (ws / "workloads").is_symlink()
    assert (ws / POLICY).read_text() == "policy"
    assert (ws / POLICY.parent / "artifacts.md").read_text() == "artifacts"


def test_workspace_writes_do_not_reach_project(tmp_path):
    root = _project(tmp_path)
    ws = _workspace(tmp_path, root)
    assert _run(root, ws).returncode == 0
    (ws / POLICY).write_text("changed")
    assert (root / POLICY).read_text() == "policy"


def test_symlinked_workloads_replaced_with_copy(tmp_path):
    root = _project(tmp_path)
    ws = _workspace(tmp_path, root)
    (ws / "workloads").symlink_to(root / "workloads")
    r = _run(root, ws)
    assert r.returncode == 0, r.stderr
    assert not (ws / "workloads").is_symlink()
    assert (ws / POLICY).read_text() == "policy"


def test_case_provided_workloads_not_overwritten(tmp_path):
    root = _project(tmp_path)
    ws = _workspace(tmp_path, root)
    (ws / POLICY).parent.mkdir(parents=True)
    (ws / POLICY).write_text("case policy")
    r = _run(root, ws)
    assert r.returncode == 0, r.stderr
    assert (ws / POLICY).read_text() == "case policy"


def test_missing_workloads_fails_loudly(tmp_path):
    root = _project(tmp_path, with_workloads=False)
    ws = _workspace(tmp_path, root)
    r = _run(root, ws)
    assert r.returncode != 0
    assert f"MISSING {POLICY}" in r.stderr
