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


def _run(root, ws, path_prefix=None):
    env = {k: v for k, v in os.environ.items()
           if k not in ("AGENT_EVAL_PROJECT_ROOT", "CASE_WORKSPACE", "CASE_ID")}
    if path_prefix is not None:
        env["PATH"] = f"{path_prefix}{os.pathsep}{env.get('PATH', '')}"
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


def test_workloads_copy_is_complete(tmp_path):
    """Every file in the project's workloads/ lands in the workspace.

    The completeness gate is generic, not a hardcoded file list, so a second
    (future) workload — Forge here — is staged and verified without touching
    the hook. load_registry reads every workload's files at run entry, so the
    whole tree is a runtime dependency of every case.
    """
    root = _project(tmp_path)
    forge = root / "workloads" / "policies" / "forge" / "v1"
    forge.mkdir(parents=True)
    (forge / "decompose.md").write_text("forge policy")
    (root / "workloads" / "forge-widget.yaml").write_text("id: forge-widget\n")
    ws = _workspace(tmp_path, root)
    r = _run(root, ws)
    assert r.returncode == 0, r.stderr
    source = {p.relative_to(root / "workloads")
              for p in (root / "workloads").rglob("*") if p.is_file()}
    staged = {p.relative_to(ws / "workloads")
              for p in (ws / "workloads").rglob("*") if p.is_file()}
    assert staged == source
    assert (ws / "workloads" / "policies" / "forge" / "v1"
            / "decompose.md").read_text() == "forge policy"


def test_partial_copy_fails_loudly_even_though_canary_present(tmp_path):
    """A truncated copy that happens to include the canary file must still fail.

    The per-file canary (decompose.md) alone cannot catch a partial copy —
    parity against the source tree can, and does, before any agent runs.
    """
    root = _project(tmp_path)
    ws = _workspace(tmp_path, root)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    # cp -R <src> workloads -> copy ONLY the canary file; everything else
    # delegates to the real cp so the rest of the hook behaves normally.
    (fake_bin / "cp").write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$3" = "workloads" ]; then\n'
        "  mkdir -p workloads/policies/rhai/v1\n"
        '  /usr/bin/cp "$2/policies/rhai/v1/decompose.md" '
        "workloads/policies/rhai/v1/decompose.md\n"
        "else\n"
        '  exec /usr/bin/cp "$@"\n'
        "fi\n"
    )
    (fake_bin / "cp").chmod(0o755)
    r = _run(root, ws, path_prefix=str(fake_bin))
    assert r.returncode != 0
    assert "workloads copy incomplete" in r.stderr
    # and the canary alone would have passed:
    assert (ws / POLICY).exists()
