#!/usr/bin/env python3
"""Tests for repository mode in scripts/submit.py (ADR-0176). Jira is mocked."""
import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest
import yaml

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
sys.path.insert(0, HERE)

import repository_resolution  # noqa: E402
import submit  # noqa: E402
from repository_resolution import COMMENT_MARKER  # noqa: E402
from resolution_fixtures import DASHBOARD_DOC, DASHBOARD_TEXT, snapshot  # noqa: E402

FIELD = "customfield_10933"
QUOTE = "The ODH Dashboard is the web UI for OpenShift AI"
RESOLVED = "artifacts/repo-resolution/RHAISTRAT-9001-result.json"
UNRESOLVED = "artifacts/repo-resolution/RHAISTRAT-9001-E002-result.json"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A verified run on disk: manifest, two results, two epics."""
    monkeypatch.chdir(tmp_path)
    manifest, root = snapshot(tmp_path / "src")
    (root / "architecture" / DASHBOARD_DOC).write_text(DASHBOARD_TEXT)
    monkeypatch.setattr(repository_resolution, "MANIFEST_PATH",
                        str(root / "manifest.json"))
    # The Jira URL field is consumer configuration, read from the resolver
    # config — not from the skill's manifest.
    config = tmp_path / "config" / "resolver.yaml"
    config.parent.mkdir()
    config.write_text(yaml.safe_dump({"jira": {"repository_url_field": FIELD}}))
    monkeypatch.setattr(repository_resolution, "CONFIG_PATH", str(config))
    res = tmp_path / "artifacts/repo-resolution"
    res.mkdir(parents=True)
    evidence = {"source": "architecture", "path": DASHBOARD_DOC, "quote": QUOTE}
    pairs = {
        "RHAISTRAT-9001": {
            "status": "resolved", "phase1": {"skipped": "no-components"},
            "repositories": [{"key": "odh-dashboard",
                              "namespace": "opendatahub-io",
                              "name": "odh-dashboard",
                              "url": "https://github.com/opendatahub-io/odh-dashboard",
                              "hint": "none", "evidence": [evidence]}],
            "overridden_hints": []},
        "RHAISTRAT-9001-E002": {
            "status": "unresolved", "phase1": {"skipped": "no-components"},
            "reason": "No architecture document describes the billing service.",
            "candidates": [], "evidence": []},
    }
    for stem, result in pairs.items():
        (res / f"{stem}-request.json").write_text(
            json.dumps({"description": "work", "components": []}))
        (res / f"{stem}-result.json").write_text(json.dumps(result))
    epics_dir = tmp_path / "artifacts/epic-tasks"
    epics_dir.mkdir(parents=True)
    base = {"parent_strat": "RHAISTRAT-9001", "component": "Dashboard",
            "team": "UI", "type": "Implementation", "priority": "P1"}
    for num, key, path in [(1, "odh-dashboard", RESOLVED), (2, None, UNRESOLVED)]:
        epic_id = f"RHAISTRAT-9001-E{num:03d}"
        (epics_dir / f"{epic_id}.md").write_text("---\n" + yaml.safe_dump(
            {**base, "epic_id": epic_id, "title": f"Epic {num}",
             "repository_key": key, "repository_resolution": path})
            + "---\n## Description\nWork.\n")
    # A verified run on disk includes the pipeline's validated-state
    # manifest; submit's preflight refuses to proceed without it.
    scripts = os.path.dirname(os.path.abspath(submit.__file__))
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import pipeline_state
    pipeline_state.record_manifest(["RHAISTRAT-9001"])
    return tmp_path


def _plan(env):
    epics = submit._scan_epics("artifacts", "RHAISTRAT-9001")
    plan = submit._build_plan(epics, None)
    assert submit._attach_repositories("RHAISTRAT-9001", epics, plan) is None
    return plan


class TestPublication:
    def test_resolved_epic_gets_url_and_evidence(self, env):
        resolved = _plan(env)[0]["repository"]
        assert resolved["status"] == "resolved"
        assert resolved["url"] == "https://github.com/opendatahub-io/odh-dashboard"
        assert resolved["field_id"] == FIELD
        assert QUOTE in resolved["evidence_md"]
        assert "a" * 40 in resolved["evidence_md"]  # the pinned source SHA
        assert DASHBOARD_DOC in resolved["evidence_md"]

    def test_unresolved_epic_gets_reason_and_warning(self, env):
        unresolved = _plan(env)[1]["repository"]
        assert unresolved["status"] == "unresolved" and unresolved["url"] is None
        assert COMMENT_MARKER in unresolved["comment_md"]
        assert "billing service" in unresolved["comment_md"]
        assert "**Candidates:**" in unresolved["comment_md"]

    def test_inconsistent_epic_blocks_the_strategy(self, env):
        path = env / "artifacts/epic-tasks/RHAISTRAT-9001-E001.md"
        path.write_text(path.read_text().replace("odh-dashboard", "kserve"))
        epics = submit._scan_epics("artifacts", "RHAISTRAT-9001")
        plan = submit._build_plan(epics, None)
        problem = submit._attach_repositories("RHAISTRAT-9001", epics, plan)
        assert "'kserve' is not in" in problem

    def test_unresolved_candidate_lookup_failure_still_publishes(self, env):
        """A candidate whose details cannot be looked up (an entry with no
        namespace) falls back to the raw key instead of blocking the
        whole strategy's publication."""
        path = env / "artifacts/repo-resolution/RHAISTRAT-9001-E002-result.json"
        result = json.loads(path.read_text())
        result["candidates"] = ["broken"]
        path.write_text(json.dumps(result))
        _, data, _ = submit._scan_epics("artifacts", "RHAISTRAT-9001")[1]
        published = repository_resolution.publication(data)
        assert published["status"] == "unresolved"
        assert "- `broken`" in published["comment_md"]

    def test_preexisting_epics_resync_their_url_field(self, env):
        """A retry that changes the resolution must not leave the old URL
        on an already-created epic, nor any URL beside an unresolved
        warning."""
        for num in (1, 2):
            path = env / f"artifacts/epic-tasks/RHAISTRAT-9001-E{num:03d}.md"
            path.write_text(path.read_text().replace(
                "parent_strat:", f"jira_key: RHAI-{num}\nparent_strat:"))
        plan = _plan(env)
        with patch.object(submit, "api_call_with_retry") as put, \
                patch.object(submit, "_get_existing_attachments",
                             return_value={}), \
                patch.object(submit, "add_attachment"), \
                patch.object(submit, "get_comments", return_value=[]), \
                patch.object(submit, "add_comment"):
            assert submit._publish_repository_info(
                "s", "u", "t", plan,
                {"RHAISTRAT-9001-E001": "RHAI-1",
                 "RHAISTRAT-9001-E002": "RHAI-2"}) == 0
        fields = [call.kwargs["body"]["fields"] for call in put.call_args_list]
        assert {FIELD: "https://github.com/opendatahub-io/odh-dashboard"} in fields
        assert {FIELD: None} in fields  # unresolved: the old URL is cleared

    def test_config_without_jira_field_blocks_publication(self, env):
        """A consumer configuration that declares no jira section cannot
        publish a URL."""
        from pathlib import Path
        Path(repository_resolution.CONFIG_PATH).write_text("group: test\n")
        _, data, _ = submit._scan_epics("artifacts", "RHAISTRAT-9001")[0]
        with pytest.raises(ValueError, match="repository_url_field"):
            repository_resolution.publication(data)

    def test_missing_manifest_blocks_the_strategy(self, env, monkeypatch):
        monkeypatch.setattr(repository_resolution, "MANIFEST_PATH", "nope.json")
        epics = submit._scan_epics("artifacts", "RHAISTRAT-9001")
        plan = submit._build_plan(epics, None)
        assert "repository check failed" in \
            submit._attach_repositories("RHAISTRAT-9001", epics, plan)

    def test_custom_artifacts_dir_checks_the_submitted_epics(self, env):
        """A --artifacts-dir run validates the epics it submits, not the
        ones sitting in the default artifacts/ directory — and reads its
        results from the custom tree, not from whatever same-named files
        sit in the default one."""
        import shutil
        custom = env / "run-artifacts"
        (custom / "epic-tasks").mkdir(parents=True)
        for num in (1, 2):
            shutil.copy(env / f"artifacts/epic-tasks/RHAISTRAT-9001-E{num:03d}.md",
                        custom / "epic-tasks")
        # The custom tree is self-contained: results and requests come
        # along with the epics.
        (custom / "repo-resolution").mkdir()
        for f in (env / "artifacts/repo-resolution").iterdir():
            shutil.copy(f, custom / "repo-resolution")
        # A broken epic in the default dir must not block the custom run...
        bad = env / "artifacts/epic-tasks/RHAISTRAT-9001-E003.md"
        bad.write_text("---\n" + yaml.safe_dump({
            "epic_id": "RHAISTRAT-9001-E003", "title": "Bad",
            "parent_strat": "RHAISTRAT-9001", "component": "X", "team": "X",
            "type": "Implementation", "priority": "P1",
            "repository_key": "kserve",
            "repository_resolution": RESOLVED}) + "---\n## Bad\n")
        epics = submit._scan_epics("run-artifacts", "RHAISTRAT-9001")
        plan = submit._build_plan(epics, None)
        assert submit._attach_repositories(
            "RHAISTRAT-9001", epics, plan, "run-artifacts") is None
        # ...and a broken epic in the custom dir must block it.
        shutil.copy(bad, custom / "epic-tasks/RHAISTRAT-9001-E003.md")
        epics = submit._scan_epics("run-artifacts", "RHAISTRAT-9001")
        plan = submit._build_plan(epics, None)
        problem = submit._attach_repositories(
            "RHAISTRAT-9001", epics, plan, "run-artifacts")
        assert "'kserve' is not in" in problem


