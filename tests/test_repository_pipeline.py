#!/usr/bin/env python3
"""Tests for the RESOLVE_REPOSITORIES phase and the repository-mode flag (ADR-0176)."""
import json
import os
import pathlib
import sys

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import pipeline_state  # noqa: E402
import repository_resolution  # noqa: E402
from check_decompose_progress import check_id  # noqa: E402
from pipeline_state import PHASE_CONFIG, PHASES, advance  # noqa: E402
from repository_resolution import FLAG, FlagError, repository_mode  # noqa: E402


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(FLAG, raising=False)
    (tmp_path / "tmp").mkdir()
    return tmp_path


def _init(monkeypatch, *args):
    pipeline_state.cmd_init(list(args))
    with open("tmp/pipeline-state.yaml") as f:
        return yaml.safe_load(f)


class TestFlag:
    @pytest.mark.parametrize("value,expected", [
        (None, False), ("", False), ("false", False), ("true", True)])
    def test_accepted_values(self, value, expected):
        env = {} if value is None else {FLAG: value}
        assert repository_mode(env) is expected

    @pytest.mark.parametrize("value", ["tru", "1", "YES", "TRUE", "on", " true"])
    def test_other_values_are_hard_errors(self, value):
        with pytest.raises(FlagError, match=FLAG):
            repository_mode({FLAG: value})


def _write_min_resolver_config(workdir):
    """Minimal consumer config: repository mode now requires the Jira field
    at init (ADR-0176: a missing field ID stops the run before resolution)."""
    (workdir / "config").mkdir(exist_ok=True)
    (workdir / "config/resolver.yaml").write_text(
        "version: 1\ngroup: test\n"
        "jira:\n  repository_url_field: customfield_10933\n")


class TestInit:
    def test_flag_off_never_reads_resolver_config(self, workdir, monkeypatch):
        def fail(*a, **k):
            raise AssertionError("resolver config must not be read when off")
        monkeypatch.setattr(repository_resolution, "load_sources", fail)
        monkeypatch.setattr(repository_resolution, "ensure_sources", fail)
        state = _init(monkeypatch)
        assert state["repository_mode"] is False
        assert "resolution_manifest" not in state

    def test_flag_off_survives_broken_resolver_config(self, workdir, monkeypatch):
        (workdir / "config").mkdir()
        (workdir / "config/resolver.yaml").write_text("sources: [broken\n")
        monkeypatch.setenv(FLAG, "false")
        assert _init(monkeypatch)["repository_mode"] is False

    def test_malformed_flag_stops_the_run(self, workdir, monkeypatch):
        monkeypatch.setenv(FLAG, "yes")
        with pytest.raises(SystemExit):
            _init(monkeypatch)
        assert not (workdir / "tmp/pipeline-state.yaml").exists()

    def test_flag_on_loads_sources_at_init(self, workdir, monkeypatch):
        monkeypatch.setenv(FLAG, "true")
        _write_min_resolver_config(workdir)
        monkeypatch.setattr(repository_resolution, "ensure_sources",
                            lambda: "tmp/repo-resolution/sources/manifest.json")
        state = _init(monkeypatch)
        assert state["repository_mode"] is True
        assert state["resolution_manifest"].endswith("manifest.json")

    def test_flag_on_with_unloadable_sources_stops_the_run(self, workdir, monkeypatch,
                                                           capsys):
        _write_min_resolver_config(workdir)
        from repository_resolution import SourceFetchError

        def fail():
            raise SourceFetchError("fetching https://example.com/arch failed")
        monkeypatch.setenv(FLAG, "true")
        monkeypatch.setattr(repository_resolution, "ensure_sources", fail)
        with pytest.raises(SystemExit):
            _init(monkeypatch)
        assert "ERROR [fetch]" in capsys.readouterr().err
        assert not (workdir / "tmp/pipeline-state.yaml").exists()


class TestSequence:
    def test_phase_is_registered(self):
        assert PHASES.index("FETCH") < PHASES.index("RESOLVE_REPOSITORIES") < \
            PHASES.index("DECOMPOSE")
        config = PHASE_CONFIG["RESOLVE_REPOSITORIES"]
        assert config["poll_phase"] == "resolve_repositories"
        assert os.path.exists(os.path.join(os.path.dirname(__file__), "..",
                                           config["prompt"]))

    def test_flag_off_keeps_legacy_sequence(self, workdir):
        state = {"phase": "FETCH", "repository_mode": False}
        assert advance(state, dry_run=True)[0] == "DECOMPOSE"

    def test_state_without_flag_keeps_legacy_sequence(self, workdir):
        assert advance({"phase": "FETCH"}, dry_run=True)[0] == "DECOMPOSE"

    def test_flag_on_resolves_before_decompose(self, workdir):
        state = {"phase": "FETCH", "repository_mode": True}
        assert advance(state, dry_run=True)[0] == "RESOLVE_REPOSITORIES"


