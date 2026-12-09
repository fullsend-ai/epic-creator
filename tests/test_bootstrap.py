#!/usr/bin/env python3
"""Tests for scripts/bootstrap.sh — the single bootstrap entry point.

Every launcher (the fullsend pre-script, a CI job, a local checkout) calls
this script, so the order of its steps and its skip conditions are part of
the contract: repository mode's sources must load before
fetch-architecture-context.sh links them, and a launcher that already
prepared a step must not have it repeated.
"""
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = REPO_ROOT / "scripts" / "bootstrap.sh"

STUB_RESOLUTION = """\
import sys
args = sys.argv[1:]
if args[:1] == ["flag"]:
    print("on")
elif args[:1] == ["load"]:
    with open("calls.log", "a") as f:
        f.write("load\\n")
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
    # The jsonschema preflight must not depend on this machine's packages.
    env["PYTHONPATH"] = env.get("PYTHONPATH", "")
    result = subprocess.run(["bash", "scripts/bootstrap.sh"], cwd=workdir,
                            env=env, capture_output=True, text=True)
    log = workdir / "calls.log"
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls


def _write_manifest(workdir):
    sources = workdir / "tmp" / "repo-resolution" / "sources"
    sources.mkdir(parents=True)
    (sources / "manifest.json").write_text("{}")


def test_flag_off_skips_the_loader(tmp_path):
    workdir = _checkout(tmp_path)
    result, calls = _run(workdir, {})
    assert result.returncode == 0, result.stderr
    assert calls == ["fetch-architecture-context", "fetch-components"]


def test_repository_mode_loads_sources_before_architecture(tmp_path):
    workdir = _checkout(tmp_path)
    result, calls = _run(workdir, {"EPIC_CREATOR_REPOSITORY_MODE": "true"})
    assert result.returncode == 0, result.stderr
    assert calls == ["load", "fetch-architecture-context", "fetch-components"]


def test_repository_mode_reuses_a_loaded_manifest(tmp_path):
    workdir = _checkout(tmp_path)
    _write_manifest(workdir)
    result, calls = _run(workdir, {"EPIC_CREATOR_REPOSITORY_MODE": "true"})
    assert result.returncode == 0, result.stderr
    assert calls == ["fetch-architecture-context", "fetch-components"]


def test_failed_step_stops_the_bootstrap(tmp_path):
    workdir = _checkout(tmp_path)
    (workdir / "scripts" / "fetch-architecture-context.sh").write_text(
        "#!/usr/bin/env bash\necho fetch-architecture-context >> calls.log\nexit 1\n")
    (workdir / "scripts" / "fetch-architecture-context.sh").chmod(0o755)
    result, calls = _run(workdir, {})
    assert result.returncode != 0
    assert calls == ["fetch-architecture-context"]
