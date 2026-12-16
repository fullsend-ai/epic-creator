import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
FULLSEND = ROOT / ".fullsend"
PACKAGE_CONFIG = yaml.safe_load(
    (FULLSEND / "config.yaml").read_text(encoding="utf-8")
)
EPIC_AGENT = next(
    agent for agent in PACKAGE_CONFIG["agents"]
    if agent.get("name") == "epic-creator"
    or Path(agent.get("source", "")).stem == "epic-creator"
)
HARNESS = yaml.safe_load(
    (FULLSEND / EPIC_AGENT["source"]).read_text(encoding="utf-8")
)
SCHEMA = FULLSEND / HARNESS["validation_loop"]["schema"]
VALIDATOR = FULLSEND / HARNESS["validation_loop"]["script"]
PRE = FULLSEND / HARNESS["pre_script"]
POST = FULLSEND / HARNESS["post_script"]
RUN_START = "2026-10-20T00:00:00Z"
STRAT_ID = "RHAISTRAT-9002"
RUN_REPORT = Path(f"artifacts/decompose-runs/{RUN_START.replace(':', '-')}.yaml")


def _environment(tmp_path, **extra):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "LANG": "C",
    }
    env.update({key: str(value) for key, value in extra.items()})
    return env


def _fixture(iteration, *, phase="DONE", report=True):
    output = iteration / "output"
    output.mkdir(parents=True)
    (output / "agent-result.json").write_text(
        json.dumps({
            "action": "completed",
            "pipeline": "epic-decompose",
            "summary": "Synthetic completed run",
            "errors": [],
        }) + "\n",
        encoding="utf-8",
    )
    repo = iteration.parent / "source-repo"
    (repo / "tmp").mkdir(parents=True)
    (repo / "tmp" / "pipeline-state.yaml").write_text(
        yaml.safe_dump({"phase": phase, "start_time": RUN_START}), encoding="utf-8"
    )
    (repo / "tmp" / "pipeline-all-ids.txt").write_text(
        f"{STRAT_ID}\n", encoding="utf-8")
    runs = repo / "artifacts" / "decompose-runs"
    runs.mkdir(parents=True)
    for directory, name, data in (
        ("epic-tasks", f"{STRAT_ID}-decomposition.md", {"epic_count": 7}),
        ("epic-reviews", f"{STRAT_ID}-decomp-review.md",
         {"score": 12, "pass": False}),
    ):
        (repo / "artifacts" / directory).mkdir()
        (repo / "artifacts" / directory / name).write_text(
            "---\n" + yaml.safe_dump(data) + "---\nbody\n", encoding="utf-8")
    # The publish-side count gate (#85) requires the tree to carry the
    # claimed epics, so the fixture must write them.
    for i in range(1, 8):
        (repo / "artifacts" / "epic-tasks"
         / f"{STRAT_ID}-E{i:03d}.md").write_text(
            "---\n" + yaml.safe_dump({"epic_id": f"{STRAT_ID}-E{i:03d}"})
            + "---\nbody\n", encoding="utf-8")
    if report:
        (repo / RUN_REPORT).write_text(
            "review:\n  pass: false\n", encoding="utf-8"
        )
    return output, repo