class TestVerificationGate:
    def test_invalid_results_are_dropped_from_the_batch(self, workdir, monkeypatch):
        (workdir / "tmp/pipeline-active-ids.txt").write_text(
            "RHAISTRAT-1\nRHAISTRAT-2\nRHAISTRAT-3\n")
        verdicts = {"RHAISTRAT-1": [], "RHAISTRAT-2": ["quote not found"],
                    "RHAISTRAT-3": []}
        monkeypatch.setattr(repository_resolution, "verify_strategy",
                            lambda i: {"strat_id": i, "verified": not verdicts[i],
                                       "errors": verdicts[i]})
        nxt, summary = advance({"phase": "RESOLVE_REPOSITORIES",
                                "repository_mode": True})
        assert nxt == "DECOMPOSE"
        assert "verified=2 invalid=1" in summary
        assert (workdir / "tmp/pipeline-active-ids.txt").read_text().split() == \
            ["RHAISTRAT-1", "RHAISTRAT-3"]

    def test_dropped_strategy_loses_epic_and_sidecar_files(self, workdir,
                                                           monkeypatch):
        """A rejected resolution removes the strategy's per-epic files,
        ai-signals sidecars included — a leftover sidecar matches
        _scan_epics' glob and warns on the next submission."""
        (workdir / "tmp/pipeline-active-ids.txt").write_text(
            "RHAISTRAT-1\nRHAISTRAT-2\n")
        verdicts = {"RHAISTRAT-1": True, "RHAISTRAT-2": False}
        monkeypatch.setattr(repository_resolution, "verify_strategy",
                            lambda i: {"strat_id": i, "verified": verdicts[i],
                                       "errors": [] if verdicts[i]
                                       else ["bad quote"]})
        epics = workdir / "artifacts/epic-tasks"
        epics.mkdir(parents=True)
        for name in ("RHAISTRAT-1-E001.md", "RHAISTRAT-1-E001-ai-signals.md",
                     "RHAISTRAT-2-E001.md", "RHAISTRAT-2-E001-ai-signals.md",
                     "RHAISTRAT-2-BRANCH-A-E002.md",
                     "RHAISTRAT-2-BRANCH-A-E002-ai-signals.md",
                     "RHAISTRAT-2-decomposition.md"):
            (epics / name).write_text("x")
        reviews = workdir / "artifacts/epic-reviews"
        reviews.mkdir(parents=True)
        (reviews / "RHAISTRAT-2-decomp-review.md").write_text("x")
        nxt, summary = advance({"phase": "RESOLVE_REPOSITORIES",
                                "repository_mode": True})
        assert "invalid=1" in summary
        assert (epics / "RHAISTRAT-1-E001.md").exists()
        assert (epics / "RHAISTRAT-1-E001-ai-signals.md").exists()
        for gone in ("RHAISTRAT-2-E001.md", "RHAISTRAT-2-E001-ai-signals.md",
                     "RHAISTRAT-2-BRANCH-A-E002.md",
                     "RHAISTRAT-2-BRANCH-A-E002-ai-signals.md",
                     "RHAISTRAT-2-decomposition.md"):
            assert not (epics / gone).exists()
        assert not (reviews / "RHAISTRAT-2-decomp-review.md").exists()

    def test_source_failure_during_verification_stops(self, workdir, monkeypatch):
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")

        def fail(i):
            raise OSError("manifest missing")
        monkeypatch.setattr(repository_resolution, "verify_strategy", fail)
        with pytest.raises(SystemExit):
            advance({"phase": "RESOLVE_REPOSITORIES", "repository_mode": True})


class TestVerifyCLI:
    """The `verify` subcommand's exit-code contract, exercised end to end:
    0 = all verified, 1 = at least one invalid result (reported per
    strategy), 2 = configuration/source failure."""

    @pytest.fixture
    def env(self, workdir, monkeypatch):
        from resolution_fixtures import DASHBOARD_DOC, DASHBOARD_TEXT, snapshot
        manifest, root = snapshot(workdir / "src")
        (root / "architecture" / DASHBOARD_DOC).write_text(DASHBOARD_TEXT)
        monkeypatch.setattr(repository_resolution, "MANIFEST_PATH",
                            str(root / "manifest.json"))
        res = workdir / "artifacts/repo-resolution"
        res.mkdir(parents=True)
        return res

    def _pair(self, res, stem, result):
        (res / f"{stem}-request.json").write_text(
            json.dumps({"description": "work", "components": []}))
        (res / f"{stem}-result.json").write_text(json.dumps(result))

    def _resolved(self, quote="The ODH Dashboard is the web UI for OpenShift AI"):
        from resolution_fixtures import DASHBOARD_DOC
        return {
            "status": "resolved", "phase1": {"skipped": "no-components"},
            "repositories": [{"key": "odh-dashboard",
                              "namespace": "opendatahub-io",
                              "name": "odh-dashboard",
                              "url": "https://github.com/opendatahub-io/odh-dashboard",
                              "hint": "none", "evidence": [
                                  {"source": "architecture",
                                   "path": DASHBOARD_DOC, "quote": quote}]}],
            "overridden_hints": []}

    def test_valid_results_exit_zero(self, env, capsys):
        self._pair(env, "RHAISTRAT-9001", self._resolved())
        code = repository_resolution.main(["verify", "RHAISTRAT-9001"])
        assert code == 0
        assert "RHAISTRAT-9001: verified (resolved)" in capsys.readouterr().out
        assert (env / "RHAISTRAT-9001-verified.json").exists()

    def test_invalid_result_exits_one_and_moves_it_aside(self, env, capsys):
        self._pair(env, "RHAISTRAT-9001", self._resolved(quote="invented text"))
        # A marker left behind would keep the retry cycle from re-preparing
        # and re-dispatching this strategy (qodo: "Rejected resolutions
        # cannot retry").
        (env / "RHAISTRAT-9001-resolve-complete").write_text("")
        code = repository_resolution.main(["verify", "RHAISTRAT-9001"])
        assert code == 1
        assert "RHAISTRAT-9001: INVALID" in capsys.readouterr().out
        assert not (env / "RHAISTRAT-9001-result.json").exists()
        assert (env / "RHAISTRAT-9001-result.invalid.json").exists()
        assert not (env / "RHAISTRAT-9001-resolve-complete").exists()

    def test_valid_result_keeps_its_marker(self, env):
        self._pair(env, "RHAISTRAT-9001", self._resolved())
        (env / "RHAISTRAT-9001-resolve-complete").write_text("")
        assert repository_resolution.main(["verify", "RHAISTRAT-9001"]) == 0
        assert (env / "RHAISTRAT-9001-resolve-complete").exists()

    def test_failures_accumulate_across_strategies(self, env, capsys):
        self._pair(env, "RHAISTRAT-9001", self._resolved())
        self._pair(env, "RHAISTRAT-9002", self._resolved(quote="invented text"))
        code = repository_resolution.main(
            ["verify", "RHAISTRAT-9001", "RHAISTRAT-9002"])
        assert code == 1
        out = capsys.readouterr().out
        assert "RHAISTRAT-9001: verified" in out
        assert "RHAISTRAT-9002: INVALID" in out

    def test_missing_result_exits_one(self, env):
        """A strategy whose resolver never wrote a result (request present,
        result absent) is an invalid result, not a configuration failure."""
        self._pair(env, "RHAISTRAT-9001", self._resolved())
        (env / "RHAISTRAT-9999-request.json").write_text(
            json.dumps({"description": "work", "components": []}))
        code = repository_resolution.main(
            ["verify", "RHAISTRAT-9001", "RHAISTRAT-9999"])
        assert code == 1

    def test_configuration_failure_exits_two(self, env, monkeypatch):
        monkeypatch.setattr(repository_resolution, "MANIFEST_PATH", "nope.json")
        self._pair(env, "RHAISTRAT-9001", self._resolved())
        code = repository_resolution.main(["verify", "RHAISTRAT-9001"])
        assert code == 2


