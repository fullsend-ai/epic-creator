#!/usr/bin/env python3
"""Tests for scripts/bootstrap.sh — the single bootstrap entry point.

Every launcher (the fullsend pre-script, a CI job, a local checkout) calls
this script, so the order of its steps and its skip conditions are part of
the contract: repository mode's sources must be ensured before
fetch-architecture-context.sh links them, and a launcher that already
prepared a step must not have it repeated.
"""
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = REPO_ROOT / "scripts" / "bootstrap.sh"

STUB_RESOLUTION = """\
import sys
args = sys.argv[1:]
if args[:1] == ["ensure-loaded"]:
    with open("calls.log", "a") as f:
        f.write("ensure-loaded\\n")
else:
    sys.exit(f"unexpected args: {args}")
"""

STUB_FETCH_ARCH = """\
#!/usr/bin/env bash
echo fetch-architecture-context >> calls.log
"""

STUB_FETCH_COMPONENTS = """\
with open("calls.log", "a") as f:
    f.write("fetch-components\\n")
"""


def _checkout(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "bootstrap.sh").write_text(BOOTSTRAP.read_text())
    (scripts / "repository_resolution.py").write_text(STUB_RESOLUTION)
    (scripts / "fetch-architecture-context.sh").write_text(STUB_FETCH_ARCH)
    (scripts / "fetch-architecture-context.sh").chmod(0o755)
    (scripts / "fetch_components.py").write_text(STUB_FETCH_COMPONENTS)
    return tmp_path


def _run(workdir, env_extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("EPIC_")}
    env.update(env_extra)
    result = subprocess.run(["bash", "scripts/bootstrap.sh"], cwd=workdir,
                            env=env, capture_output=True, text=True)
    log = workdir / "calls.log"
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls


def test_flag_off_skips_the_loader(tmp_path):
    workdir = _checkout(tmp_path)
    result, calls = _run(workdir, {})
    assert result.returncode == 0, result.stderr
    assert calls == ["fetch-architecture-context", "fetch-components"]


def test_explicit_false_does_not_touch_the_resolver(tmp_path):
    """An explicitly disabled mode must not import the resolver (it needs
    PyYAML); the stub exits nonzero on any unexpected call, so a pass here
    proves no resolver command ran."""
    workdir = _checkout(tmp_path)
    result, calls = _run(workdir, {"EPIC_CREATOR_REPOSITORY_MODE": "false"})
    assert result.returncode == 0, result.stderr
    assert calls == ["fetch-architecture-context", "fetch-components"]


def test_repository_mode_ensures_sources_before_architecture(tmp_path):
    workdir = _checkout(tmp_path)
    result, calls = _run(workdir, {"EPIC_CREATOR_REPOSITORY_MODE": "true"})
    assert result.returncode == 0, result.stderr
    assert calls == ["ensure-loaded", "fetch-architecture-context",
                     "fetch-components"]


def test_repository_mode_with_skip_bootstrap_leaves_sources_to_the_launcher(
        tmp_path):
    """EPIC_SKIP_BOOTSTRAP means a launcher already prepared the inputs (the
    fullsend pre-script, whose sandbox has no network) — never reload there."""
    workdir = _checkout(tmp_path)
    result, calls = _run(workdir, {"EPIC_CREATOR_REPOSITORY_MODE": "true",
                                   "EPIC_SKIP_BOOTSTRAP": "1"})
    assert result.returncode == 0, result.stderr
    assert calls == ["fetch-architecture-context", "fetch-components"]


def test_malformed_flag_fails_before_any_step(tmp_path):
    workdir = _checkout(tmp_path)
    result, calls = _run(workdir, {"EPIC_CREATOR_REPOSITORY_MODE": "yes"})
    assert result.returncode != 0
    assert "must be 'true' or 'false'" in result.stderr
    assert calls == []


def test_failed_step_stops_the_bootstrap(tmp_path):
    workdir = _checkout(tmp_path)
    (workdir / "scripts" / "fetch-architecture-context.sh").write_text(
        "#!/usr/bin/env bash\necho fetch-architecture-context >> calls.log\nexit 1\n")
    (workdir / "scripts" / "fetch-architecture-context.sh").chmod(0o755)
    result, calls = _run(workdir, {})
    assert result.returncode != 0
    assert calls == ["fetch-architecture-context"]