def _run_validator(iteration, repo=None, **extra):
    values = {"FULLSEND_OUTPUT_SCHEMA": SCHEMA, **extra}
    if repo is not None:
        values["TARGET_REPO_DIR"] = repo
    return subprocess.run(
        ["bash", str(VALIDATOR)],
        cwd=iteration,
        env=_environment(iteration, **values),
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_package_configuration():
    sandbox_env = HARNESS["env"]["sandbox"]
    runner_env = HARNESS["env"]["runner"]
    assert HARNESS["model"] == sandbox_env["CLAUDE_CODE_SUBAGENT_MODEL"]
    assert runner_env["JIRA_TOKEN"] == "${JIRA_TOKEN}"
    assert "JIRA_TOKEN" not in sandbox_env
    profiles = [
        yaml.safe_load((FULLSEND / path).read_text(encoding="utf-8"))
        for path in HARNESS["openshell"]["profiles"]
    ]
    jira_profile = next(
        profile for profile in profiles
        if any(
            "JIRA_TOKEN" in credential.get("env_vars", [])
            for credential in profile.get("credentials", [])
        )
    )
    credential = next(
        credential for credential in jira_profile["credentials"]
        if "JIRA_TOKEN" in credential.get("env_vars", [])
    )
    assert credential["required"] is True
    assert jira_profile["endpoints"]
    assert all(
        endpoint["access"] == "read-only"
        and endpoint["enforcement"] == "enforce"
        for endpoint in jira_profile["endpoints"]
    )

    providers = [
        yaml.safe_load((FULLSEND / path).read_text(encoding="utf-8"))
        for path in HARNESS["providers"]
        if (FULLSEND / path).is_file()
    ]
    jira_provider = next(
        provider for provider in providers
        if provider.get("type") == jira_profile["id"]
    )
    assert "JIRA_TOKEN" in jira_provider["credentials"]


def test_preflight_checks_yaml_with_the_isolated_publisher_interpreter(tmp_path):
    """The post-script publisher runs `python3 -I`; preflight must match it."""
    command = HARNESS["validation_loop"]["preflight_check"]
    assert "'-I'" in command or " -I " in command
    # A PYTHONPATH-only yaml is invisible to `python3 -I`, so it must not
    # satisfy (or break) the preflight either: the real PyYAML is what counts.
    (tmp_path / "yaml.py").write_text("raise ImportError('poisoned')\n")
    env = _environment(tmp_path, PYTHONPATH=str(tmp_path))
    env["PATH"] = f"{Path(sys.executable).parent}:{env['PATH']}"
    result = subprocess.run(command, shell=True, env=env, cwd=tmp_path,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_validator_accepts_completed_run_with_failed_business_review(tmp_path):
    iteration = tmp_path / "iteration-1"
    output, repo = _fixture(iteration)
    result = _run_validator(iteration, repo)
    assert result.returncode == 0, result.stderr + result.stdout
    assert sorted(path.name for path in output.iterdir()) == ["agent-result.json"]


@pytest.mark.parametrize("case", ["older-report", "dotfile", "empty-current-report"])
def test_validator_requires_nonempty_current_run_report(tmp_path, case):
    iteration = tmp_path / "iteration-1"
    _, repo = _fixture(iteration, report=False)
    runs = repo / "artifacts/decompose-runs"
    if case == "older-report":
        (runs / "2026-10-19T00-00-00Z.yaml").write_text("previous run\n")
    elif case == "dotfile":
        (runs / ".placeholder").write_text("not a report\n")
    else:
        (repo / RUN_REPORT).touch()
    result = _run_validator(iteration, repo)
    assert result.returncode != 0


@pytest.mark.parametrize("start_time", [
    None, "", "not-a-timestamp", "../../outside", 42,
    "2026-02-30T00:00:00Z", "2026-10-20T00:00:00+00:00",
])
def test_validator_rejects_missing_or_invalid_run_start(tmp_path, start_time):
    iteration = tmp_path / "iteration-1"
    _, repo = _fixture(iteration)
    state = {"phase": "DONE"}
    if start_time is not None:
        state["start_time"] = start_time
    (repo / "tmp/pipeline-state.yaml").write_text(yaml.safe_dump(state))
    result = _run_validator(iteration, repo)
    assert result.returncode != 0


@pytest.mark.parametrize("value", [f"'{RUN_START}", f'{RUN_START}"', f"'{RUN_START}\""])
def test_validator_rejects_unpaired_timestamp_quotes(tmp_path, value):
    iteration = tmp_path / "iteration-1"
    _, repo = _fixture(iteration)
    (repo / "tmp/pipeline-state.yaml").write_text(f"phase: DONE\nstart_time: {value}\n")
    assert _run_validator(iteration, repo).returncode != 0


def test_validator_rejects_duplicate_run_start(tmp_path):
    iteration = tmp_path / "iteration-1"
    _, repo = _fixture(iteration)
    (repo / "tmp/pipeline-state.yaml").write_text(
        f"phase: DONE\nstart_time: '{RUN_START}'\nstart_time: '{RUN_START}'\n"
    )
    assert _run_validator(iteration, repo).returncode != 0


def test_validator_rejects_invalid_result_json(tmp_path):
    iteration = tmp_path / "iteration-1"
    output, repo = _fixture(iteration)
    (output / "agent-result.json").write_text("{not json\n", encoding="utf-8")
    result = _run_validator(iteration, repo)
    assert result.returncode != 0


@pytest.mark.parametrize(("field", "value"), [
    ("pipeline", "wrong"),
    ("action", "failed"),
])
def test_validator_rejects_wrong_result_contract(tmp_path, field, value):
    iteration = tmp_path / "iteration-1"
    output, repo = _fixture(iteration)
    result_file = output / "agent-result.json"
    data = json.loads(result_file.read_text(encoding="utf-8"))
    data[field] = value
    result_file.write_text(json.dumps(data) + "\n", encoding="utf-8")
    result = _run_validator(iteration, repo)
    assert result.returncode != 0


@pytest.mark.parametrize("missing", ["result-file", "output-directory", "pipeline-state"])
def test_validator_rejects_missing_run_files_or_directories(tmp_path, missing):
    iteration = tmp_path / "iteration-1"
    output, repo = _fixture(iteration)
    if missing == "result-file":
        (output / "agent-result.json").unlink()
    elif missing == "output-directory":
        shutil.rmtree(output)
    else:
        (repo / "tmp" / "pipeline-state.yaml").unlink()
    result = _run_validator(iteration, repo)
    assert result.returncode != 0


def test_validator_rejects_missing_target_repository(tmp_path):
    iteration = tmp_path / "iteration-1"
    _fixture(iteration)
    result = _run_validator(iteration)
    assert result.returncode != 0


def test_validator_rejects_unfinished_run_phase(tmp_path):
    iteration = tmp_path / "iteration-1"
    _, repo = _fixture(iteration, phase="DECOMPOSE")
    result = _run_validator(iteration, repo)
    assert result.returncode != 0


def test_validator_rejects_empty_report_directory(tmp_path):
    iteration = tmp_path / "iteration-1"
    _, repo = _fixture(iteration, report=False)
    result = _run_validator(iteration, repo)
    assert result.returncode != 0


@pytest.mark.parametrize("unsafe_kind", ["symlink", "fifo"])
def test_validator_rejects_unsafe_result_file_without_blocking(tmp_path, unsafe_kind):
    iteration = tmp_path / "iteration-1"
    output, repo = _fixture(iteration)
    result_file = output / "agent-result.json"
    result_file.unlink()
    if unsafe_kind == "symlink":
        private_file = tmp_path / "private.json"
        private_file.write_text("{}\n", encoding="utf-8")
        result_file.symlink_to(private_file)
    else:
        os.mkfifo(result_file)
    assert _run_validator(iteration, repo).returncode != 0


@pytest.mark.parametrize("unsafe_kind", ["symlink", "fifo"])
@pytest.mark.parametrize("payload_dir", ["artifacts", "tmp"])
def test_validator_rejects_unsafe_payload_entries(tmp_path, unsafe_kind, payload_dir):
    iteration = tmp_path / "iteration-1"
    _, repo = _fixture(iteration)
    directory = repo / payload_dir
    if unsafe_kind == "symlink":
        private_file = tmp_path / "private-payload"
        private_file.write_text("private\n", encoding="utf-8")
        (directory / "untrusted").symlink_to(private_file)
    else:
        os.mkfifo(directory / "untrusted")
    assert _run_validator(iteration, repo).returncode != 0


def _post(iteration, output, repo, target, *, path=None):
    env = _environment(
        iteration,
        FULLSEND_VALIDATED_ITERATION_DIR=output,
        REPO_DIR=repo,
        TARGET_REPO_DIR=target,
    )
    if path is not None:
        env["PATH"] = path
    return subprocess.run(
        ["bash", str(POST)], cwd=iteration, env=env,
        capture_output=True, text=True, timeout=10,
    )


def _disposable_target(path):
    path.mkdir()
    (path / "keep.txt").write_text("preserve\n", encoding="utf-8")
    (path / "artifacts").mkdir()
    (path / "artifacts" / "old.txt").write_text("replace\n", encoding="utf-8")
    (path / "tmp").mkdir()
    (path / "tmp" / "old.txt").write_text("replace\n", encoding="utf-8")
    return path


def test_post_copies_validated_repository_trees_to_disposable_target(tmp_path):
    iteration = tmp_path / "iteration-1"
    output, repo = _fixture(iteration)
    assert _run_validator(iteration, repo).returncode == 0
    target = _disposable_target(tmp_path / "disposable")
    result = _post(iteration, output, repo, target)
    assert result.returncode == 0, result.stderr + result.stdout
    report = RUN_REPORT
    state = Path("tmp/pipeline-state.yaml")
    assert (target / state).read_bytes() == (repo / state).read_bytes()
    # The post-script regenerates the report from the copied artifacts.
    published = yaml.safe_load((target / report).read_text(encoding="utf-8"))
    assert published["results"] == [
        {"strat_id": STRAT_ID, "status": "failed", "epic_count": 7, "score": 12}
    ]
    assert not (target / "artifacts" / "old.txt").exists()
    assert not (target / "tmp" / "old.txt").exists()
    assert (target / "keep.txt").read_text(encoding="utf-8") == "preserve\n"
    assert not (target / "agent-result.json").exists()
    assert sorted(path.name for path in output.iterdir()) == ["agent-result.json"]
    assert (repo / report).is_file()


def test_post_copy_failure_propagates_without_claiming_rollback(tmp_path):
    iteration = tmp_path / "iteration-1"
    output, repo = _fixture(iteration)
    assert _run_validator(iteration, repo).returncode == 0
    target = _disposable_target(tmp_path / "disposable")
    stub_dir = tmp_path / "stub-bin"
    stub_dir.mkdir()
    stub = stub_dir / "cp"
    stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    stub.chmod(0o755)
    result = _post(
        iteration, output, repo, target,
        path=f"{stub_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
    )
    assert result.returncode != 0
    assert (target / "keep.txt").read_text(encoding="utf-8") == "preserve\n"
    assert (repo / RUN_REPORT).is_file()


def test_post_swap_failure_stops_copyback(tmp_path):
    iteration = tmp_path / "iteration-1"
    output, repo = _fixture(iteration)
    target = _disposable_target(tmp_path / "target")
    result = subprocess.run(
        ["bash", "-c", 'mv() { return 1; }; source "$1"', "_", str(POST)],
        cwd=iteration,
        env=_environment(
            tmp_path, FULLSEND_VALIDATED_ITERATION_DIR=output,
            REPO_DIR=repo, TARGET_REPO_DIR=target,
        ),
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode != 0
    assert (target / "tmp/old.txt").read_text() == "replace\n"
    assert (target / "artifacts/old.txt").read_text() == "replace\n"
    assert not (target / RUN_REPORT).exists()


def _run_post_with_mv(tmp_path, mv_function):
    iteration = tmp_path / "iteration-1"
    output, repo = _fixture(iteration)
    target = _disposable_target(tmp_path / "target")
    result = subprocess.run(
        ["bash", "-c", f'{mv_function}; source "$1"', "_", str(POST)],
        cwd=iteration,
        env=_environment(
            tmp_path, FULLSEND_VALIDATED_ITERATION_DIR=output,
            REPO_DIR=repo, TARGET_REPO_DIR=target,
        ),
        capture_output=True, text=True, timeout=10,
    )
    return target, result


def test_post_failed_rollback_keeps_previous_trees_for_recovery(tmp_path):
    # Allow the first rename (moving tmp/ aside), then fail installation and
    # the restoring rename. The only copy of the old tmp/ must survive.
    target, result = _run_post_with_mv(
        tmp_path,
        'MV_CALLS=0; mv() { MV_CALLS=$((MV_CALLS+1)); '
        'if [ "$MV_CALLS" -le 1 ]; then command mv "$@"; '
        'else return 1; fi; }',
    )
    assert result.returncode != 0
    assert "rollback failed" in result.stderr
    backups = list(target.glob(".epic-creator-stage.*/old/tmp/old.txt"))
    assert len(backups) == 1
    assert backups[0].read_text() == "replace\n"


def test_post_successful_rollback_removes_staging_directory(tmp_path):
    # Fail only the installation rename: rollback restores the old trees and
    # the staging directory is then deleted.
    target, result = _run_post_with_mv(
        tmp_path,
        'mv() { case "$1" in -- ) case "$2" in */new/*) return 1;; esac;; esac; '
        'command mv "$@"; }',
    )
    assert result.returncode != 0
    assert "rollback failed" not in result.stderr
    assert (target / "tmp/old.txt").read_text() == "replace\n"
    assert (target / "artifacts/old.txt").read_text() == "replace\n"
    assert not list(target.glob(".epic-creator-stage.*"))


@pytest.mark.parametrize("variable", [
    "TARGET_REPO_DIR", "FULLSEND_VALIDATED_ITERATION_DIR", "REPO_DIR",
])
@pytest.mark.parametrize("empty", [False, True])
def test_post_rejects_missing_or_empty_required_paths(tmp_path, variable, empty):
    iteration = tmp_path / "iteration-1"
    output, repo = _fixture(iteration)
    target = _disposable_target(tmp_path / "target")
    env = _environment(
        tmp_path, FULLSEND_VALIDATED_ITERATION_DIR=output,
        REPO_DIR=repo, TARGET_REPO_DIR=target,
    )
    if empty:
        env[variable] = ""
    else:
        env.pop(variable)
    result = subprocess.run(
        ["bash", "-c", 'rm() { echo DELETE_CALLED >&2; return 99; }; source "$1"',
         "_", str(POST)],
        cwd=iteration, env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode != 0
    assert variable in result.stderr
    assert "DELETE_CALLED" not in result.stderr
    assert (target / "tmp/old.txt").is_file()
    assert (target / "artifacts/old.txt").is_file()


@pytest.mark.parametrize(
    ("skip_flags", "expected_env"),
    [({}, "unset unset"), ({
        "EPIC_SKIP_BOOTSTRAP": "1",
        "EPIC_SKIP_COMPONENT_FETCH": "1",
    }, "1 1")],
)
def test_pre_runs_only_target_bootstrap_scripts(tmp_path, skip_flags, expected_env):
    checkout = tmp_path / "checkout"
    scripts = checkout / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "fetch-architecture-context.sh").write_text(
        "#!/usr/bin/env bash\n"
        "touch architecture-called\n"
        "printf '%s %s\\n' \"${EPIC_SKIP_BOOTSTRAP-unset}\" "
        "\"${EPIC_SKIP_COMPONENT_FETCH-unset}\" > architecture-env\n",
        encoding="utf-8",
    )
    (scripts / "fetch_components.py").write_text(
        "import os\n"
        "from pathlib import Path\n"
        "Path('components-called').touch()\n"
        "Path('components-env').write_text(\n"
        "    f\"{os.environ.get('EPIC_SKIP_BOOTSTRAP', 'unset')} \"\n"
        "    f\"{os.environ.get('EPIC_SKIP_COMPONENT_FETCH', 'unset')}\")\n",
        encoding="utf-8",
    )
    shutil.copy(ROOT / "scripts" / "bootstrap.sh",
                scripts / "bootstrap.sh")
    result = subprocess.run(
        ["bash", str(PRE)], cwd=tmp_path,
        env=_environment(tmp_path, TARGET_REPO_DIR=checkout, **skip_flags),
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert (checkout / "architecture-called").is_file()
    assert (checkout / "components-called").is_file()
    assert (checkout / "architecture-env").read_text().strip() == expected_env
    assert (checkout / "components-env").read_text() == expected_env
    missing = subprocess.run(
        ["bash", str(PRE)], cwd=tmp_path, env=_environment(tmp_path),
        capture_output=True, text=True, timeout=10,
    )
    assert missing.returncode != 0


def test_sandbox_bootstrap_reuses_prepared_inputs(tmp_path):
    checkout = tmp_path / "checkout"
    scripts = checkout / "scripts"
    scripts.mkdir(parents=True)
    for name in (
        "bootstrap.sh", "fetch-architecture-context.sh", "fetch_components.py",
        "jira_utils.py",
    ):
        shutil.copy2(ROOT / "scripts" / name, scripts / name)

    context = checkout / ".context"
    architecture = context / "architecture-context"
    architecture.mkdir(parents=True)
    architecture_sentinel = architecture / "sentinel.txt"
    architecture_sentinel.write_text("prepared architecture\n", encoding="utf-8")
    components = context / "rhai-components.txt"
    components.write_text("Prepared Component\n", encoding="utf-8")

    stub_dir = tmp_path / "stub-bin"
    stub_dir.mkdir()
    network_attempts = tmp_path / "network-attempts"
    for name in ("curl", "git"):
        stub = stub_dir / name
        stub.write_text(
            "#!/bin/sh\n"
            "printf '%s %s\\n' \"$0\" \"$*\" >> \"$NETWORK_ATTEMPTS\"\n"
            "exit 99\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)

    sandbox_env = {key: str(value) for key, value in HARNESS["env"]["sandbox"].items()}
    sandbox_env.pop("JIRA_TOKEN", None)
    sandbox_env["PATH"] = os.pathsep.join((str(stub_dir), os.environ.get("PATH", "")))
    sandbox_env["NETWORK_ATTEMPTS"] = str(network_attempts)
    env = _environment(tmp_path, **sandbox_env)

    # The sandbox runs the same entry point a launcher does; the skip flags in
    # the harness env are what make it reuse the prepared inputs offline.
    bootstrap_result = subprocess.run(
        ["bash", str(scripts / "bootstrap.sh")],
        cwd=checkout, env=env, capture_output=True, text=True, timeout=10,
    )

    assert bootstrap_result.returncode == 0, bootstrap_result.stderr
    assert architecture_sentinel.read_text(encoding="utf-8") == "prepared architecture\n"
    assert components.read_text(encoding="utf-8") == "Prepared Component\n"
    assert not network_attempts.exists()


def test_repository_skill_layout():
    repo = ROOT.resolve()
    skills = [
        ROOT / ".agents/skills/epic-decompose",
        ROOT / "skills/epic-decompose",
        ROOT / ".claude/skills/epic-decompose",
    ]
    for relative in (
        "SKILL.md",
        "prompts/fetch-agent.md",
        "prompts/decompose-agent.md",
        "prompts/review-agent.md",
        "prompts/revise-agent.md",
    ):
        assets = [(skill / relative).resolve() for skill in skills]
        assert all(repo in asset.parents for asset in assets)
        assert len({asset.read_bytes() for asset in assets}) == 1


def test_production_harness_pins_blocking_enforcement():
    """#85: the production sandbox env must carry the blocking knob and the
    cap. Only the eval child was pinned before; deleting these keys from
    the composed base would have stayed green (council review on a69b168)."""
    sandbox = HARNESS["env"]["sandbox"]
    assert sandbox["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"
    assert sandbox["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] == "20"


def test_settings_env_pins_blocking_enforcement():
    """#85: the legacy claude-direct runner's enforcement point is
    .claude/settings.json inside the clone; pin that it parses and
    carries the knob and cap."""
    config = json.loads((ROOT / ".claude" / "settings.json").read_text())
    env = config["env"]
    assert env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"
    assert env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] == "20"


def test_native_eval_yaml_pins_blocking_enforcement():
    """#85 (qodo): the native claude-code eval leg generates per-case
    settings.json files that do not inherit this repo's .claude/settings.json
    env block, so blocking dispatch must be injected via execution.env —
    otherwise the native leg runs an unenforced dispatcher. Keep both the
    background knob and the concurrency cap pinned here."""
    config = yaml.safe_load((ROOT / "eval" / "epic-decompose.yaml").read_text())
    env = config["execution"]["env"]
    assert env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"
    assert env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] == "20"


def test_blocking_protocol_prose_pins():
    """#85: the load-bearing prose must never quietly regress. The judge
    suite catches this only on-demand; these pins make CI fail first.
    Minimal string pins only — wider phrase-matching would be brittle."""
    for path in [ROOT / "CLAUDE.md", *(ROOT / "skills").rglob("*")]:
        if path.is_file() and path.suffix in (".md", ".txt", ".yaml", ".yml"):
            assert "wait-for-wave" not in path.read_text(encoding="utf-8"), path
    prompts_dir = ROOT / "skills" / "epic-decompose" / "prompts"
    assert sorted(p.name for p in prompts_dir.glob("*.md")) == [
        "decompose-agent.md", "fetch-agent.md", "resolve-agent.md",
        "review-agent.md", "revise-agent.md"]
    for prompt in prompts_dir.glob("*.md"):
        assert "DONE" not in prompt.read_text(encoding="utf-8"), prompt
    # #104 (case-009): the dispatch contract — blocking Agent calls as the
    # barrier, next-action as the loop driver, quality bar for inline work.
    # The unconditional never-inline rule is gone (the production contract is
    # artifact quality, authorship is not judged); the blocking mechanics and
    # the quality framing are pinned so they cannot quietly regress.
    skill = (ROOT / "skills" / "epic-decompose" / "SKILL.md").read_text(
        encoding="utf-8")
    assert "## Wave Dispatch (critical)" in skill
    assert "The artifact that ships is the contract" in skill
    assert "one-agent wave is still a wave" in skill
    assert "disallowed-tools: Write, Edit, NotebookEdit" in skill


def _compact_hook_commands(path):
    config = json.loads(path.read_text())
    return [
        hook["command"]
        for entry in config["hooks"]["SessionStart"]
        if entry.get("matcher") == "compact"
        for hook in entry["hooks"]
        if hook.get("type") == "command"
    ]


def test_plugin_manifest_name():
    manifest = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
    assert manifest["name"] == "epic-creator"


def _hook_checkout(tmp_path):
    checkout = tmp_path / "checkout"
    scripts = checkout / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts/pipeline_state.py", scripts / "pipeline_state.py")
    shutil.copy2(ROOT / "scripts/repository_paths.py",
                 scripts / "repository_paths.py")
    state = checkout / "tmp/pipeline-state.yaml"
    state.parent.mkdir()
    state.write_text("phase: DECOMPOSE\n")
    return checkout


def _run_hook(command, cwd, tmp_path, **extra_env):
    return subprocess.run(
        ["bash", "-c", command],
        cwd=cwd,
        env=_environment(tmp_path, **extra_env),
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.mark.parametrize(
    ("role", "nested", "expected_phase"),
    [
        (HARNESS["role"], False, True),
        (HARNESS["role"], True, True),
        (f"{HARNESS['role']}-other", False, False),
        (None, False, False),
    ],
)
def test_project_compact_hook_activation(tmp_path, role, nested, expected_phase):
    checkout = _hook_checkout(tmp_path)
    cwd = checkout / "nested" if nested else checkout
    if nested:
        cwd.mkdir()
    command = "\n".join(_compact_hook_commands(ROOT / ".claude/settings.json"))
    env = {
        "EPIC_CREATOR_ENABLE_CONTEXT_HOOK": HARNESS["env"]["sandbox"][
            "EPIC_CREATOR_ENABLE_CONTEXT_HOOK"
        ],
        "CLAUDE_PROJECT_DIR": str(checkout),
    }
    if role is not None:
        env["FULLSEND_ROLE"] = role
    result = _run_hook(command, cwd, tmp_path, **env)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    if expected_phase:
        assert "DECOMPOSE" in result.stdout
    else:
        assert result.stdout == ""


def test_project_hook_does_not_duplicate_plugin_hook(tmp_path):
    checkout = _hook_checkout(tmp_path)
    project_command = "\n".join(_compact_hook_commands(ROOT / ".claude/settings.json"))
    plugin_command = "\n".join(_compact_hook_commands(ROOT / "hooks/hooks.json"))
    env = {
        "EPIC_CREATOR_ENABLE_CONTEXT_HOOK": HARNESS["env"]["sandbox"][
            "EPIC_CREATOR_ENABLE_CONTEXT_HOOK"
        ],
        "CLAUDE_PROJECT_DIR": str(checkout),
        "CLAUDE_PLUGIN_ROOT": str(checkout),
    }

    project_result = _run_hook(project_command, checkout, tmp_path, **env)
    assert project_result.returncode == 0, project_result.stderr
    assert project_result.stderr == ""
    assert project_result.stdout == ""

    plugin_result = _run_hook(plugin_command, checkout, tmp_path, **env)
    assert plugin_result.returncode == 0, plugin_result.stderr
    assert plugin_result.stderr == ""
    assert "DECOMPOSE" in plugin_result.stdout