class TestReleaseLoadEndToEnd:
    """Release selection and the hint drop through
    scripts/repository_resolution.py: `load` against a local upstream, then
    `verify` on a result built from the surviving hint."""

    ARCH_URL = "https://github.com/opendatahub-io/architecture-context"
    DOC = "architecture/rhoai-3.7/dashboard.md"
    QUOTE = "The ODH Dashboard is the web UI for OpenShift AI"
    DASHBOARD = {"repo_org": "red-hat-data-services", "repo_name": "odh-dashboard",
                 "lineage": ["opendatahub-io/odh-dashboard",
                             "red-hat-data-services/odh-dashboard"]}

    @staticmethod
    def _repo(path, files):
        import subprocess
        git_env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e",
                       GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e")
        for rel, text in files.items():
            (path / rel).parent.mkdir(parents=True, exist_ok=True)
            (path / rel).write_text(text)
        for args in (["init", "--quiet"], ["add", "-A"],
                     ["commit", "--quiet", "-m", "init"],
                     ["branch", "-M", "main"]):
            subprocess.run(["git", *args], cwd=path, env=git_env, check=True,
                           capture_output=True)
        return path

    @pytest.fixture
    def env(self, workdir, tmp_path, monkeypatch):
        """Write config/resolver.yaml in the run directory; serve the
        architecture URL from a local repository and the `self` mapping
        from a local consumer checkout. Returns a function that builds the
        upstream with the given component-map releases."""
        from resolution_fixtures import DASHBOARD_TEXT
        sources = repository_resolution.sources
        consumer = self._repo(tmp_path / "consumer", {
            "config/mapping.yaml": yaml.safe_dump({"components": {
                "AI Core Dashboard": ["odh-dashboard", "gone-repo"]}})})
        monkeypatch.setattr(repository_resolution, "ROOT", consumer)

        def configure(maps, version=None):
            files = {self.DOC: DASHBOARD_TEXT}
            for release, keys in maps.items():
                files[f"architecture/{release}/PLATFORM.md"] = release
                if isinstance(keys, str):  # raw file text, e.g. malformed JSON
                    files[f"architecture/{release}/component-map.json"] = keys
                elif keys is not None:
                    files[f"architecture/{release}/component-map.json"] = \
                        json.dumps({"components": {k: self.DASHBOARD for k in keys}})
            upstream = self._repo(tmp_path / "upstream", files)
            real_git = sources._git

            def local_git(args, cwd=None, input_bytes=None):
                return real_git(["-c", "protocol.file.allow=always", "-c",
                                 f"url.{upstream.as_uri()}.insteadOf={self.ARCH_URL}",
                                 *args], cwd=cwd, input_bytes=input_bytes)

            monkeypatch.setattr(sources, "_git", local_git)
            release = {"directory": "architecture", "prefix": "rhoai-"}
            if version:
                release["version"] = version
            (workdir / "config").mkdir(exist_ok=True)
            (workdir / "config/resolver.yaml").write_text(yaml.safe_dump({
                "version": 1, "group": "rhai",
                "sources": [
                    {"id": "architecture", "url": self.ARCH_URL, "ref": "main",
                     "release": release, "paths": ["architecture/{release}/"],
                     "role": "architecture"},
                    {"id": "mapping", "url": "self", "ref": "HEAD",
                     "paths": ["config/mapping.yaml"], "role": "mapping"}],
                "repository_data": {
                    "source": "architecture",
                    "path": "architecture/{release}/component-map.json",
                    "host": "github.com", "preferred_org": "opendatahub-io"}}))
        return configure

    def _manifest(self, workdir):
        return json.loads(
            (workdir / "tmp/repo-resolution/sources/manifest.json").read_text())

    def test_stale_hint_is_dropped_at_load_and_the_run_continues(
            self, workdir, env, capsys):
        env({"rhoai-3.7-ea.1": ["odh-dashboard", "gone-repo"],
             "rhoai-3.7": ["odh-dashboard"]})
        assert repository_resolution.main(["load"]) == 0
        err = capsys.readouterr().err
        assert "architecture: release architecture/rhoai-3.7 (newest release)" in err
        assert ("warning: mapping keys missing from the repository data "
                "architecture/rhoai-3.7/component-map.json are dropped from "
                "Phase 1 hints: gone-repo") in err
        manifest = self._manifest(workdir)
        assert manifest["dropped_hint_keys"] == ["gone-repo"]
        assert manifest["sources"][0]["release"] == {
            "directory": "architecture", "selected": "rhoai-3.7",
            "selected_by": "newest"}

        res = workdir / "artifacts/repo-resolution"
        res.mkdir(parents=True)
        (res / "RHAISTRAT-9001-request.json").write_text(json.dumps(
            {"description": "work", "components": ["AI Core Dashboard"]}))
        (res / "RHAISTRAT-9001-result.json").write_text(json.dumps({
            "status": "resolved", "phase1": {"hints": ["odh-dashboard"]},
            "repositories": [{
                "key": "odh-dashboard", "namespace": "opendatahub-io",
                "name": "odh-dashboard",
                "url": "https://github.com/opendatahub-io/odh-dashboard",
                "hint": "confirmed",
                "evidence": [{"source": "architecture", "path": self.DOC,
                              "quote": self.QUOTE}]}],
            "overridden_hints": []}))
        assert repository_resolution.main(["verify", "RHAISTRAT-9001"]) == 0
        assert "RHAISTRAT-9001: verified (resolved)" in capsys.readouterr().out

    def test_version_pin_wins_and_is_recorded(self, workdir, env, capsys):
        env({"rhoai-3.7-ea.1": ["odh-dashboard", "gone-repo"],
             "rhoai-3.7": ["odh-dashboard"]}, version="rhoai-3.7-ea.1")
        assert repository_resolution.main(["load"]) == 0
        assert ("architecture: release architecture/rhoai-3.7-ea.1 "
                "(explicit version)") in capsys.readouterr().err
        manifest = self._manifest(workdir)
        assert manifest["sources"][0]["release"]["selected_by"] == "version"
        assert manifest["dropped_hint_keys"] == []

    def test_unknown_version_fails_before_any_snapshot(self, workdir, env, capsys):
        env({"rhoai-3.7": ["odh-dashboard"]}, version="rhoai-9.99")
        assert repository_resolution.main(["load"]) == 2
        err = capsys.readouterr().err
        assert "ERROR [config]" in err and "is not a directory" in err
        assert not (workdir / "tmp/repo-resolution/sources/architecture").exists()

    def test_selected_release_without_component_map_fails_the_load(
            self, workdir, env, capsys):
        env({"rhoai-3.7-ea.1": ["odh-dashboard"], "rhoai-3.7": None})
        assert repository_resolution.main(["load"]) == 2
        err = capsys.readouterr().err
        assert "ERROR [config]" in err
        assert "architecture/rhoai-3.7/component-map.json" in err
        assert not (workdir / "tmp/repo-resolution/sources/manifest.json").exists()

    @pytest.mark.parametrize("data", [[], "{}", "{truncated"],
                             ids=["no-components", "empty-object", "malformed"])
    def test_unusable_repository_data_fails_the_load(
            self, workdir, env, capsys, data):
        """The selected release's data is parsed at load, not just found: an
        empty or malformed map would otherwise fail only at Phase 1. The
        failed load leaves no partial output, so a re-run is not blocked."""
        env({"rhoai-3.7": data})
        assert repository_resolution.main(["load"]) == 2
        err = capsys.readouterr().err
        assert "ERROR [config]" in err
        assert "architecture/rhoai-3.7/component-map.json" in err
        assert "is unusable" in err
        assert not (workdir / "tmp/repo-resolution/sources").exists()
        env({"rhoai-3.7": ["odh-dashboard"]})
        assert repository_resolution.main(["load"]) == 0