class TestFieldCheck:
    def _api(self, fields_pages, type_pages=None):
        def api_call(server, path, user, token, body=None, method=None):
            base = path.split("?")[0]
            if type_pages is None:
                if base.endswith("/issuetypes"):
                    return {"issueTypes": [{"id": "10000", "name": "Epic"}],
                            "total": 1, "isLast": True}
            elif base.endswith("/issuetypes"):
                return type_pages.pop(0)
            return fields_pages.pop(0)
        return api_call

    def test_url_field_passes(self):
        pages = [{"fields": [{"fieldId": FIELD, "schema": {
            "type": "string",
            "custom": "com.atlassian.jira.plugin.system.customfieldtypes:url"}}],
            "total": 1}]
        with patch.object(submit, "api_call_with_retry", self._api(pages)):
            submit._check_repository_field("s", "u", "t", FIELD)

    def test_field_found_on_second_page(self):
        url = {"fieldId": FIELD, "schema": {"custom": "x:url"}}
        pages = [{"fields": [{"fieldId": "summary", "schema": {}}], "total": 2},
                 {"fields": [url], "total": 2}]
        with patch.object(submit, "api_call_with_retry", self._api(pages)):
            submit._check_repository_field("s", "u", "t", FIELD)

    def test_non_url_field_is_rejected(self):
        pages = [{"fields": [{"fieldId": FIELD, "schema": {"custom": "x:textfield"}}],
                  "total": 1}]
        with patch.object(submit, "api_call_with_retry", self._api(pages)):
            with pytest.raises(submit.JiraReadError, match="not a URL field"):
                submit._check_repository_field("s", "u", "t", FIELD)

    def test_missing_field_is_rejected(self):
        pages = [{"fields": [], "total": 0}]
        with patch.object(submit, "api_call_with_retry", self._api(pages)):
            with pytest.raises(submit.JiraReadError, match="create screen"):
                submit._check_repository_field("s", "u", "t", FIELD)

    def test_epic_type_found_on_second_page(self):
        url = {"fieldId": FIELD, "schema": {"custom": "x:url"}}
        type_pages = [
            {"issueTypes": [{"id": "90000", "name": "Task"}], "total": 2},
            {"issueTypes": [{"id": "10000", "name": "Epic"}], "total": 2,
             "isLast": True},
        ]
        pages = [{"fields": [url], "total": 1}]
        with patch.object(submit, "api_call_with_retry",
                          self._api(pages, type_pages)):
            submit._check_repository_field("s", "u", "t", FIELD)

    def test_epic_type_only_on_first_page_is_not_missed(self):
        """A truncated first page must not end the search early."""
        type_pages = [
            {"issueTypes": [{"id": "10000", "name": "Epic"}], "total": 3},
            {"issueTypes": [{"id": "90000", "name": "Task"}], "total": 3,
             "isLast": True},
        ]
        url = {"fieldId": FIELD, "schema": {"custom": "x:url"}}
        pages = [{"fields": [url], "total": 1}]
        with patch.object(submit, "api_call_with_retry",
                          self._api(pages, type_pages)):
            submit._check_repository_field("s", "u", "t", FIELD)

    def test_non_object_metadata_is_a_jira_error(self):
        pages = [None]
        with patch.object(submit, "api_call_with_retry", self._api(pages)):
            with pytest.raises(submit.JiraReadError, match="instead of an object"):
                submit._check_repository_field("s", "u", "t", FIELD)

    def test_malformed_collection_is_a_jira_error(self):
        pages = [{"fields": "not-a-list"}]
        with patch.object(submit, "api_call_with_retry", self._api(pages)):
            with pytest.raises(submit.JiraReadError, match="malformed collection"):
                submit._check_repository_field("s", "u", "t", FIELD)


