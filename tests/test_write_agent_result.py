"""Tests for scripts/write_agent_result.py."""
import json
import os
import subprocess
import sys

SCRATCH = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(SCRATCH, "scripts", "write_agent_result.py")


def _run(cwd, args=(), env=None):
    full_env = dict(os.environ)
    full_env.setdefault("FULLSEND_TASK", "/epic-decompose")
    if env:
        full_env.update(env)
    return subprocess.run(
        [sys.executable, SCRIPT, *args], cwd=cwd, env=full_env,
        capture_output=True, text=True)


def _write_state(tmp_path, phase):
    (tmp_path / "tmp").mkdir(exist_ok=True)
    (tmp_path / "tmp/pipeline-state.yaml").write_text(f"phase: {phase}\n")


def _out(tmp_path):
    path = tmp_path / "agent-result.json"
    if not path.exists():
        path = tmp_path / "out" / "agent-result.json"
    return json.load(open(path))


def test_failed_state_produces_failed_result(tmp_path):
    _write_state(tmp_path, "REVIEW_DECOMP")
    result = _run(tmp_path, env={"FULLSEND_OUTPUT_DIR": str(tmp_path / "out")})
    assert result.returncode == 0, result.stderr
    out = _out(tmp_path)
    assert out["action"] == "failed"
    assert "phase=REVIEW_DECOMP" in out["summary"]


def test_missing_state_writes_failed_result(tmp_path):
    result = _run(tmp_path, env={"FULLSEND_OUTPUT_DIR": str(tmp_path / "out")})
    assert result.returncode == 0, result.stderr
    out = _out(tmp_path)
    assert out["action"] == "failed"
    assert "No pipeline state" in out["summary"]


def test_empty_task_writes_failed_result(tmp_path):
    _write_state(tmp_path, "DONE")
    result = _run(tmp_path, env={"FULLSEND_TASK": "",
                                  "FULLSEND_OUTPUT_DIR": str(tmp_path / "out")})
    assert result.returncode == 0, result.stderr
    out = _out(tmp_path)
    assert out["action"] == "failed"
    assert out["summary"]




def test_malformed_state_writes_failed_result_and_completes(tmp_path):
    (tmp_path / "tmp").mkdir(exist_ok=True)
    (tmp_path / "tmp/pipeline-state.yaml").write_text("phase: [broken\n  state\n")
    result = _run(tmp_path, env={"FULLSEND_OUTPUT_DIR": str(tmp_path / "out")})
    assert result.returncode == 0, result.stderr
    out = _out(tmp_path)
    assert out["action"] == "failed"
    assert out["errors"]


def test_output_conforms_to_result_schema(tmp_path):
    _write_state(tmp_path, "DONE")
    result = _run(tmp_path, env={"FULLSEND_OUTPUT_DIR": str(tmp_path / "out")})
    assert result.returncode == 0, result.stderr
    out = _out(tmp_path)
    schema_path = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), ".fullsend/epic-creator/result.schema.json")
    schema = json.load(open(schema_path))
    import jsonschema
    jsonschema.validate(out, schema)


def test_output_dir_defaults_to_cwd(tmp_path):
    _write_state(tmp_path, "DONE")
    env = dict(os.environ)
    env["FULLSEND_TASK"] = "/epic-decompose"
    env.pop("FULLSEND_OUTPUT_DIR", None)
    result = subprocess.run(
        [sys.executable, SCRIPT], cwd=tmp_path, env=env,
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "agent-result.json").exists()