class TestPrepareAndPoll:
    def _strategy(self, workdir, components):
        path = workdir / "artifacts/strat-tasks/RHAISTRAT-9001.md"
        path.parent.mkdir(parents=True)
        path.write_text("---\n" + yaml.safe_dump(
            {"strat_id": "RHAISTRAT-9001", "title": "T",
             "components": components}) + "---\n\nAdd a dashboard page.\n")

    def test_prepare_writes_request_and_clears_stale_result(self, workdir):
        self._strategy(workdir, ["AI Core Dashboard"])
        stale = workdir / "artifacts/repo-resolution/RHAISTRAT-9001-result.json"
        stale.parent.mkdir(parents=True)
        stale.write_text("{}")
        marker = workdir / "artifacts/repo-resolution/RHAISTRAT-9001-resolve-complete"
        marker.write_text("")
        path = repository_resolution.prepare_request("RHAISTRAT-9001")
        assert json.loads((workdir / path).read_text()) == {
            "description": "Add a dashboard page.",
            "components": ["AI Core Dashboard"]}
        assert not stale.exists()
        # a leftover marker would make the poll treat the fresh request as
        # already complete (qodo: "Stale marker", 2026-12-02)
        assert not marker.exists()

    def test_prepare_without_components(self, workdir):
        self._strategy(workdir, [])
        path = repository_resolution.prepare_request("RHAISTRAT-9001")
        assert json.loads((workdir / path).read_text())["components"] == []

    def test_poll_completes_when_marker_exists(self, workdir):
        assert check_id("resolve_repositories", "RHAISTRAT-9001") == "pending"
        result = workdir / "artifacts/repo-resolution/RHAISTRAT-9001-result.json"
        result.parent.mkdir(parents=True)
        result.write_text("{}")
        assert check_id("resolve_repositories", "RHAISTRAT-9001") == "pending"  # result alone: agent may still be fixing
        marker = workdir / "artifacts/repo-resolution/RHAISTRAT-9001-resolve-complete"
        marker.write_text("")
        assert check_id("resolve_repositories", "RHAISTRAT-9001") == "completed"


class TestDecomposeVars:
    def _next_action(self, workdir, repo_mode, capsys):
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-9001\n")
        state = {"phase": "DECOMPOSE", "batch_size": 25, "repository_mode": repo_mode}
        with open("tmp/pipeline-state.yaml", "w") as f:
            yaml.safe_dump(state, f)
        pipeline_state.cmd_next_action([])
        out = yaml.safe_load(capsys.readouterr().out)
        return out["agents"][0]["vars"]

    def test_flag_on_passes_repository_vars(self, workdir, capsys):
        variables = self._next_action(workdir, True, capsys)
        assert "REPOSITORY_MODE=true" in variables
        assert "RESULT=artifacts/repo-resolution/RHAISTRAT-9001-result.json" \
            in variables

    def test_flag_off_passes_legacy_vars_only(self, workdir, capsys):
        # Legacy flow: ID plus the legacy workload's policy (the prompts
        # read $POLICY_FILE unconditionally), and no repository vars.
        assert self._next_action(workdir, False, capsys) == (
            "ID=RHAISTRAT-9001\n"
            "POLICY_FILE=workloads/policies/rhai/v1/decompose.md\n"
            "ARTIFACT_TEMPLATE=workloads/policies/rhai/v1/artifacts.md\n")


class TestEpicFrontmatter:
    def _epic(self, workdir, **fields):
        from artifact_utils import read_frontmatter_validated
        path = workdir / "artifacts/epic-tasks/RHAISTRAT-9001-E001.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"epic_id": "RHAISTRAT-9001-E001", "title": "T",
                "parent_strat": "RHAISTRAT-9001", "component": "C", "team": "T",
                "type": "Implementation", "priority": "P0", **fields}
        path.write_text("---\n" + yaml.safe_dump(data) + "---\nbody\n")
        return read_frontmatter_validated(str(path), "epic-task")[0]

    def test_resolved_and_unresolved_fields_validate(self, workdir):
        data = self._epic(workdir, repository_key="odh-dashboard",
                          repository_resolution=
                          "artifacts/repo-resolution/RHAISTRAT-9001-result.json")
        assert data["repository_key"] == "odh-dashboard"
        data = self._epic(workdir, repository_key=None, repository_resolution=
                          "artifacts/repo-resolution/RHAISTRAT-9001-E002-result.json")
        assert data["repository_key"] is None

    def test_legacy_epic_has_no_repository(self, workdir):
        data = self._epic(workdir)
        assert data["repository_key"] is None and data["repository_resolution"] is None

    def test_resolution_path_outside_resolution_dir_is_rejected(self, workdir):
        from artifact_utils import ValidationError
        with pytest.raises(ValidationError):
            self._epic(workdir, repository_resolution="/etc/passwd")