class TestJiraWrites:
    def test_create_sets_url_field_only_for_resolved(self, env):
        plan = _plan(env)
        with patch.object(submit, "create_issue",
                          side_effect=["RHAI-1", "RHAI-2"]) as create:
            submit._create_epics("s", "u", "t", plan, "RHAISTRAT-9001")
        first, second = create.call_args_list
        assert first.kwargs["extra_fields"] == {
            FIELD: "https://github.com/opendatahub-io/odh-dashboard"}
        assert second.kwargs["extra_fields"] is None

    def test_publish_attaches_evidence_and_warns(self, env):
        plan = _plan(env)
        keys = {"RHAISTRAT-9001-E001": "RHAI-1", "RHAISTRAT-9001-E002": "RHAI-2"}
        with patch.object(submit, "_get_existing_attachments", return_value={}), \
                patch.object(submit, "add_attachment") as attach, \
                patch.object(submit, "get_comments", return_value=[]), \
                patch.object(submit, "add_comment") as comment:
            assert submit._publish_repository_info("s", "u", "t", plan, keys) == 0
        attach.assert_called_once()
        assert attach.call_args.args[3:5] == ("RHAI-1", "RHAI-1-repository-evidence.md")
        comment.assert_called_once()
        assert comment.call_args.args[3] == "RHAI-2"

    def test_stale_warning_removed_when_epic_becomes_resolved(self, env):
        """An epic unresolved last run (warning comment) and resolved now
        gets the stale warning deleted next to its new evidence. Only a
        pre-existing epic can carry one — a freshly created epic never
        pays the comments round trip."""
        # Freshly created (no jira_key): no comments lookup at all.
        fresh_plan = _plan(env)
        with patch.object(submit, "get_comments") as get_fresh, \
                patch.object(submit, "_get_existing_attachments",
                             return_value={}), \
                patch.object(submit, "add_attachment"):
            submit._publish_repository_info(
                "s", "u", "t", [fresh_plan[0]],
                {"RHAISTRAT-9001-E001": "RHAI-1"})
        get_fresh.assert_not_called()

        # Pre-existing (jira_key in frontmatter): the stale warning goes.
        path = env / "artifacts/epic-tasks/RHAISTRAT-9001-E001.md"
        path.write_text(path.read_text().replace(
            "parent_strat:", "jira_key: RHAI-1\nparent_strat:"))
        plan = _plan(env)
        existing = [{"id": "1001",
                     "body": submit.markdown_to_adf(f"**{COMMENT_MARKER}**")}]
        with patch.object(submit, "get_comments", return_value=existing), \
                patch.object(submit, "api_call_with_retry"), \
                patch.object(submit, "delete_comment") as delete, \
                patch.object(submit, "_get_existing_attachments",
                             return_value={}), \
                patch.object(submit, "add_attachment"):
            submit._publish_repository_info(
                "s", "u", "t", [plan[0]], {"RHAISTRAT-9001-E001": "RHAI-1"})
        delete.assert_called_once_with("s", "u", "t", "RHAI-1", "1001")

    def test_stale_evidence_removed_when_epic_becomes_unresolved(self, env):
        """The mirror transition: an epic resolved last run (evidence
        attachment) and unresolved now gets the stale evidence deleted
        next to its warning — no contradictory artifacts left behind."""
        epic = env / "artifacts/epic-tasks/RHAISTRAT-9001-E002.md"
        epic.write_text(epic.read_text().replace(
            "parent_strat:", "jira_key: RHAI-2\nparent_strat:"))
        plan = _plan(env)
        existing = {"RHAI-2-repository-evidence.md": "att-9"}
        with patch.object(submit, "_get_existing_attachments",
                          return_value=existing) as attachments, \
                patch.object(submit, "api_call_with_retry"), \
                patch.object(submit, "delete_attachment") as delete, \
                patch.object(submit, "get_comments", return_value=[]), \
                patch.object(submit, "add_comment"):
            submit._publish_repository_info(
                "s", "u", "t", [plan[1]], {"RHAISTRAT-9001-E002": "RHAI-2"})
        delete.assert_called_once_with("s", "u", "t", "att-9")
        assert attachments.call_count == 1

    def test_delete_comment_treats_404_as_already_removed(self):
        import urllib.error

        import jira_utils
        gone = urllib.error.HTTPError("u", 404, "Not Found", None, None)
        with patch.object(jira_utils, "api_call_with_retry", side_effect=gone):
            jira_utils.delete_comment("s", "u", "t", "K", "1")  # no raise
        real = urllib.error.HTTPError("u", 500, "Server Error", None, None)
        with patch.object(jira_utils, "api_call_with_retry", side_effect=real):
            with pytest.raises(urllib.error.HTTPError):
                jira_utils.delete_comment("s", "u", "t", "K", "1")

    def test_warning_comment_is_not_duplicated_on_rerun(self, env):
        epic = env / "artifacts/epic-tasks/RHAISTRAT-9001-E002.md"
        epic.write_text(epic.read_text().replace(
            "parent_strat:", "jira_key: RHAI-2\nparent_strat:"))
        plan = _plan(env)
        existing = [{"body": submit.markdown_to_adf(f"**{COMMENT_MARKER}**")}]
        with patch.object(submit, "get_comments", return_value=existing), \
                patch.object(submit, "add_comment") as comment:
            submit._publish_repository_info(
                "s", "u", "t", [plan[1]], {"RHAISTRAT-9001-E002": "RHAI-2"})
        comment.assert_not_called()

    def test_bad_field_blocks_all_writes(self, env):
        plan = _plan(env)
        with patch.object(submit, "verify_jira_auth"), \
                patch.object(submit, "get_issue",
                             return_value={"key": "RHAISTRAT-9001"}), \
                patch.object(submit, "has_existing_epics", return_value=False), \
                patch.object(submit, "_check_repository_field",
                             side_effect=submit.JiraReadError("not a URL field")), \
                patch.object(submit, "create_issue") as create:
            created, errors = submit._submit_strategy(
                "s", "u", "t", "RHAISTRAT-9001", plan, dry_run=False)
        assert (created, errors) == (0, 1)
        create.assert_not_called()

    def test_flag_off_plan_has_no_repository(self, env):
        epics = submit._scan_epics("artifacts", "RHAISTRAT-9001")
        plan = submit._build_plan(epics, None)
        assert all("repository" not in entry for entry in plan)
        with patch.object(submit, "create_issue",
                          side_effect=["RHAI-1", "RHAI-2"]) as create:
            submit._create_epics("s", "u", "t", plan, "RHAISTRAT-9001")
        assert all(c.kwargs["extra_fields"] is None for c in create.call_args_list)


class TestJiraUtils:
    def test_create_issue_merges_extra_fields(self):
        import jira_utils
        with patch.object(jira_utils, "api_call_with_retry",
                          return_value={"key": "RHAI-1"}) as call:
            jira_utils.create_issue("s", "u", "t", "RHAI", "Epic", "T", {}, "Major",
                                    extra_fields={FIELD: "https://github.com/a/b"})
        assert call.call_args.kwargs["body"]["fields"][FIELD] == "https://github.com/a/b"