class TestCheckEpics:
    """check-epics: every epic's repository matches a verified result."""

    @pytest.fixture
    def env(self, workdir):
        from resolution_fixtures import DASHBOARD_DOC, DASHBOARD_TEXT, snapshot
        manifest, root = snapshot(workdir / "src")
        (root / "architecture" / DASHBOARD_DOC).write_text(DASHBOARD_TEXT)
        res = workdir / "artifacts/repo-resolution"
        res.mkdir(parents=True)
        (workdir / "artifacts/epic-tasks").mkdir(parents=True)
        quote = {"source": "architecture", "path": DASHBOARD_DOC,
                 "quote": "The ODH Dashboard is the web UI for OpenShift AI"}
        self._write_pair(res, "RHAISTRAT-9001", {
            "status": "resolved", "phase1": {"skipped": "no-components"},
            "repositories": [{"key": "odh-dashboard",
                              "namespace": "opendatahub-io",
                              "name": "odh-dashboard",
                              "url": "https://github.com/opendatahub-io/odh-dashboard",
                              "hint": "none", "evidence": [quote]}],
            "overridden_hints": []})
        self._write_pair(res, "RHAISTRAT-9001-E002", {
            "status": "unresolved", "phase1": {"skipped": "no-components"},
            "reason": "No architecture document describes this work.",
            "candidates": [], "evidence": []})
        return str(root / "manifest.json")

    def _write_pair(self, res, stem, result):
        (res / f"{stem}-request.json").write_text(
            json.dumps({"description": "work", "components": []}))
        (res / f"{stem}-result.json").write_text(json.dumps(result))

    def _epic(self, workdir, num, **fields):
        path = workdir / f"artifacts/epic-tasks/RHAISTRAT-9001-E{num:03d}.md"
        path.write_text("---\n" + yaml.safe_dump(
            {"epic_id": f"RHAISTRAT-9001-E{num:03d}", **fields}) + "---\nbody\n")

    def test_consistent_epics_pass(self, workdir, env):
        self._epic(workdir, 1, repository_key="odh-dashboard", repository_resolution=
                   "artifacts/repo-resolution/RHAISTRAT-9001-result.json")
        self._epic(workdir, 2, repository_key=None, repository_resolution=
                   "artifacts/repo-resolution/RHAISTRAT-9001-E002-result.json")
        assert repository_resolution.check_epics("RHAISTRAT-9001", env) == []

    def test_key_not_in_result_is_reported(self, workdir, env):
        self._epic(workdir, 1, repository_key="kserve", repository_resolution=
                   "artifacts/repo-resolution/RHAISTRAT-9001-result.json")
        [error] = repository_resolution.check_epics("RHAISTRAT-9001", env)
        assert "'kserve' is not in" in error

    def test_missing_resolution_is_reported(self, workdir, env):
        self._epic(workdir, 1, repository_key="odh-dashboard")
        [error] = repository_resolution.check_epics("RHAISTRAT-9001", env)
        assert "repository_resolution is not set" in error

    def test_key_on_unresolved_result_is_reported(self, workdir, env):
        self._epic(workdir, 2, repository_key="odh-dashboard", repository_resolution=
                   "artifacts/repo-resolution/RHAISTRAT-9001-E002-result.json")
        [error] = repository_resolution.check_epics("RHAISTRAT-9001", env)
        assert "is unresolved" in error

    def test_tampered_result_is_reported(self, workdir, env):
        path = workdir / "artifacts/repo-resolution/RHAISTRAT-9001-result.json"
        result = json.loads(path.read_text())
        result["repositories"][0]["evidence"][0]["quote"] = "invented text"
        path.write_text(json.dumps(result))
        self._epic(workdir, 1, repository_key="odh-dashboard", repository_resolution=
                   "artifacts/repo-resolution/RHAISTRAT-9001-result.json")
        errors = repository_resolution.check_epics("RHAISTRAT-9001", env)
        assert any("quote not found verbatim" in e for e in errors)

    def test_no_epics_is_reported(self, workdir, env):
        assert repository_resolution.check_epics("RHAISTRAT-9001", env) == \
            ["RHAISTRAT-9001: no epic files found"]

    def test_review_and_revise_get_repository_vars(self):
        for phase in ("REVIEW_DECOMP", "REVISE_DECOMP", "RE_REVIEW", "RE_REVISE"):
            assert PHASE_CONFIG[phase]["repository_vars"]["REPOSITORY_MODE"] == "true"


class TestEnsureSources:
    def _loaded(self, workdir, config_text):
        import hashlib
        config = workdir / "resolver.yaml"
        config.write_text(config_text)
        out = workdir / "sources"
        (out / "architecture").mkdir(parents=True)
        (out / "manifest.json").write_text(json.dumps({
            "config_digest": hashlib.sha256(config_text.encode()).hexdigest(),
            "sources": [{"id": "architecture", "snapshot": "architecture"}]}))
        return str(config), str(out)

    def test_reuses_manifest_loaded_for_same_config(self, workdir, monkeypatch):
        config, out = self._loaded(workdir, "version: 1\n")
        monkeypatch.setattr(repository_resolution, "load_sources",
                            lambda *a, **k: pytest.fail("must reuse"))
        assert repository_resolution.ensure_sources(config, out) == \
            f"{out}/manifest.json"

    def test_reuse_reports_the_release_and_the_warnings(self, workdir, monkeypatch,
                                                        capsys):
        """The reuse path is what bootstrap runs in a sandbox: it must print
        the same release and warning lines as a fresh load."""
        import hashlib
        config, out = self._loaded(workdir, "version: 1\n")
        (workdir / "sources/manifest.json").write_text(json.dumps({
            "config_digest": hashlib.sha256(b"version: 1\n").hexdigest(),
            "sources": [{"id": "architecture", "snapshot": "architecture",
                         "release": {"directory": "architecture",
                                     "selected": "rhoai-3.7",
                                     "selected_by": "newest"}}],
            "warnings": ["mapping keys missing: kserve"]}))
        monkeypatch.setattr(repository_resolution, "load_sources",
                            lambda *a, **k: pytest.fail("must reuse"))
        assert repository_resolution.ensure_sources(config, out) == \
            f"{out}/manifest.json"
        assert capsys.readouterr().err.splitlines() == [
            "architecture: release architecture/rhoai-3.7 (newest release)",
            "warning: mapping keys missing: kserve"]

    def test_reloads_when_config_changed(self, workdir, monkeypatch):
        config, out = self._loaded(workdir, "version: 1\n")
        (workdir / "resolver.yaml").write_text("version: 2\n")
        calls = []
        monkeypatch.setattr(repository_resolution, "load_sources",
                            lambda c, o: calls.append(c) or f"{o}/manifest.json")
        repository_resolution.ensure_sources(config, out)
        assert calls == [config]

    def test_loads_when_nothing_loaded(self, workdir, monkeypatch):
        calls = []
        monkeypatch.setattr(repository_resolution, "load_sources",
                            lambda c, o: calls.append(o) or f"{o}/manifest.json")
        repository_resolution.ensure_sources("resolver.yaml", "nowhere")
        assert calls == ["nowhere"]

    @pytest.mark.parametrize("damaged", ["{truncated", "[]", "{}"])
    def test_reloads_when_the_cached_manifest_is_damaged(
            self, workdir, monkeypatch, damaged):
        """A malformed or structurally invalid cache is a cache miss: rebuild
        it instead of failing every bootstrap until someone deletes the file."""
        config, out = self._loaded(workdir, "version: 1\n")
        (workdir / "sources/manifest.json").write_text(damaged)
        calls = []
        monkeypatch.setattr(repository_resolution, "load_sources",
                            lambda c, o: calls.append(c) or f"{o}/manifest.json")
        assert repository_resolution.ensure_sources(config, out) == \
            f"{out}/manifest.json"
        assert calls == [config]

    @pytest.mark.parametrize("sources", [
        None,                      # key missing/null
        "architecture",            # not a list
        ["architecture"],          # entry not a dict
        [{"id": "architecture"}],  # entry without a snapshot
        [{"id": "architecture", "snapshot": None}],
    ])
    def test_reloads_when_a_current_digest_manifest_has_damaged_sources(
            self, workdir, monkeypatch, sources):
        """Valid JSON with the right digest but damaged `sources` must reload,
        not raise KeyError/TypeError out of the validation."""
        import hashlib
        config, out = self._loaded(workdir, "version: 1\n")
        (workdir / "sources/manifest.json").write_text(json.dumps({
            "config_digest": hashlib.sha256(b"version: 1\n").hexdigest(),
            "sources": sources}))
        calls = []
        monkeypatch.setattr(repository_resolution, "load_sources",
                            lambda c, o: calls.append(c) or f"{o}/manifest.json")
        assert repository_resolution.ensure_sources(config, out) == \
            f"{out}/manifest.json"
        assert calls == [config]

    @pytest.mark.parametrize("release", [
        {"directory": "architecture", "selected": "rhoai-3.7"},  # no selected_by
        {"directory": "architecture", "selected": "rhoai-3.7",
         "selected_by": "bogus"},                                # invalid value
        {"selected": "rhoai-3.7", "selected_by": "newest"},      # no directory
        "rhoai-3.7",                                             # not an object
    ])
    def test_reloads_when_the_release_record_is_malformed(
            self, workdir, monkeypatch, release):
        """Reporting metadata that cannot be rendered is a cache miss, not a
        KeyError/TypeError escaping ensure-loaded."""
        import hashlib
        config, out = self._loaded(workdir, "version: 1\n")
        manifest = {
            "config_digest": hashlib.sha256(b"version: 1\n").hexdigest(),
            "sources": [{"id": "architecture", "snapshot": "architecture",
                         "release": release}]}
        (workdir / "sources/manifest.json").write_text(json.dumps(manifest))
        calls = []
        monkeypatch.setattr(repository_resolution, "load_sources",
                            lambda c, o: calls.append(c) or f"{o}/manifest.json")
        assert repository_resolution.ensure_sources(config, out) == \
            f"{out}/manifest.json"
        assert calls == [config]

    @pytest.mark.parametrize("warnings", [5, None, True])
    def test_reloads_when_the_warnings_record_is_malformed(
            self, workdir, monkeypatch, warnings):
        import hashlib
        config, out = self._loaded(workdir, "version: 1\n")
        (workdir / "sources/manifest.json").write_text(json.dumps({
            "config_digest": hashlib.sha256(b"version: 1\n").hexdigest(),
            "sources": [{"id": "architecture", "snapshot": "architecture"}],
            "warnings": warnings}))
        calls = []
        monkeypatch.setattr(repository_resolution, "load_sources",
                            lambda c, o: calls.append(c) or f"{o}/manifest.json")
        assert repository_resolution.ensure_sources(config, out) == \
            f"{out}/manifest.json"
        assert calls == [config]

    def test_reloads_when_a_snapshot_dir_is_missing(self, workdir, monkeypatch):
        """A manifest whose recorded snapshot directories are gone (a partial
        clean, a broken copy) is not reusable — reload, don't crash."""
        config, out = self._loaded(workdir, "version: 1\n")
        (workdir / "sources/architecture").rmdir()
        calls = []
        monkeypatch.setattr(repository_resolution, "load_sources",
                            lambda c, o: calls.append(c) or f"{o}/manifest.json")
        repository_resolution.ensure_sources(config, out)
        assert calls == [config]

    def _self_manifest(self, workdir, sha):
        import hashlib
        config = workdir / "resolver.yaml"
        config.write_text("version: 1\n")
        out = workdir / "sources"
        (out / "mapping").mkdir(parents=True)
        (out / "manifest.json").write_text(json.dumps({
            "config_digest": hashlib.sha256(b"version: 1\n").hexdigest(),
            "sources": [{"id": "mapping", "url": "self", "sha": sha,
                         "snapshot": "mapping"}]}))
        return str(config), str(out)

    def test_reloads_when_self_head_has_moved(self, workdir, monkeypatch):
        config, out = self._self_manifest(workdir, "0" * 40)
        calls = []
        monkeypatch.setattr(repository_resolution, "load_sources",
                            lambda c, o: calls.append(c) or f"{o}/manifest.json")
        repository_resolution.ensure_sources(config, out)
        assert calls == [config]  # recorded sha != current HEAD -> stale

    def test_reuses_when_self_head_unchanged(self, workdir, monkeypatch):
        head = repository_resolution._repo_head()
        if head is None:
            pytest.skip("not a git checkout")
        config, out = self._self_manifest(workdir, head)
        monkeypatch.setattr(repository_resolution, "load_sources",
                            lambda *a: pytest.fail("must reuse"))
        assert repository_resolution.ensure_sources(config, out) == \
            f"{out}/manifest.json"

    def test_reuse_ignores_self_sources_when_not_a_checkout(self, workdir,
                                                            monkeypatch):
        config, out = self._self_manifest(workdir, "0" * 40)
        monkeypatch.setattr(repository_resolution, "_repo_head",
                            lambda: None)
        monkeypatch.setattr(repository_resolution, "load_sources",
                            lambda *a: pytest.fail("must reuse"))
        assert repository_resolution.ensure_sources(config, out) == \
            f"{out}/manifest.json"


class TestHarnessWiring:
    ROOT = os.path.join(os.path.dirname(__file__), "..")

    def test_repository_mode_reuses_the_resolver_snapshot(self, tmp_path):
        """With the flag on, bootstrap links .context/architecture-context
        to the resolver's already-loaded snapshot instead of cloning the
        repository a second time — one load, one commit, no drift window
        between decomposition and resolution. A missing snapshot is a hard
        error, never a silent fallback to cloning."""
        import json
        import shutil
        import subprocess
        workdir = tmp_path / "run"
        snap = workdir / "tmp/repo-resolution/sources/architecture"
        (snap / "architecture/rhoai-3.6").mkdir(parents=True)
        (snap / "architecture/rhoai-3.6/dashboard.md").write_text("doc")
        (workdir / "tmp/repo-resolution/sources/manifest.json").write_text(
            json.dumps({"sources": [
                {"id": "architecture", "role": "architecture",
                 "snapshot": "architecture",
                 "paths": ["architecture/rhoai-3.6/"]}]}))
        script = os.path.join(self.ROOT, "scripts/fetch-architecture-context.sh")
        env = dict(os.environ, EPIC_CREATOR_REPOSITORY_MODE="true")
        result = subprocess.run(["bash", script], cwd=workdir, env=env,
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        link = workdir / ".context/architecture-context"
        assert link.is_symlink()
        assert "tmp/repo-resolution/sources/architecture" in os.readlink(link)
        assert (link / "architecture/rhoai-3.6/dashboard.md").read_text() == "doc"

        # Repository mode without its loader is a hard error — no clone
        # fallback that would reintroduce the second fetch.
        shutil.rmtree(workdir / "tmp")
        result = subprocess.run(["bash", script], cwd=workdir, env=env,
                                capture_output=True, text=True)
        assert result.returncode == 1
        assert "not loaded" in result.stdout

    def test_flag_off_replaces_a_repository_mode_symlink(self, tmp_path):
        """A workspace that ran repository mode leaves .context as a
        symlink to the snapshot; a later flag-off run must clone fresh
        instead of running git against a directory that is not a repo
        and reporting success anyway."""
        import subprocess
        workdir = tmp_path / "run"
        (workdir / ".context").mkdir(parents=True)
        (workdir / ".context/architecture-context").symlink_to(
            "../tmp/repo-resolution/sources/architecture")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "curl").write_text(
            "#!/bin/sh\necho '[{\"name\": \"rhoai-3.6\"}]'")
        (bin_dir / "git").write_text(
            "#!/bin/sh\necho \"$*\" >> git.log\nexit 0")
        for tool in ("curl", "git"):
            (bin_dir / tool).chmod(0o755)
        script = os.path.join(self.ROOT, "scripts/fetch-architecture-context.sh")
        env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
                   EPIC_CREATOR_REPOSITORY_MODE="false")
        result = subprocess.run(["bash", script], cwd=workdir, env=env,
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        log = (workdir / "git.log").read_text()
        assert "clone" in log, "the symlink must be replaced by a fresh clone"
        assert not (workdir / ".context/architecture-context").is_symlink()

    def test_flag_off_keeps_legacy_dynamic_detection(self):
        """With the flag off, the script keeps main's behavior: detect the
        newest rhoai-* folder dynamically; the resolver's manifest is
        never read."""
        with open(os.path.join(self.ROOT,
                               "scripts/fetch-architecture-context.sh")) as f:
            script = f.read()
        assert "Could not detect latest architecture version" in script, \
            "fetch-architecture-context.sh must keep main's dynamic " \
            "version detection when the flag is off"
        assert 'ARCHITECTURE_VERSION="rhoai-' not in script, \
            "the version must not be hardcoded in the script"

    def test_resolver_config_derives_the_architecture_version(self):
        """resolver.yaml selects the release at load (newest by the shared
        rule, optional pin) instead of hardcoding a version folder; the
        component map is the selected release's."""
        with open(os.path.join(self.ROOT, "config/resolver.yaml")) as f:
            config = yaml.safe_load(f)
        source = next(s for s in config["sources"] if s["id"] == "architecture")
        assert source["release"] == {"directory": "architecture",
                                     "prefix": "rhoai-"}
        assert [p for p in source["paths"] if p.startswith("architecture/")] == \
            ["architecture/{release}/"]
        assert config["repository_data"]["path"] == \
            "architecture/{release}/component-map.json"

    def test_repository_mode_reads_the_selected_release(self, tmp_path):
        """The repository-mode branch names the release the loader
        selected (manifest release.selected)."""
        import json
        import subprocess
        workdir = tmp_path / "run"
        snap = workdir / "tmp/repo-resolution/sources/architecture"
        (snap / "architecture/rhoai-3.7").mkdir(parents=True)
        # No `paths`: the version comes from release.selected alone, not
        # from parsing the declared paths.
        (workdir / "tmp/repo-resolution/sources/manifest.json").write_text(
            json.dumps({"sources": [
                {"id": "architecture", "role": "architecture",
                 "snapshot": "architecture",
                 "release": {"directory": "architecture",
                             "selected": "rhoai-3.7",
                             "selected_by": "newest"}}]}))
        script = os.path.join(self.ROOT, "scripts/fetch-architecture-context.sh")
        env = dict(os.environ, EPIC_CREATOR_REPOSITORY_MODE="true")
        env.pop("EPIC_SKIP_BOOTSTRAP", None)
        result = subprocess.run(["bash", script], cwd=workdir, env=env,
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip().endswith(
            ".context/architecture-context/architecture/rhoai-3.7")

    def test_sandbox_receives_flag_through_env_file(self):
        with open(os.path.join(self.ROOT, ".fullsend/epic-creator/epic-creator.yaml")) as f:
            harness = yaml.safe_load(f)
        entry = next(h for h in harness["host_files"]
                     if h["src"] == "epic-creator/repository-mode.env")
        assert entry["expand"] is True
        assert entry["dest"].startswith("/sandbox/workspace/.env.d/")
        with open(os.path.join(self.ROOT, ".fullsend/epic-creator/repository-mode.env")) as f:
            assert 'EPIC_CREATOR_REPOSITORY_MODE="${EPIC_CREATOR_REPOSITORY_MODE}"' in f.read()

    def _pre_script(self, workdir, flag):
        import shutil
        import subprocess
        repo = workdir / "repo"
        (repo / "scripts").mkdir(parents=True)
        for name in ("fetch-architecture-context.sh", "fetch_components.py"):
            (repo / "scripts" / name).write_text("")
        shutil.copy(os.path.join(self.ROOT, "scripts", "bootstrap.sh"),
                    repo / "scripts" / "bootstrap.sh")
        log = workdir / "calls.log"
        (repo / "scripts" / "repository_resolution.py").write_text(
            "import os, sys\n"
            f"open({str(log)!r}, 'a').write(sys.argv[1] + '\\n')\n"
            "v = os.environ.get('EPIC_CREATOR_REPOSITORY_MODE', '')\n"
            "if sys.argv[1] == 'flag':\n"
            "    if v not in ('', 'true', 'false'): sys.exit(2)\n"
            "    print('on' if v == 'true' else 'off')\n")
        env = dict(os.environ, TARGET_REPO_DIR=str(repo))
        env.pop("EPIC_CREATOR_REPOSITORY_MODE", None)
        if flag is not None:
            env["EPIC_CREATOR_REPOSITORY_MODE"] = flag
        script = os.path.join(self.ROOT, ".fullsend/epic-creator/pre-epic-creator.sh")
        result = subprocess.run(["bash", script], env=env, capture_output=True, text=True)
        calls = log.read_text().split() if log.exists() else []
        return result.returncode, calls

    def test_pre_script_ensures_sources_only_when_on(self, workdir):
        assert self._pre_script(workdir, "true") == (0, ["ensure-loaded"])

    @pytest.mark.parametrize("flag", [None, "", "false"])
    def test_pre_script_untouched_when_off(self, workdir, flag):
        assert self._pre_script(workdir, flag) == (0, [])

    def test_pre_script_stops_on_malformed_flag(self, workdir):
        code, calls = self._pre_script(workdir, "yes")
        assert code != 0 and calls == []



class TestGroupFromWorkload:
    """The resolver config follows the selected workload's group.

    The group is a property of the workload, not a separate input: the
    descriptor already declares it, so nothing else has to be told.
    """

    def _registry(self, monkeypatch, mapping):
        import workload
        monkeypatch.setattr(workload, "load_registry",
                            lambda *a, **k: mapping)

    def test_no_workload_keeps_the_default_config(self, monkeypatch):
        assert repository_resolution.resolver_config_path(env={}) == \
            repository_resolution.CONFIG_PATH

    def test_a_workload_with_no_group_keeps_the_default(self, monkeypatch):
        self._registry(monkeypatch, {"rhaistrat-strategy": {"id": "x"}})
        assert repository_resolution.resolver_config_path(
            workload_id="rhaistrat-strategy", env={}) == \
            repository_resolution.CONFIG_PATH

    def test_the_workloads_group_selects_its_config(self, tmp_path,
                                                    monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config" / "konflux").mkdir(parents=True)
        (tmp_path / "config" / "konflux" / "resolver.yaml").touch()
        self._registry(monkeypatch,
                       {"konflux-feature": {"group": "konflux"}})
        assert repository_resolution.resolver_config_path(
            workload_id="konflux-feature", env={}) == \
            os.path.join("config", "konflux", "resolver.yaml")

    def test_the_group_is_read_from_the_task_string(self, tmp_path,
                                                    monkeypatch):
        """On the host there is no pipeline state, so FULLSEND_TASK is
        where the selected workload is named."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config" / "konflux").mkdir(parents=True)
        (tmp_path / "config" / "konflux" / "resolver.yaml").touch()
        self._registry(monkeypatch,
                       {"konflux-feature": {"group": "konflux"}})
        env = {"FULLSEND_TASK": "/epic-decompose K-1 --workload konflux-feature"}
        assert repository_resolution.resolver_config_path(env=env) == \
            os.path.join("config", "konflux", "resolver.yaml")

    def test_a_declared_group_with_no_config_fails_loudly(self, tmp_path,
                                                          monkeypatch):
        """Better than silently resolving against another group's sources."""
        monkeypatch.chdir(tmp_path)
        self._registry(monkeypatch, {"w": {"group": "nosuch"}})
        with pytest.raises(repository_resolution.GroupError):
            repository_resolution.resolver_config_path(workload_id="w",
                                                       env={})

    def test_an_unreadable_registry_falls_back(self, monkeypatch):
        """At bootstrap an absent or broken registry is normal."""
        import workload
        def boom(*a, **k):
            raise RuntimeError("no registry")
        monkeypatch.setattr(workload, "load_registry", boom)
        assert repository_resolution.resolver_config_path(
            workload_id="anything", env={}) == \
            repository_resolution.CONFIG_PATH

    @pytest.mark.parametrize("bad", ["../etc", "a/b", "/abs", "Konflux",
                                     "-lead", "kon flux"])
    def test_group_name_cannot_escape_config(self, bad):
        with pytest.raises(repository_resolution.GroupError):
            repository_resolution.resolver_config_path(group=bad)

    @pytest.mark.parametrize("task,want", [
        ("/epic-decompose K-1 --workload konflux-feature", "konflux-feature"),
        ("--workload=konflux-feature", "konflux-feature"),
        ("/epic-decompose K-1", None),
        ("", None),
    ])
    def test_task_string_parsing(self, task, want):
        assert repository_resolution.workload_from_task(task) == want

    def test_cli_accepts_both_workload_spellings(self):
        assert repository_resolution._workload_arg(
            ["--workload", "konflux-feature"]) == "konflux-feature"
        assert repository_resolution._workload_arg(
            ["--workload=konflux-feature"]) == "konflux-feature"
        assert repository_resolution._workload_arg([]) is None
        with pytest.raises(ValueError):
            repository_resolution._workload_arg(["--nope"])



class TestConsumerConfigValidatedBeforeResolution:
    """ADR-0176: "a missing Jira field ID stops the run with an error",
    before resolution starts — not at submission after every repository has
    been resolved (epic-creator#185 point 5)."""

    def test_missing_field_stops_init(self, workdir, monkeypatch, capsys):
        monkeypatch.setenv(FLAG, "true")
        (workdir / "config").mkdir(exist_ok=True)
        (workdir / "config/resolver.yaml").write_text(
            "version: 1\ngroup: konflux\n")  # no jira section

        def must_not_run(*a, **k):
            raise AssertionError("sources must not load before the config "
                                 "is validated")
        monkeypatch.setattr(repository_resolution, "ensure_sources",
                            must_not_run)
        with pytest.raises(SystemExit):
            _init(monkeypatch)
        err = capsys.readouterr().err
        assert "repository_url_field" in err
        assert "EPIC_CREATOR_REPOSITORY_MODE off" in err

    def test_flag_off_does_not_require_the_field(self, workdir, monkeypatch):
        """A group with no field can still run, just not in repository mode."""
        (workdir / "config").mkdir(exist_ok=True)
        (workdir / "config/resolver.yaml").write_text(
            "version: 1\ngroup: konflux\n")
        monkeypatch.setenv(FLAG, "false")
        assert _init(monkeypatch)["repository_mode"] is False

    def test_validate_consumer_config_returns_the_field(self, tmp_path):
        cfg = tmp_path / "resolver.yaml"
        cfg.write_text("jira:\n  repository_url_field: customfield_10933\n")
        assert repository_resolution.validate_consumer_config(str(cfg)) == \
            "customfield_10933"
