#!/usr/bin/env python3
"""Tests for scripts/fetch_strategy.py — strategy fetching and attachment handling."""
import errno
import io
import os
import runpy
import sys
import urllib.error
from http.client import BadStatusLine, HTTPResponse, IncompleteRead, RemoteDisconnected
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from pathlib import Path
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
from fetch_strategy import (_find_strategy_attachment, _search_issues,
                            _write_strategy, cmd_fetch, cmd_fetch_one)
from jira_utils import JiraReadError, safe_error_message



def _bind_workload(root, wid):
    """Test-side selection: write the binding like a run's state."""
    import pathlib
    (pathlib.Path(root) / "tmp").mkdir(exist_ok=True)
    (pathlib.Path(root) / "tmp/pipeline-state.yaml").write_text(
        yaml.safe_dump({"workload_id": wid}))


class TestFindStrategyAttachment:
    """Tests for _find_strategy_attachment helper."""

    def test_matches_strategy_md(self):
        attachments = [
            {"filename": "RHAISTRAT-1234-strategy.md",
             "content": "https://jira.example.com/att/1", "size": 5000,
             "created": "2026-01-01T00:00:00Z"},
        ]
        result = _find_strategy_attachment(attachments, "RHAISTRAT-1234")
        assert result is not None
        fn, url, size = result
        assert fn == "RHAISTRAT-1234-strategy.md"
        assert size == 5000

    def test_ignores_review_files(self):
        attachments = [
            {"filename": "RHAISTRAT-1234-review.md",
             "content": "https://jira.example.com/att/1", "size": 3000,
             "created": "2026-01-01T00:00:00Z"},
        ]
        assert _find_strategy_attachment(attachments, "RHAISTRAT-1234") is None

    def test_ignores_non_md_files(self):
        attachments = [
            {"filename": "screenshot.png",
             "content": "https://jira.example.com/att/1", "size": 50000,
             "created": "2026-01-01T00:00:00Z"},
        ]
        assert _find_strategy_attachment(attachments, "RHAISTRAT-1234") is None

    def test_ignores_non_strategy_md(self):
        attachments = [
            {"filename": "some-notes.md",
             "content": "https://jira.example.com/att/1", "size": 5000,
             "created": "2026-01-01T00:00:00Z"},
        ]
        assert _find_strategy_attachment(attachments, "RHAISTRAT-1234") is None

    def test_returns_none_for_empty_list(self):
        assert _find_strategy_attachment([], "RHAISTRAT-1234") is None

    def test_returns_none_for_none(self):
        assert _find_strategy_attachment(None, "RHAISTRAT-1234") is None

    def test_picks_most_recent_revision(self):
        attachments = [
            {"filename": "RHAISTRAT-1234-strategy.md",
             "content": "https://jira.example.com/att/old", "size": 2000,
             "created": "2026-01-01T00:00:00Z"},
            {"filename": "RHAISTRAT-1234-strategy.md",
             "content": "https://jira.example.com/att/new", "size": 5000,
             "created": "2026-05-15T00:00:00Z"},
        ]
        fn, url, size = _find_strategy_attachment(attachments, "RHAISTRAT-1234")
        assert url == "https://jira.example.com/att/new"

    def test_empty_newest_revision_is_missing_not_fallback(self):
        """AISDLC-991 WI-08 (round-3 4a): pick the newest revision first,
        THEN classify empties — a newer empty KEY-strategy.md must not
        resurrect an older revision's stale body."""
        attachments = [
            {"filename": "RHAISTRAT-1234-strategy.md",
             "content": "https://jira.example.com/att/old", "size": 2000,
             "created": "2026-01-01T00:00:00Z"},
            {"filename": "RHAISTRAT-1234-strategy.md",
             "content": "https://jira.example.com/att/new", "size": 0,
             "created": "2026-05-15T00:00:00Z"},
        ]
        assert _find_strategy_attachment(
            attachments, "RHAISTRAT-1234") is None

    def test_does_not_match_bare_key_md(self):
        """Only matches -strategy.md, not bare RHAISTRAT-NNNN.md."""
        attachments = [
            {"filename": "RHAISTRAT-1234.md",
             "content": "https://jira.example.com/att/1", "size": 5000,
             "created": "2026-01-01T00:00:00Z"},
        ]
        assert _find_strategy_attachment(attachments, "RHAISTRAT-1234") is None


class TestWriteStrategyAttachment:
    """Tests for attachment integration in _write_strategy."""

    def _make_issue(self, key="RHAISTRAT-1234", description="Short desc",
                    attachments=None):
        return {
            "key": key,
            "fields": {
                "summary": "Test Strategy",
                "description": description,
                "labels": [],
                "issuelinks": [],
                "status": {"name": "Refined"},
                "priority": {"name": "Major"},
                "attachment": attachments or [],
            },
        }

    def test_uses_attachment_content(self, tmp_path):
        os.chdir(tmp_path)
        attach_body = b"# Full Strategy\n\nComplete content here."
        issue = self._make_issue(attachments=[
            {"filename": "RHAISTRAT-1234-strategy.md",
             "content": "https://jira.example.com/att/1", "size": len(attach_body),
             "created": "2026-01-01T00:00:00Z"},
        ])
        with patch("fetch_strategy.download_attachment", return_value=attach_body):
            path = _write_strategy(issue, output_dir=str(tmp_path / "out"),
                                   server="https://jira.example.com",
                                   user="u", token="t")
        with open(path) as f:
            content = f.read()
        assert "Complete content here." in content
        assert "Short desc" not in content

    def test_records_attachment_source_in_frontmatter(self, tmp_path):
        os.chdir(tmp_path)
        issue = self._make_issue(attachments=[
            {"filename": "RHAISTRAT-1234-strategy.md",
             "content": "https://jira.example.com/att/1", "size": 100,
             "created": "2026-01-01T00:00:00Z"},
        ])
        with patch("fetch_strategy.download_attachment", return_value=b"content"):
            path = _write_strategy(issue, output_dir=str(tmp_path / "out"),
                                   server="https://jira.example.com",
                                   user="u", token="t")
        with open(path) as f:
            raw = f.read()
        # Parse frontmatter between --- markers
        parts = raw.split("---", 2)
        fm = yaml.safe_load(parts[1])
        assert fm["attachment_source"] == "RHAISTRAT-1234-strategy.md"

    def test_falls_back_to_description_without_credentials(self, tmp_path):
        os.chdir(tmp_path)
        issue = self._make_issue(attachments=[
            {"filename": "RHAISTRAT-1234-strategy.md",
             "content": "https://jira.example.com/att/1", "size": 100,
             "created": "2026-01-01T00:00:00Z"},
        ])
        # No server/user/token passed — should use description
        path = _write_strategy(issue, output_dir=str(tmp_path / "out"))
        with open(path) as f:
            content = f.read()
        assert "Short desc" in content

    def test_falls_back_to_description_on_download_error(self, tmp_path):
        os.chdir(tmp_path)
        issue = self._make_issue(attachments=[
            {"filename": "RHAISTRAT-1234-strategy.md",
             "content": "https://jira.example.com/att/1", "size": 100,
             "created": "2026-01-01T00:00:00Z"},
        ])
        with patch("fetch_strategy.download_attachment",
                   side_effect=ValueError("too large")):
            path = _write_strategy(issue, output_dir=str(tmp_path / "out"),
                                   server="https://jira.example.com",
                                   user="u", token="t")
        with open(path) as f:
            content = f.read()
        assert "Short desc" in content

    def test_no_attachment_source_without_attachment(self, tmp_path):
        os.chdir(tmp_path)
        issue = self._make_issue(attachments=[])
        path = _write_strategy(issue, output_dir=str(tmp_path / "out"))
        with open(path) as f:
            raw = f.read()
        parts = raw.split("---", 2)
        fm = yaml.safe_load(parts[1])
        assert "attachment_source" not in fm


class TestDownloadAttachmentValidation:
    """Tests for download_attachment security checks."""

    def test_rejects_http_url(self):
        from jira_utils import download_attachment
        with pytest.raises(ValueError, match="non-HTTPS"):
            download_attachment("http://jira.example.com/att/1", "u", "t")

    def test_rejects_file_url(self):
        from jira_utils import download_attachment
        with pytest.raises(ValueError, match="non-HTTPS"):
            download_attachment("file:///etc/passwd", "u", "t")

    def test_rejects_mismatched_host(self):
        from jira_utils import download_attachment
        with pytest.raises(ValueError, match="does not match"):
            download_attachment("https://evil.com/att/1", "u", "t",
                               server="https://jira.example.com")

    def test_rejects_oversized_content_length(self):
        from jira_utils import download_attachment
        mock_resp = MagicMock()
        mock_resp.headers = {"Content-Length": "2000000"}
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        with patch("urllib.request.urlopen", return_value=mock_resp):
            with pytest.raises(ValueError, match="too large"):
                download_attachment("https://jira.example.com/att/1", "u", "t",
                                   max_bytes=1000)

    def test_rejects_oversized_response_body(self):
        from jira_utils import download_attachment
        mock_resp = MagicMock()
        mock_resp.headers = {}
        mock_resp.read.return_value = b"x" * 1001
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        with patch("urllib.request.urlopen", return_value=mock_resp):
            with pytest.raises(ValueError, match="too large"):
                download_attachment("https://jira.example.com/att/1", "u", "t",
                                   max_bytes=1000)

    def test_does_not_retry_4xx(self):
        from jira_utils import download_attachment
        error = urllib.error.HTTPError(
            "https://jira.example.com/att/1", 403, "Forbidden", {}, None)
        with patch("urllib.request.urlopen", side_effect=error):
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                download_attachment("https://jira.example.com/att/1", "u", "t")
            assert exc_info.value.code == 403

    def test_retries_5xx(self):
        from jira_utils import download_attachment
        error = urllib.error.HTTPError(
            "https://jira.example.com/att/1", 502, "Bad Gateway", {}, None)
        mock_resp = MagicMock()
        mock_resp.headers = {}
        mock_resp.read.return_value = b"ok"
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        with patch("urllib.request.urlopen",
                   side_effect=[error, mock_resp]) as mock_open:
            with patch("time.sleep"):  # skip wait
                result = download_attachment(
                    "https://jira.example.com/att/1", "u", "t")
        assert result == b"ok"
        assert mock_open.call_count == 2


class TestSkipIfHasEpicsFlag:
    """Tests for --skip-if-has-epics flag in cmd_fetch."""

    def _make_issues(self, count=3):
        return [
            {"key": f"RHAISTRAT-{i}",
             "fields": {
                 "summary": f"Strategy {i}",
                 "description": f"Desc {i}",
                 "labels": [], "issuelinks": [],
                 "status": {"name": "Refined"},
                 "priority": {"name": "Major"},
                 "attachment": [],
             }}
            for i in range(1, count + 1)
        ]

    @staticmethod
    def _no_child_epics(server, path, user, token):
        key = parse_qs(urlsplit(path).query)["jql"][0].split()[2]
        return {"issues": [{"key": key}], "isLast": True}

    def test_skips_strategies_with_epics(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        issues = self._make_issues(3)

        def mock_has_epics(issue, s, u, t, identity=None):
            return issue["key"] == "RHAISTRAT-2"

        ids_file = str(tmp_path / "ids.txt")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues",
                   return_value=issues), \
             patch("fetch_strategy._has_existing_epics",
                   side_effect=mock_has_epics):
            from fetch_strategy import cmd_fetch
            cmd_fetch(["some jql", "--ids-file", ids_file,
                       "--skip-if-has-epics"])

        with open(ids_file) as f:
            ids = f.read().strip().split("\n")
        assert ids == ["RHAISTRAT-1", "RHAISTRAT-3"]

    def test_fetches_strategy_with_outcome_and_skips_epics(self, tmp_path,
                                                         monkeypatch):
        monkeypatch.chdir(tmp_path)
        issues = self._make_issues(3)
        for issue, issue_type in zip(issues, ["Outcome", "Epic", "Outcome"]):
            issue["fields"]["issuelinks"] = [{
                "type": {"name": "Incorporates", "outward": "incorporates"},
                "outwardIssue": {
                    "key": "RHAI-100",
                    "fields": {"issuetype": {"name": issue_type}},
                },
            }]

        ids_file = tmp_path / "ids.txt"
        with patch("fetch_strategy.require_env", return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues", return_value=issues), \
             patch("jira_utils.api_call_with_retry", side_effect=[
                 {"issues": [{"key": "RHAISTRAT-1"}], "isLast": True},
                 {"issues": [{"key": "RHOAIENG-100"}], "isLast": True},
             ]):
            from fetch_strategy import cmd_fetch
            cmd_fetch(["some jql", "--ids-file", str(ids_file),
                       "--skip-if-has-epics"])

        assert ids_file.read_text().splitlines() == ["RHAISTRAT-1"]
        strategy_dir = tmp_path / "artifacts" / "strat-tasks"
        assert (strategy_dir / "RHAISTRAT-1.md").exists()
        assert not (strategy_dir / "RHAISTRAT-2.md").exists()
        assert not (strategy_dir / "RHAISTRAT-3.md").exists()

    @pytest.mark.parametrize("lookup_result", [
        pytest.param({"fields": {}}, id="unresolved-type"),
        pytest.param(urllib.error.HTTPError(
            "https://jira.example.com/issue/RHAI-100", 403, "Forbidden", {}, None),
            id="forbidden"),
        pytest.param(urllib.error.HTTPError(
            "https://jira.example.com/issue/RHAI-100", 404, "Not Found", {}, None),
            id="not-found"),
        pytest.param(urllib.error.URLError("lookup failed"), id="network-error"),
        pytest.param(TimeoutError("lookup timed out"), id="timeout"),
        pytest.param(RemoteDisconnected("connection closed"), id="disconnected"),
        pytest.param(IncompleteRead(b"partial"), id="incomplete-read"),
        pytest.param(BadStatusLine("invalid status"), id="bad-status-line"),
        pytest.param(ConnectionResetError("connection reset"), id="connection-reset"),
        pytest.param(None, id="empty-response"),
    ])
    def test_failed_link_lookup_does_not_abort_batch(
            self, tmp_path, monkeypatch, capsys, lookup_result):
        monkeypatch.chdir(tmp_path)
        issues = self._make_issues(4)
        issues[1]["fields"]["issuelinks"] = [{
            "type": {"name": "Incorporates"},
            "outwardIssue": {"key": "RHAI-100"},
        }]
        issues[3]["fields"]["issuelinks"] = [{
            "type": {"name": "Incorporates"},
            "outwardIssue": {
                "key": "RHAI-101",
                "fields": {"issuetype": {"name": "Epic"}},
            },
        }]

        ids_file = tmp_path / "ids.txt"
        with patch("fetch_strategy.require_env", return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues", return_value=issues), \
             patch("jira_utils.get_issue", side_effect=[lookup_result]), \
             patch("jira_utils.api_call_with_retry", side_effect=self._no_child_epics):
            from fetch_strategy import cmd_fetch
            cmd_fetch(["some jql", "--ids-file", str(ids_file),
                       "--skip-if-has-epics"])

        assert ids_file.read_text().splitlines() == ["RHAISTRAT-1", "RHAISTRAT-3"]
        strategy_dir = tmp_path / "artifacts" / "strat-tasks"
        assert sorted(path.name for path in strategy_dir.iterdir()) == [
            "RHAISTRAT-1.md", "RHAISTRAT-3.md",
        ]
        stderr = capsys.readouterr().err
        assert "WARNING: Skipped RHAISTRAT-2: could not check existing epics:" in stderr
        reason = (safe_error_message(lookup_result) if isinstance(lookup_result, Exception)
                  else "Cannot determine issue type for RHAI-100")
        assert reason in stderr
        assert "Skipped 1 strategies with existing epics" in stderr
        assert "Skipped 1 strategies because existing epics could not be checked" in stderr
        assert "Fetched 2 strategies" in stderr

    @pytest.mark.parametrize("error", [
        pytest.param(IncompleteRead(b"partial"), id="incomplete-read"),
        pytest.param(BadStatusLine("invalid status"), id="bad-status-line"),
    ])
    def test_failed_parent_check_does_not_abort_batch(
            self, tmp_path, monkeypatch, capsys, error):
        monkeypatch.chdir(tmp_path)
        ids_file = tmp_path / "ids.txt"
        with patch("fetch_strategy.require_env", return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues", return_value=self._make_issues(3)), \
             patch("jira_utils.api_call_with_retry", side_effect=[
                 {"issues": [{"key": "RHAISTRAT-1"}], "isLast": True}, error,
                 {"issues": [{"key": "RHAISTRAT-3"}], "isLast": True},
             ]):
            from fetch_strategy import cmd_fetch
            cmd_fetch(["some jql", "--ids-file", str(ids_file),
                       "--skip-if-has-epics"])

        assert ids_file.read_text().splitlines() == ["RHAISTRAT-1", "RHAISTRAT-3"]
        strategy_dir = tmp_path / "artifacts" / "strat-tasks"
        assert sorted(path.name for path in strategy_dir.iterdir()) == [
            "RHAISTRAT-1.md", "RHAISTRAT-3.md",
        ]
        stderr = capsys.readouterr().err
        assert "WARNING: Skipped RHAISTRAT-2: could not check existing epics:" in stderr
        assert safe_error_message(error) in stderr
        assert "Fetched 2 strategies" in stderr

    @pytest.mark.parametrize("check_results, expected_exit", [
        pytest.param([
            urllib.error.URLError("lookup failed"),
            urllib.error.URLError("lookup failed"),
        ], 1, id="all-checks-failed"),
        pytest.param([
            {"issues": [{"key": "RHAI-100"}], "isLast": True},
            urllib.error.URLError("lookup failed"),
        ], 1, id="existing-epics-and-failed-check"),
        pytest.param([
            {"issues": [{"key": "RHAI-100"}], "isLast": True},
            {"issues": [{"key": "RHAI-101"}], "isLast": True},
        ], 0, id="all-have-epics"),
        pytest.param([], 0, id="no-matching-strategies"),
    ])
    def test_empty_batch_exit_status(
            self, tmp_path, monkeypatch, capsys, check_results, expected_exit):
        monkeypatch.chdir(tmp_path)
        ids_file = tmp_path / "ids.txt"
        ids_file.write_text("RHAISTRAT-9999\n")
        with patch("fetch_strategy.require_env", return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues",
                   return_value=self._make_issues(len(check_results))), \
             patch("jira_utils.api_call_with_retry",
                   side_effect=check_results):
            from fetch_strategy import cmd_fetch
            args = ["some jql", "--ids-file", str(ids_file), "--skip-if-has-epics"]
            if expected_exit:
                with pytest.raises(JiraReadError, match="No strategies fetched"):
                    cmd_fetch(args)
            else:
                cmd_fetch(args)

        if expected_exit:
            assert not ids_file.exists()
        else:
            assert ids_file.read_text() == ""
        assert not (tmp_path / "artifacts" / "strat-tasks").exists()
        stderr = capsys.readouterr().err
        if expected_exit:
            failed_checks = sum(isinstance(result, Exception) for result in check_results)
            assert (f"Skipped {failed_checks} strategies because existing epics "
                    "could not be checked") in stderr
        else:
            assert "ERROR:" not in stderr

    def test_fetches_all_without_flag(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        issues = self._make_issues(2)

        ids_file = str(tmp_path / "ids.txt")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues",
                   return_value=issues):
            from fetch_strategy import cmd_fetch
            cmd_fetch(["some jql", "--ids-file", ids_file])

        with open(ids_file) as f:
            ids = f.read().strip().split("\n")
        assert ids == ["RHAISTRAT-1", "RHAISTRAT-2"]


class TestFetchSafety:
    def _issue(self, key="RHAISTRAT-9001"):
        return {"key": key, "fields": {
            "summary": "Strategy", "description": "Scoped work",
            "labels": [], "issuelinks": [], "attachment": [],
        }}

    def test_authenticated_empty_batch_replaces_stale_ids(self, tmp_path, capsys):
        ids_file = tmp_path / "ids.txt"
        ids_file.write_text("RHAISTRAT-9000\n")
        with patch("fetch_strategy.require_env", return_value=("s", "u", "t")), \
             patch("jira_utils.api_call_with_retry", side_effect=[
                 {"accountId": "test-account", "active": True},
                 {"issues": [], "isLast": True},
             ]), patch("fetch_strategy._write_strategy") as write_strategy:
            cmd_fetch(["some jql", "--ids-file", str(ids_file)])

        assert ids_file.read_text() == ""
        write_strategy.assert_not_called()
        assert "No work to decompose." in capsys.readouterr().err

    def test_expired_auth_removes_stale_ids_before_search(self, tmp_path):
        ids_file = tmp_path / "ids.txt"
        ids_file.write_text("RHAISTRAT-9000\n")
        with patch("fetch_strategy.require_env", return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth",
                   side_effect=JiraReadError("authentication failed")), \
             patch("fetch_strategy._search_issues") as search:
            with pytest.raises(JiraReadError, match="authentication"):
                cmd_fetch(["some jql", "--ids-file", str(ids_file)])

        assert not ids_file.exists()
        search.assert_not_called()

    def test_missing_credentials_also_invalidate_old_ids(self, tmp_path):
        ids_file = tmp_path / "ids.txt"
        ids_file.write_text("RHAISTRAT-9000\n")
        with patch("fetch_strategy.require_env", return_value=("s", "u", None)):
            with pytest.raises(JiraReadError, match="JIRA_TOKEN must be set"):
                cmd_fetch(["some jql", "--ids-file", str(ids_file)])
        assert not ids_file.exists()

    def test_false_empty_child_check_publishes_only_verified_strategy(self, tmp_path, capsys):
        ids_file = tmp_path / "ids.txt"
        ids_file.write_text("RHAISTRAT-9000\n")
        with patch("fetch_strategy.require_env", return_value=("s", "u", "t")), \
             patch("jira_utils.api_call_with_retry", side_effect=[
                 {"accountId": "test-account", "active": True},
                 {"issues": [self._issue(), self._issue("RHAISTRAT-9002")],
                  "isLast": True},
                 {"issues": [{"key": "RHAISTRAT-9001"}], "isLast": True},
                 {"issues": [], "isLast": True},
             ]), patch("fetch_strategy._write_strategy") as write_strategy:
            cmd_fetch(["some jql", "--ids-file", str(ids_file),
                       "--skip-if-has-epics"])

        assert ids_file.read_text().splitlines() == ["RHAISTRAT-9001"]
        write_strategy.assert_called_once_with(self._issue(), server="s", user="u", token="t")
        stderr = capsys.readouterr().err
        assert "WARNING: Skipped RHAISTRAT-9002" in stderr
        assert "empty or incomplete" in stderr

    def test_failed_ids_publication_leaves_no_partial_file(self, tmp_path):
        ids_file = tmp_path / "ids.txt"
        with patch("fetch_strategy.require_env", return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues", return_value=[self._issue()]), \
             patch("fetch_strategy._write_strategy"), \
             patch("fetch_strategy.os.replace", side_effect=OSError("write failed")):
            with pytest.raises(OSError):
                cmd_fetch(["some jql", "--ids-file", str(ids_file)])

        assert not ids_file.exists()
        assert not list(tmp_path.glob(".strategy-ids-*"))

    def test_fetch_one_reads_issue_without_redundant_auth_request(self, capsys):
        with patch("fetch_strategy.require_env", return_value=("s", "u", "t")), \
             patch("jira_utils.api_call_with_retry", return_value=self._issue()) as read, \
             patch("fetch_strategy._write_strategy", return_value="strategy.md"):
            cmd_fetch_one(["RHAISTRAT-9001"])

        read.assert_called_once()
        assert read.call_args.args[1].startswith("/issue/RHAISTRAT-9001?")
        assert capsys.readouterr().out.strip() == "strategy.md"

    @pytest.mark.parametrize("command", ["fetch", "fetch-one"])
    def test_cli_reports_auth_failure_and_recovery(
            self, tmp_path, monkeypatch, capsys, command):
        monkeypatch.chdir(tmp_path)
        script = os.path.join(os.path.dirname(__file__), "..", "scripts", "fetch_strategy.py")
        args = (["project = RHAISTRAT", "--ids-file", "ids.txt"]
                if command == "fetch" else ["RHAISTRAT-9001"])
        error = urllib.error.HTTPError("https://jira.example.com", 401,
                                       "private-response test-token", {}, None)
        with patch.dict(os.environ, {"JIRA_SERVER": "https://jira.example.com",
                                    "JIRA_USER": "bot@example.com", "JIRA_TOKEN": "test-token"}), \
             patch.object(sys, "argv", [script, command, *args]), \
             patch("urllib.request.urlopen", side_effect=error) as request:
            with pytest.raises(SystemExit) as failure:
                runpy.run_path(script, run_name="__main__")

        assert failure.value.code == 1
        output = capsys.readouterr().err
        assert "HTTP 401" in output
        assert "Stop this run and report the failure." in output
        assert "Check Jira access" in output
        assert "retry the same command with its checks enabled" in output
        assert "Do not continue with saved IDs or strategy artifacts." in output
        assert ("no IDs file published" in output) == (command == "fetch")
        assert "test-token" not in output
        assert "private-response" not in output
        assert not (tmp_path / "ids.txt").exists()
        assert not (tmp_path / "artifacts").exists()
        request.assert_called_once()

    def test_cli_identifies_failed_child_check_and_blocks_saved_inputs(
            self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "ids.txt").write_text("RHAISTRAT-9000\n")
        script = os.path.join(os.path.dirname(__file__), "..", "scripts", "fetch_strategy.py")
        with patch("jira_utils.require_env", return_value=("s", "u", "t")), \
             patch.object(sys, "argv", [script, "fetch", "project = RHAISTRAT",
                                        "--ids-file", "ids.txt", "--skip-if-has-epics"]), \
             patch("jira_utils.api_call_with_retry", side_effect=[
                 {"accountId": "test-account", "active": True},
                 {"issues": [self._issue()], "isLast": True},
                 {"issues": [], "isLast": True},
             ]):
            with pytest.raises(SystemExit) as failure:
                runpy.run_path(script, run_name="__main__")

        assert failure.value.code == 1
        output = capsys.readouterr().err
        assert "Existing-epic search for RHAISTRAT-9001 was empty or incomplete" in output
        assert "expected the known strategy alone in a complete result" in output
        assert "Fetch aborted; no IDs file published." in output
        assert "retry the same command with its checks enabled" in output
        assert "Do not continue with saved IDs or strategy artifacts." in output
        assert not (tmp_path / "ids.txt").exists()
        assert not (tmp_path / "artifacts").exists()

    def test_cli_reports_failed_publication_without_reusing_ids(
            self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        script = os.path.join(os.path.dirname(__file__), "..", "scripts", "fetch_strategy.py")
        with patch("jira_utils.require_env", return_value=("s", "u", "t")), \
             patch.object(sys, "argv", [script, "fetch", "project = RHAISTRAT",
                                        "--ids-file", "ids.txt"]), \
             patch("jira_utils.api_call_with_retry", side_effect=[
                 {"accountId": "test-account", "active": True},
                 {"issues": [], "isLast": True},
             ]), patch("os.replace", side_effect=PermissionError(
                 errno.EACCES, "private-write-detail test-token", str(tmp_path / "ids.txt"))):
            with pytest.raises(SystemExit) as failure:
                runpy.run_path(script, run_name="__main__")

        assert failure.value.code == 1
        output = capsys.readouterr().err
        assert "Permission denied (EACCES)" in output
        assert "private-write-detail" not in output
        assert "test-token" not in output
        assert "Fetch aborted; no IDs file published." in output
        assert "Stop this run and report the failure." in output
        assert not (tmp_path / "ids.txt").exists()
        assert not list(tmp_path.glob(".strategy-ids-*"))

    @pytest.mark.parametrize("server", [
        "http://bot:test-token@jira.example.com",
        "https://[malformed-test-token",
    ])
    def test_cli_explains_invalid_server_without_echoing_it(
            self, tmp_path, monkeypatch, capsys, server):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "ids.txt").write_text("RHAISTRAT-9000\n")
        script = os.path.join(os.path.dirname(__file__), "..", "scripts", "fetch_strategy.py")
        with patch.dict(os.environ, {"JIRA_SERVER": server,
                                    "JIRA_USER": "bot@example.com", "JIRA_TOKEN": "test-token"}), \
             patch.object(sys, "argv", [script, "fetch", "project = RHAISTRAT",
                                        "--ids-file", "ids.txt"]), \
             patch("urllib.request.urlopen") as request:
            with pytest.raises(SystemExit) as failure:
                runpy.run_path(script, run_name="__main__")

        assert failure.value.code == 1
        output = capsys.readouterr().err
        assert "JIRA_SERVER must be a valid HTTPS URL." in output
        assert "test-token" not in output
        assert server not in output
        assert "Fetch aborted; no IDs file published." in output
        assert "Stop this run and report the failure." in output
        assert not (tmp_path / "ids.txt").exists()
        request.assert_not_called()


class TestStrategySearchPagination:
    def test_reads_all_pages(self):
        first, second = {"key": "RHAISTRAT-9001"}, {"key": "RHAISTRAT-9002"}
        with patch("fetch_strategy.search_issues_page",
                   side_effect=[([first], "next-page"), ([second], None)]) as search:
            assert _search_issues("s", "u", "t", "some jql") == [first, second]
        assert search.call_args_list[1].kwargs["next_page_token"] == "next-page"

    @pytest.mark.parametrize("pages", [
        [([], "next-page")],
        [([{"key": "RHAISTRAT-9001"}], "same-page"),
         ([{"key": "RHAISTRAT-9002"}], "same-page")],
    ])
    def test_rejects_search_that_does_not_progress(self, pages):
        with patch("fetch_strategy.search_issues_page", side_effect=pages):
            with pytest.raises(JiraReadError, match="pagination progress"):
                _search_issues("s", "u", "t", "some jql")


class TestStrategyComponents:
    """Jira components are captured as optional resolution hints (ADR-0176)
    — only in repository mode, so flag-off files and Jira requests stay
    byte-identical to main's."""

    def _issue(self, components):
        fields = {"summary": "Test Strategy", "description": "Body",
                  "labels": [], "issuelinks": [], "status": {"name": "Refined"},
                  "priority": {"name": "Major"}, "attachment": []}
        if components is not None:
            fields["components"] = components
        return {"key": "RHAISTRAT-9001", "fields": fields}

    def _frontmatter(self, path):
        with open(path) as f:
            return yaml.safe_load(f.read().split("---\n")[1])

    def test_records_component_names(self, tmp_path, monkeypatch):
        monkeypatch.setenv("EPIC_CREATOR_REPOSITORY_MODE", "true")
        issue = self._issue([{"id": "1", "name": "AI Core Dashboard"},
                             {"id": "2", "name": "Model Serving"}])
        path = _write_strategy(issue, output_dir=str(tmp_path))
        assert self._frontmatter(path)["components"] == [
            "AI Core Dashboard", "Model Serving"]

    @pytest.mark.parametrize("components", [None, [], [{"id": "1"}]],
                             ids=["field-absent", "empty", "no-name"])
    def test_missing_components_record_empty_list(self, tmp_path, monkeypatch,
                                                  components):
        monkeypatch.setenv("EPIC_CREATOR_REPOSITORY_MODE", "true")
        path = _write_strategy(self._issue(components), output_dir=str(tmp_path))
        assert self._frontmatter(path)["components"] == []

    def test_flag_off_writes_no_components_key(self, tmp_path, monkeypatch):
        """With the flag off the strategy file matches main's exactly:
        no components key, even when Jira returned components."""
        monkeypatch.delenv("EPIC_CREATOR_REPOSITORY_MODE", raising=False)
        path = _write_strategy(
            self._issue([{"id": "1", "name": "AI Core Dashboard"}]),
            output_dir=str(tmp_path))
        assert "components" not in self._frontmatter(path)

    def test_search_requests_components_only_in_repository_mode(self,
                                                                monkeypatch):
        monkeypatch.setenv("EPIC_CREATOR_REPOSITORY_MODE", "true")
        with patch("fetch_strategy.search_issues_page",
                   return_value=([], None)) as search:
            _search_issues("s", "u", "t", "some jql")
        assert "components" in search.call_args.kwargs["fields"].split(",")
        monkeypatch.setenv("EPIC_CREATOR_REPOSITORY_MODE", "false")
        with patch("fetch_strategy.search_issues_page",
                   return_value=([], None)) as search:
            _search_issues("s", "u", "t", "some jql")
        assert "components" not in search.call_args.kwargs["fields"].split(",")

    def test_fetch_one_requests_components_only_in_repository_mode(self,
                                                                   monkeypatch):
        from fetch_strategy import _fetch_issue
        monkeypatch.setenv("EPIC_CREATOR_REPOSITORY_MODE", "true")
        with patch("fetch_strategy.get_issue", return_value=None) as get_issue:
            _fetch_issue("s", "u", "t", "RHAISTRAT-9001")
        assert "components" in get_issue.call_args.kwargs["fields"]
        monkeypatch.setenv("EPIC_CREATOR_REPOSITORY_MODE", "false")
        with patch("fetch_strategy.get_issue", return_value=None) as get_issue:
            _fetch_issue("s", "u", "t", "RHAISTRAT-9001")
        assert "components" not in get_issue.call_args.kwargs["fields"]

    def test_schema_accepts_components(self, tmp_path, monkeypatch):
        from artifact_utils import read_frontmatter_validated
        monkeypatch.setenv("EPIC_CREATOR_REPOSITORY_MODE", "true")
        issue = self._issue([{"id": "1", "name": "AI Core Dashboard"}])
        path = _write_strategy(issue, output_dir=str(tmp_path / "strat-tasks"))
        data, _ = read_frontmatter_validated(path, "strat-task")
        assert data["components"] == ["AI Core Dashboard"]


class TestWorkloadIntake:
    """ADR 0166 door checks and attachment rules for a bound workload."""

    READY_LABELS = ["strat-creator-human-sign-off", "strat-creator-rubric-pass"]

    @pytest.fixture
    def workload_run(self, tmp_path, monkeypatch):
        """Bind the rhai-initiative workload (attachment-only, fallback off)."""
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"), tmp_path / "workloads")
        (tmp_path / "tmp").mkdir(exist_ok=True)
        (tmp_path / "tmp/pipeline-state.yaml").write_text(
            yaml.safe_dump({"workload_id": "rhai-initiative"}))
        return tmp_path

    def _make_issue(self, key="RHAISTRAT-1234", description="Owner's desc",
                    attachments=None, labels=None, project="RHAISTRAT",
                    issuetype="Initiative"):
        return {
            "key": key,
            "fields": {
                "summary": "Test Strategy",
                "description": description,
                "labels": self.READY_LABELS if labels is None else labels,
                "issuelinks": [],
                "status": {"name": "Refined"},
                "priority": {"name": "Major"},
                "attachment": attachments or [],
                "project": {"key": project},
                "issuetype": {"name": issuetype},
            },
        }

    def _attach(self, key="RHAISTRAT-1234"):
        return {"filename": f"{key}-strategy.md",
                "content": "https://jira.example.com/att/1", "size": 100,
                "created": "2026-01-01T00:00:00Z"}

    def test_passing_intake_uses_attachment(self, workload_run):
        issue = self._make_issue(attachments=[self._attach()])
        with patch("fetch_strategy.download_attachment",
                   return_value=b"# Strategy\n\nattachment body"):
            path = _write_strategy(issue, server="https://jira.example.com",
                                   user="u", token="t")
        assert "attachment body" in open(path).read()
        assert "Owner's desc" not in open(path).read()

    def test_missing_attachment_rejects_without_description_leak(
            self, workload_run):
        from fetch_strategy import SourceContentError
        issue = self._make_issue(attachments=[])
        with pytest.raises(SourceContentError, match="attachment missing"):
            _write_strategy(issue, server="https://jira.example.com",
                            user="u", token="t")

    def test_failed_download_rejects_without_description_leak(
            self, workload_run):
        issue = self._make_issue(attachments=[self._attach()])
        from fetch_strategy import SourceContentError
        with patch("fetch_strategy.download_attachment",
                   side_effect=urllib.error.URLError("boom")):
            with pytest.raises(SourceContentError, match="failed to download"):
                _write_strategy(issue, server="https://jira.example.com",
                                user="u", token="t")

    def test_wrong_project_rejects(self, workload_run):
        issue = self._make_issue(project="RHAI")
        with pytest.raises(SystemExit, match="does not match workload"):
            _write_strategy(issue)

    def test_wrong_issue_type_rejects(self, workload_run):
        issue = self._make_issue(issuetype="Feature")
        with pytest.raises(SystemExit, match="does not match workload"):
            _write_strategy(issue)

    def test_key_outside_pattern_rejects(self, workload_run):
        issue = self._make_issue(key="AISDLC-1")
        with pytest.raises(SystemExit, match="id_pattern"):
            _write_strategy(issue)

    def test_missing_approval_labels_reject(self, workload_run):
        issue = self._make_issue(labels=["some-other-label"])
        with pytest.raises(SystemExit, match="approval labels"):
            _write_strategy(issue)

    def test_legacy_run_keeps_description_fallback(self, tmp_path,
                                                   monkeypatch):
        """No bound workload: missing attachment still uses the description."""
        monkeypatch.chdir(tmp_path)
        issue = self._make_issue(attachments=[])
        path = _write_strategy(issue)
        assert "Owner's desc" in open(path).read()

    def test_attachment_template_decides_match(self):
        import re
        from fetch_strategy import _attachment_name_pattern
        wl = {"source": {"attachment_template": "{key}-initiative-strategy.md"}}
        pattern = _attachment_name_pattern("RHAISTRAT-77", wl)
        assert pattern != _attachment_name_pattern("RHAISTRAT-77", None)
        assert re.match(pattern, "RHAISTRAT-77-initiative-strategy.md")
        assert not re.match(pattern, "RHAISTRAT-77-strategy.md")

    def test_default_template_matches_legacy_convention(self):
        import re
        from fetch_strategy import _attachment_name_pattern
        pattern = _attachment_name_pattern("RHAISTRAT-1234", None)
        assert re.match(pattern, "RHAISTRAT-1234-strategy.md")
        assert not re.match(pattern, "RHAISTRAT-1234.md")

    def test_bound_workload_requests_project_and_issuetype(
            self, workload_run):
        with patch("fetch_strategy.get_issue", return_value=None) as gi:
            from fetch_strategy import _fetch_issue
            _fetch_issue("s", "u", "t", "RHAISTRAT-9001")
        fields = gi.call_args.kwargs["fields"]
        assert "project" in fields and "issuetype" in fields

    def test_unresolvable_workload_fails_closed(self, workload_run,
                                                monkeypatch):
        """A requested-but-unknown workload stops the fetch — it must
        not silently run the unchecked legacy flow."""
        _bind_workload(workload_run, "no-such-workload")
        issue = self._make_issue(attachments=[])
        with pytest.raises(SystemExit, match="not in the registry"):
            _write_strategy(issue)


class TestSkipPolicy:
    """ADR 0166 skip_policy: processed-label skips already-done issues."""

    @pytest.fixture
    def workload_run(self, tmp_path, monkeypatch):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"), tmp_path / "workloads")
        (tmp_path / "tmp").mkdir(exist_ok=True)
        (tmp_path / "tmp/pipeline-state.yaml").write_text(
            yaml.safe_dump({"workload_id": "rhai-initiative"}))
        return tmp_path

    def _issue(self, key, labels):
        return {"key": key,
                "fields": {"summary": key, "description": "d",
                           "labels": labels, "issuelinks": [],
                           "status": {"name": "Refined"},
                           "priority": {"name": "Major"},
                           "attachment": [],
                           "project": {"key": "RHAISTRAT"},
                           "issuetype": {"name": "Initiative"}}}

    READY = ["strat-creator-human-sign-off", "strat-creator-rubric-pass"]

    def test_processed_label_skips_issue(self, workload_run, tmp_path):
        issues = [self._issue("RHAISTRAT-1", self.READY),
                  self._issue("RHAISTRAT-2", ["epic-creator-auto-decomposed"])]
        issues[0]["fields"]["attachment"] = [{
            "filename": "RHAISTRAT-1-strategy.md",
            "content": "https://jira.example.com/att/1", "size": 10,
            "created": "2026-01-01T00:00:00Z"}]
        ids_file = str(tmp_path / "ids.txt")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues", return_value=issues), \
             patch("fetch_strategy.download_attachment", return_value=b"body"):
            from fetch_strategy import cmd_fetch
            cmd_fetch(["jql", "--ids-file", ids_file])
        with open(ids_file) as f:
            assert f.read().split() == ["RHAISTRAT-1"]

    def test_legacy_run_never_skips_on_label(self, tmp_path, monkeypatch):
        """Without a bound workload the label means nothing (flow guarantee)."""
        monkeypatch.chdir(tmp_path)
        issues = [self._issue("RHAISTRAT-1", ["epic-creator-auto-decomposed"])]
        ids_file = str(tmp_path / "ids.txt")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues", return_value=issues):
            from fetch_strategy import cmd_fetch
            cmd_fetch(["jql", "--ids-file", ids_file])
        with open(ids_file) as f:
            assert f.read().split() == ["RHAISTRAT-1"]


class TestRepositoryModeFlag:
    def test_malformed_flag_is_hard_error(self, monkeypatch):
        """CLAUDE.md contract: anything but unset/empty/true/false is a
        hard error — never a silent legacy fallback."""
        from repository_resolution import FlagError
        from fetch_strategy import _repository_mode
        monkeypatch.setenv("EPIC_CREATOR_REPOSITORY_MODE", "banana")
        with pytest.raises(FlagError):
            _repository_mode()


class TestIntakeStrictness:
    def test_missing_project_rejects_when_bound(self, tmp_path, monkeypatch):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"), tmp_path / "workloads")
        _bind_workload(tmp_path, "rhai-initiative")
        issue = {"key": "RHAISTRAT-1",
                 "fields": {"summary": "s", "description": "d", "labels": [],
                            "issuelinks": [], "status": {}, "priority": {},
                            "attachment": [],
                            "issuetype": {"name": "Initiative"}}}
        with pytest.raises(SystemExit, match="does not match workload"):
            _write_strategy(issue)


class TestFetchFailClosedEdges:
    """Round-2 fullsend review: stale artifacts and bypass paths."""

    def _attach(self, key):
        return {"filename": f"{key}-strategy.md",
                "content": "https://jira.example.com/att/1", "size": 10,
                "created": "2026-01-01T00:00:00Z"}

    @pytest.fixture
    def workload_run(self, tmp_path, monkeypatch):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"), tmp_path / "workloads")
        (tmp_path / "tmp").mkdir(exist_ok=True)
        (tmp_path / "tmp/pipeline-state.yaml").write_text(
            yaml.safe_dump({"workload_id": "rhai-initiative"}))
        return tmp_path

    def _issue(self, key, labels=None, attachments=None):
        return {"key": key,
                "fields": {"summary": key, "description": "owner's desc",
                           "labels": labels or ["strat-creator-human-sign-off",
                                                "strat-creator-rubric-pass"],
                           "issuelinks": [], "status": {}, "priority": {},
                           "attachment": attachments or [],
                           "project": {"key": "RHAISTRAT"},
                           "issuetype": {"name": "Initiative"}}}

    def test_failed_check_removes_stale_artifact(self, workload_run):
        """A leftover file must not survive a failed fetch — FETCH
        completion is file existence."""
        stale = workload_run / "artifacts/strat-tasks/RHAISTRAT-1.md"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text("old run\n")
        issue = self._issue("RHAISTRAT-1", labels=["wrong-label"])
        with pytest.raises(SystemExit, match="approval labels"):
            _write_strategy(issue)
        assert not stale.exists()

    def test_refetch_purges_stale_downstream(self, workload_run, capsys):
        """AISDLC-991 WI-04 (tracked follow-up #1): a re-fetch under the
        bound workload invalidates the plan built from the previous
        fetch — the stale decomposition/review must never be published
        against a re-fetched source. The submission journal survives."""
        prev = workload_run / "artifacts/strat-tasks/RHAISTRAT-1.md"
        prev.parent.mkdir(parents=True, exist_ok=True)
        prev.write_text("---\nworkload_id: rhai-initiative\n---\nold\n")
        for rel in ("artifacts/epic-tasks/RHAISTRAT-1-E001.md",
                    "artifacts/epic-tasks/RHAISTRAT-1-decomposition.md",
                    "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md",
                    "artifacts/repo-resolution/RHAISTRAT-1-result.json"):
            p = workload_run / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("stale plan\n")
        journal = workload_run / "artifacts/submission-journal/RHAISTRAT-1.jsonl"
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text('{"stage": "receipt"}\n')
        issue = self._issue("RHAISTRAT-1",
                            attachments=[self._attach("RHAISTRAT-1")])
        with patch("fetch_strategy.download_attachment", return_value=b"x"):
            path = _write_strategy(issue, server="s", user="u", token="t")
        assert path.endswith("RHAISTRAT-1.md")
        assert (workload_run / "artifacts/strat-tasks/RHAISTRAT-1.md").exists()
        assert not (workload_run /
                    "artifacts/epic-tasks/RHAISTRAT-1-E001.md").exists()
        assert not (workload_run /
                    "artifacts/epic-tasks/RHAISTRAT-1-decomposition.md").exists()
        assert not (workload_run /
                    "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md").exists()
        assert not (workload_run /
                    "artifacts/repo-resolution/RHAISTRAT-1-result.json").exists()
        assert journal.exists()   # recovery records survive a re-fetch
        assert "re-fetched RHAISTRAT-1" in capsys.readouterr().err

    def test_failed_refetch_keeps_existing_plan(self, workload_run):
        """Combined-pass fix (qodo): a rejected re-fetch — intake
        failure here — must not erase the previous fetch's completed
        plan; only a successful replacement invalidates it."""
        prev = workload_run / "artifacts/strat-tasks/RHAISTRAT-1.md"
        prev.parent.mkdir(parents=True, exist_ok=True)
        prev.write_text("---\nworkload_id: rhai-initiative\n---\nold\n")
        epic = workload_run / "artifacts/epic-tasks/RHAISTRAT-1-E001.md"
        epic.parent.mkdir(parents=True, exist_ok=True)
        epic.write_text("completed plan\n")
        issue = self._issue("RHAISTRAT-1", labels=["wrong-label"])
        with pytest.raises(SystemExit, match="approval labels"):
            _write_strategy(issue, server="s", user="u", token="t")
        assert not prev.exists()    # stale source never survives a failed fetch
        assert epic.exists()        # ...but the plan does, until replaced

    def test_fetch_purges_only_same_key_downstream(self, workload_run):
        """No previous source file: same-key downstream (an interrupted
        purge left it) is still purged (qodo review, WI-04), while other
        strategies' artifacts are untouched."""
        for rel in ("artifacts/epic-tasks/OTHER-9-E001.md",
                    "artifacts/epic-tasks/RHAISTRAT-1-E001.md"):
            p = workload_run / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("plan\n")
        issue = self._issue("RHAISTRAT-1",
                            attachments=[self._attach("RHAISTRAT-1")])
        with patch("fetch_strategy.download_attachment", return_value=b"x"):
            _write_strategy(issue, server="s", user="u", token="t")
        assert (workload_run /
                "artifacts/epic-tasks/OTHER-9-E001.md").exists()
        assert not (workload_run /
                    "artifacts/epic-tasks/RHAISTRAT-1-E001.md").exists()

    def test_attachment_missing_skips_ticket_not_batch(self, workload_run,
                                                       capsys):
        """ADR-conformance audit C4: a missing attachment under content
        mode attachment means SKIP — one unhealthy ticket must not
        abort a batch of healthy ones."""
        issues = [self._issue("RHAISTRAT-1",
                              attachments=[self._attach("RHAISTRAT-1")]),
                  self._issue("RHAISTRAT-2")]  # no attachment: skipped
        ids_file = str(workload_run / "ids.txt")
        from fetch_strategy import cmd_fetch
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues", return_value=issues), \
             patch("fetch_strategy.download_attachment", return_value=b"x"):
            cmd_fetch(["jql", "--ids-file", ids_file])
        healthy = workload_run / "artifacts/strat-tasks/RHAISTRAT-1.md"
        assert healthy.exists()          # healthy ticket fetched
        assert not (workload_run / "artifacts/strat-tasks/RHAISTRAT-2.md"
                    ).exists()  # skipped, not written
        assert "Skipped RHAISTRAT-2: strategy attachment missing" in \
            capsys.readouterr().err
        with open(ids_file) as f:
            assert f.read().split() == ["RHAISTRAT-1"]  # only healthy ID published

    def test_attachment_missing_fetch_one_refuses_terminal(self,
                                                           workload_run):
        """Explicit ID with no attachment: terminal refusal marker, not
        a wave-stalling silence (qodo #3 semantics)."""
        issue = self._issue("RHAISTRAT-9")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue):
            from fetch_strategy import cmd_fetch_one
            with pytest.raises(SystemExit, match="attachment missing"):
                cmd_fetch_one(["RHAISTRAT-9"])
        marker = (workload_run / "artifacts/strat-tasks/RHAISTRAT-9.fetch-refused")
        assert marker.exists()

    def test_attachment_without_credentials_rejects(self, workload_run):
        from fetch_strategy import SourceContentError
        issue = self._issue("RHAISTRAT-1",
                            attachments=[self._attach("RHAISTRAT-1")])
        with pytest.raises(SourceContentError, match="requires Jira credentials"):
            _write_strategy(issue)  # no server/user/token

    def test_fetch_one_rejects_processed_issue(self, workload_run):
        issue = self._issue("RHAISTRAT-1",
                            labels=["epic-creator-auto-decomposed"],
                            attachments=[self._attach("RHAISTRAT-1")])
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue):
            from fetch_strategy import cmd_fetch_one
            with pytest.raises(SystemExit, match="--reprocess"):
                cmd_fetch_one(["RHAISTRAT-1"])

    def test_fetch_one_reprocess_at_stateless_cli(self, workload_run):
        """No run in progress — a human at the CLI --reprocess is the
        operator's own act and stands (the in-run marker requirement is
        the sibling test)."""
        os.remove(workload_run / "tmp/pipeline-state.yaml")
        issue = self._issue(
            "RHAISTRAT-1",
            labels=["strat-creator-human-sign-off",
                    "strat-creator-rubric-pass",
                    "epic-creator-auto-decomposed"],
            attachments=[self._attach("RHAISTRAT-1")])
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue), \
             patch("fetch_strategy.download_attachment", return_value=b"body"):
            from fetch_strategy import cmd_fetch_one
            cmd_fetch_one(["RHAISTRAT-1", "--reprocess"])
        assert (workload_run / "artifacts/strat-tasks/RHAISTRAT-1.md").exists()

    def test_reprocess_refused_inside_bound_run_without_marker(
            self, workload_run):
        """Round-9 guard: a fetch agent inside a bound run may only pass
        --reprocess when the operator opted in at init (the marker); the
        prompt rule is enforced in code, not prose."""
        import yaml
        (workload_run / "tmp").mkdir(exist_ok=True)
        (workload_run / "tmp/pipeline-state.yaml").write_text(
            yaml.dump({"phase": "FETCH",
                       "workload_id": "rhai-initiative"}))
        issue = self._issue(
            "RHAISTRAT-1",
            labels=["strat-creator-human-sign-off",
                    "strat-creator-rubric-pass",
                    "epic-creator-auto-decomposed"],
            attachments=[self._attach("RHAISTRAT-1")])
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue):
            from fetch_strategy import cmd_fetch_one
            with pytest.raises(SystemExit, match="did not opt in"):
                cmd_fetch_one(["RHAISTRAT-1", "--reprocess"])
        # operator opted in at init: the same override goes through
        (workload_run / "tmp/fetch-reprocess").write_text("ok\n")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue), \
             patch("fetch_strategy.download_attachment", return_value=b"body"):
            cmd_fetch_one(["RHAISTRAT-1", "--reprocess"])
        assert (workload_run / "artifacts/strat-tasks/RHAISTRAT-1.md").exists()

    def test_legacy_fetch_one_ignores_processed_label(self, tmp_path,
                                                      monkeypatch):
        monkeypatch.chdir(tmp_path)
        issue = self._issue("RHAISTRAT-1",
                            labels=["epic-creator-auto-decomposed"])
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue):
            from fetch_strategy import cmd_fetch_one
            cmd_fetch_one(["RHAISTRAT-1"])
        assert (tmp_path / "artifacts/strat-tasks/RHAISTRAT-1.md").exists()


class TestChildEpicsPolicy:
    @pytest.fixture
    def workload_run(self, tmp_path, monkeypatch):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"), tmp_path / "workloads")
        (tmp_path / "tmp").mkdir(exist_ok=True)
        (tmp_path / "tmp/pipeline-state.yaml").write_text(
            yaml.safe_dump({"workload_id": "rhai-initiative"}))
        return tmp_path

    def test_bound_workload_enforces_child_epics(self, tmp_path, monkeypatch):
        """skip_policy: child-epics is enforced for bound runs, not just
        the caller's opt-in flag."""
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"), tmp_path / "workloads")
        _bind_workload(tmp_path, "rhaistrat-strategy")
        issue = {"key": "RHAISTRAT-1",
                 "fields": {"summary": "s", "description": "d",
                            "labels": ["strat-creator-human-sign-off",
                                       "strat-creator-rubric-pass"],
                            "issuelinks": [], "status": {}, "priority": {},
                            "attachment": [],
                            "project": {"key": "RHAISTRAT"},
                            "issuetype": {"name": "Feature"}}}
        ids_file = str(tmp_path / "ids.txt")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues", return_value=[issue]), \
             patch("fetch_strategy._has_existing_epics", return_value=True):
            from fetch_strategy import cmd_fetch
            cmd_fetch(["jql", "--ids-file", ids_file])  # no --skip-if-has-epics
        assert open(ids_file).read().split() == []

    def test_strategy_file_records_workload_id(self, workload_run):
        issue = {"key": "RHAISTRAT-1",
                 "fields": {"summary": "s", "description": "d",
                            "labels": ["strat-creator-human-sign-off",
                                       "strat-creator-rubric-pass"],
                            "issuelinks": [], "status": {}, "priority": {},
                            "attachment": [{
                                "filename": "RHAISTRAT-1-strategy.md",
                                "content": "https://j.example/1", "size": 1,
                                "created": "2026-01-01"}],
                            "project": {"key": "RHAISTRAT"},
                            "issuetype": {"name": "Initiative"}}}
        with patch("fetch_strategy.download_attachment", return_value=b"b"):
            path = _write_strategy(issue, server="s", user="u", token="t")
        raw = open(path).read()
        fm = yaml.safe_load(raw.split("---", 2)[1])
        assert fm["workload_id"] == "rhai-initiative"


class TestWorkloadFetchEdges:
    def test_workload_strategy_validates_through_schema(self, tmp_path,
                                                        monkeypatch):
        """workload_id in the frontmatter must survive the strat-task
        schema — the pipeline reads strategies back through it."""
        import shutil
        from artifact_utils import read_frontmatter_validated
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"), tmp_path / "workloads")
        _bind_workload(tmp_path, "rhai-initiative")
        issue = {"key": "RHAISTRAT-1",
                 "fields": {"summary": "s", "description": "d",
                            "labels": ["strat-creator-human-sign-off",
                                       "strat-creator-rubric-pass"],
                            "issuelinks": [], "status": {}, "priority": {},
                            "attachment": [{
                                "filename": "RHAISTRAT-1-strategy.md",
                                "content": "https://j.example/1", "size": 1,
                                "created": "2026-01-01"}],
                            "project": {"key": "RHAISTRAT"},
                            "issuetype": {"name": "Initiative"}}}
        with patch("fetch_strategy.download_attachment", return_value=b"b"):
            path = _write_strategy(issue, server="s", user="u", token="t")
        data, _ = read_frontmatter_validated(path, "strat-task")
        assert data["workload_id"] == "rhai-initiative"

    def test_fetch_one_child_epics_rejects(self, tmp_path, monkeypatch):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"), tmp_path / "workloads")
        _bind_workload(tmp_path, "rhaistrat-strategy")
        issue = {"key": "RHAISTRAT-1",
                 "fields": {"summary": "s", "description": "d",
                            "labels": ["strat-creator-human-sign-off",
                                       "strat-creator-rubric-pass"],
                            "issuelinks": [], "status": {}, "priority": {},
                            "attachment": [],
                            "project": {"key": "RHAISTRAT"},
                            "issuetype": {"name": "Feature"}}}
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue), \
             patch("fetch_strategy._has_existing_epics", return_value=True):
            from fetch_strategy import cmd_fetch_one
            with pytest.raises(SystemExit, match="child-epics"):
                cmd_fetch_one(["RHAISTRAT-1"])


class TestContentModes:
    """ADR 0166 content modes: combined / description / attachment /
    attachment-else-description."""

    def _issue(self, key="RHAISTRAT-1", desc="The description text",
               attachments=None):
        return {"key": key,
                "fields": {"summary": "s", "description": desc,
                           "labels": ["strat-creator-human-sign-off",
                                      "strat-creator-rubric-pass"],
                           "issuelinks": [], "status": {}, "priority": {},
                           "attachment": attachments or [],
                           "project": {"key": "RHAISTRAT"},
                           "issuetype": {"name": "Feature"}}}

    def _attach(self, fn, body=b"attachment body"):
        return {"filename": fn, "content": "https://j.example/1",
                "size": len(body), "created": "2026-01-01T00:00:00Z"}

    def _run(self, tmp_path, monkeypatch, mode, issue, body=b"attach body"):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"), tmp_path / "workloads")
        # patch the descriptor's content mode
        d = tmp_path / "workloads/rhaistrat-strategy.yaml"
        d.write_text(d.read_text().replace(
            "content: attachment-else-description", f"content: {mode}"))
        _bind_workload(tmp_path, "rhaistrat-strategy")
        with patch("fetch_strategy.download_attachment", return_value=body):
            return _write_strategy(issue, server="s", user="u", token="t")

    def test_combined_includes_description_and_attachments(self, tmp_path,
                                                          monkeypatch):
        issue = self._issue(attachments=[
            self._attach("RHAISTRAT-1-strategy.md"),
            self._attach("notes.md"),
            self._attach("screenshot.png"),  # binary: skipped
        ])
        path = self._run(tmp_path, monkeypatch, "combined", issue)
        body = open(path).read()
        assert "The description text" in body
        assert "attach body" in body
        assert "notes.md" in body          # text attachment included
        assert "screenshot.png" not in body  # binary skipped

    def test_description_mode_ignores_attachments(self, tmp_path, monkeypatch):
        issue = self._issue(attachments=[self._attach("notes.md")])
        path = self._run(tmp_path, monkeypatch, "description", issue)
        body = open(path).read()
        assert "The description text" in body
        assert "attachment body" not in body

    def test_attachment_mode_uses_named_file_only(self, tmp_path, monkeypatch):
        issue = self._issue(attachments=[
            self._attach("RHAISTRAT-1-strategy.md", b"the strategy"),
            self._attach("notes.md", b"other notes"),
        ])
        path = self._run(tmp_path, monkeypatch, "attachment", issue,
                         b"the strategy")
        body = open(path).read()
        assert "the strategy" in body
        assert "The description text" not in body

    def test_attachment_mode_missing_refuses(self, tmp_path, monkeypatch):
        from fetch_strategy import SourceContentError
        issue = self._issue(attachments=[])
        with pytest.raises(SourceContentError, match="attachment missing"):
            self._run(tmp_path, monkeypatch, "attachment", issue)

    def test_attachment_mode_no_creds_refuses(self, tmp_path, monkeypatch):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"), tmp_path / "workloads")
        d = tmp_path / "workloads/rhaistrat-strategy.yaml"
        d.write_text(d.read_text().replace(
            "content: attachment-else-description", "content: attachment"))
        _bind_workload(tmp_path, "rhaistrat-strategy")
        from fetch_strategy import SourceContentError
        issue = self._issue(attachments=[self._attach("RHAISTRAT-1-strategy.md")])
        with pytest.raises(SourceContentError, match="requires Jira"):
            _write_strategy(issue)  # no creds

    def _combined_run_setup(self, tmp_path, monkeypatch):
        """Bind a workload whose content mode is combined (none of the
        shipped descriptors uses it — WI-01's path is the default mode)."""
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"), tmp_path / "workloads")
        d = tmp_path / "workloads/rhai-initiative.yaml"
        d.write_text(d.read_text().replace(
            "content: attachment", "content: combined"))
        _bind_workload(tmp_path, "rhai-initiative")
        return tmp_path

    def _issue_initiative(self, key, attachments=None):
        return {"key": key,
                "fields": {"summary": key, "description": "owner's desc",
                           "labels": ["strat-creator-human-sign-off",
                                      "strat-creator-rubric-pass"],
                           "issuelinks": [], "status": {}, "priority": {},
                           "attachment": attachments or [],
                           "project": {"key": "RHAISTRAT"},
                           "issuetype": {"name": "Initiative"}}}

    def test_combined_download_failure_skips_ticket_not_batch(self, tmp_path,
                                                              monkeypatch,
                                                              capsys):
        """AISDLC-991 WI-01: a failed attachment download in combined mode
        skips ONE ticket (SourceContentError), never aborts the batch —
        same shape as the F2 attachment-mode batch-skip tests."""
        self._combined_run_setup(tmp_path, monkeypatch)
        issues = [self._issue_initiative("RHAISTRAT-1", [
                      self._attach("RHAISTRAT-1-strategy.md", b"healthy body")]),
                  self._issue_initiative("RHAISTRAT-2", [
                      self._attach("RHAISTRAT-2-strategy.md", b"unreachable")])]
        ids_file = str(tmp_path / "ids.txt")
        boom = urllib.error.HTTPError(None, 500, "boom", None, None)
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues", return_value=issues), \
             patch("fetch_strategy.download_attachment",
                   side_effect=[b"healthy body", boom]):
            cmd_fetch(["jql", "--ids-file", ids_file])
        healthy = tmp_path / "artifacts/strat-tasks/RHAISTRAT-1.md"
        assert healthy.exists()          # healthy ticket fetched
        assert not (tmp_path / "artifacts/strat-tasks/RHAISTRAT-2.md"
                    ).exists()  # skipped, not written
        err = capsys.readouterr().err
        # The skip line prefixes "Skipped {key}:" onto the error message,
        # which itself starts with the key (SourceContentError convention).
        assert "Skipped RHAISTRAT-2" in err
        assert "failed to download attachment RHAISTRAT-2-strategy.md" in err
        assert "download failures" in err
        # A download failure is its own skip category (qodo review): a
        # transport failure is not a missing attachment.
        import yaml as _yaml
        skips = _yaml.safe_load(
            (tmp_path / "tmp/fetch-skips.yaml").read_text())
        assert skips["download_failed"] == 1
        assert skips["missing_attachment"] == 0
        with open(ids_file) as f:
            assert f.read().split() == ["RHAISTRAT-1"]  # only healthy ID published

    def test_combined_download_failure_fetch_one_refuses_terminal(self, tmp_path,
                                                                  monkeypatch):
        """AISDLC-991 WI-01: fetch-one under combined mode converts the
        per-ticket SourceContentError to a refusal marker + exit — the
        batch-skip path's sibling (F2 semantics)."""
        self._combined_run_setup(tmp_path, monkeypatch)
        issue = self._issue_initiative("RHAISTRAT-9", [
            self._attach("RHAISTRAT-9-strategy.md", b"unreachable")])
        boom = urllib.error.HTTPError(None, 500, "boom", None, None)
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue), \
             patch("fetch_strategy.download_attachment", side_effect=boom):
            with pytest.raises(SystemExit,
                               match="failed to download attachment"):
                cmd_fetch_one(["RHAISTRAT-9"])
        marker = (tmp_path / "artifacts/strat-tasks/RHAISTRAT-9.fetch-refused")
        assert marker.exists()

    def test_legacy_flow_keeps_attachment_else_description(self, tmp_path,
                                                           monkeypatch):
        """No bound workload: today's behavior, unchanged."""
        monkeypatch.chdir(tmp_path)
        issue = self._issue(attachments=[
            self._attach("RHAISTRAT-1-strategy.md", b"the strategy")])
        with patch("fetch_strategy.download_attachment",
                   return_value=b"the strategy"):
            path = _write_strategy(issue, server="s", user="u", token="t")
        body = open(path).read()
        assert "the strategy" in body
        assert "The description text" not in body


class TestAutoSelection:
    """ADR 0166 selection path 3: without --workload, the ticket's
    (project, issue_type) names the workload (Antonin's review: the
    dormant select_workload branch must run)."""

    @pytest.fixture
    def registry_run(self, tmp_path, monkeypatch):
        """A real checkout layout: workloads/ present, nothing selected."""
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"), tmp_path / "workloads")
        return tmp_path

    def _issue(self, key, labels, itype="Initiative"):
        return {"key": key,
                "fields": {"summary": key, "description": "d",
                           "labels": labels, "issuelinks": [],
                           "status": {"name": "Refined"},
                           "priority": {"name": "Major"},
                           "attachment": [],
                           "project": {"key": "RHAISTRAT"},
                           "issuetype": {"name": itype}}}

    def _attach(self, key):
        return {"filename": f"{key}-strategy.md",
                "content": "https://jira.example.com/att/1", "size": 100,
                "created": "2026-01-01T00:00:00Z"}

    READY = ["strat-creator-human-sign-off", "strat-creator-rubric-pass"]

    def _write_state(self, root):
        (root / "tmp").mkdir(exist_ok=True)
        (root / "tmp/pipeline-state.yaml").write_text(
            "phase: FETCH\nbatch: 1\n")

    def test_initiative_ticket_selects_initiative_workload(self,
                                                           registry_run):
        issue = self._issue("RHAISTRAT-1", self.READY)
        issue["fields"]["attachment"] = [self._attach("RHAISTRAT-1")]
        self._write_state(registry_run)
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue), \
             patch("fetch_strategy.download_attachment", return_value=b"body"):
            from fetch_strategy import cmd_fetch_one
            cmd_fetch_one(["RHAISTRAT-1"])
        import yaml as _yaml
        state = _yaml.safe_load(
            (registry_run / "tmp/pipeline-state.yaml").read_text())
        assert state["workload_id"] == "rhai-initiative"
        assert state["workload_digest"]
        fm_path = registry_run / "artifacts/strat-tasks/RHAISTRAT-1.md"
        assert "workload_id: rhai-initiative" in fm_path.read_text()

    def test_feature_ticket_selects_feature_workload(self, registry_run):
        """ADR path 2: omission binds the Feature workload — today's
        invocation, now through its descriptor."""
        issue = {
            "key": "RHAISTRAT-2",
            "fields": {"summary": "s", "description": "d",
                       "labels": ["strat-creator-human-sign-off",
                                  "strat-creator-rubric-pass"],
                       "issuelinks": [], "attachment": [],
                       "status": {"name": "Open"},
                       "priority": {"name": "Major"},
                       "project": {"key": "RHAISTRAT"},
                       "issuetype": {"name": "Feature"}},
        }
        self._write_state(registry_run)
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue), \
             patch("fetch_strategy._has_existing_epics",
                   return_value=False):
            from fetch_strategy import cmd_fetch_one
            cmd_fetch_one(["RHAISTRAT-2"])
        body = (registry_run / "artifacts/strat-tasks/RHAISTRAT-2.md"
                ).read_text()
        assert "rhaistrat-strategy" in body
        import yaml as _yaml
        state = _yaml.safe_load(
            (registry_run / "tmp/pipeline-state.yaml").read_text())
        assert state["workload_id"] == "rhaistrat-strategy"

    def test_unclaimed_pair_refuses_loudly(self, registry_run):
        self._write_state(registry_run)
        issue = {
            "key": "RHAISTRAT-3",
            "fields": {"summary": "s", "description": "d", "labels": [],
                       "issuelinks": [], "attachment": [],
                       "status": {"name": "Open"},
                       "priority": {"name": "Major"},
                       "project": {"key": "RHAISTRAT"},
                       "issuetype": {"name": "Bug"}},
        }
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue):
            from fetch_strategy import cmd_fetch_one
            with pytest.raises(ValueError, match="no workload claims"):
                cmd_fetch_one(["RHAISTRAT-3"])

    def test_broken_registry_stops_the_run(self, registry_run):
        (registry_run / "workloads/rhai-initiative.yaml").write_text(
            "schema_version: 1\nid: rhai-initiative\nsource: not-a-map\n")
        self._write_state(registry_run)
        issue = self._issue("RHAISTRAT-1",
                            ["strat-creator-human-sign-off"])
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue):
            from fetch_strategy import cmd_fetch_one
            with pytest.raises(Exception):
                cmd_fetch_one(["RHAISTRAT-1"])

    def test_no_registry_dir_keeps_legacy_flow(self, tmp_path, monkeypatch):
        """Stateless/eval environments without a registry: the unbound
        legacy flow is unchanged."""
        monkeypatch.chdir(tmp_path)
        issue = {
            "key": "RHAISTRAT-4",
            "fields": {"summary": "s",
                       "description": "desc",
                       "labels": ["epic-creator-auto-decomposed"],
                       "issuelinks": [], "attachment": [],
                       "status": {"name": "Open"},
                       "priority": {"name": "Major"}},
        }
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue", return_value=issue):
            from fetch_strategy import cmd_fetch_one
            cmd_fetch_one(["RHAISTRAT-4"])
        body = (tmp_path / "artifacts/strat-tasks/RHAISTRAT-4.md"
                ).read_text()
        assert "workload_id" not in body


class TestEmptyAttachmentIsMissing:
    """E8 (jctanner): an empty or whitespace-only attachment is missing
    content — skip the ticket, never plan on an empty document."""

    def _issue(self, key="RHAISTRAT-1", body=b"attachment body"):
        return {"key": key,
                "fields": {"summary": "s", "description": "The description text",
                           "labels": ["strat-creator-human-sign-off",
                                      "strat-creator-rubric-pass"],
                           "issuelinks": [], "status": {}, "priority": {},
                           "attachment": [{
                               "filename": f"{key}-strategy.md",
                               "content": "https://j.example/1",
                               "size": len(body),
                               "created": "2026-01-01T00:00:00Z"}],
                           "project": {"key": "RHAISTRAT"},
                           "issuetype": {"name": "Initiative"}}}

    def _bind_mode(self, tmp_path, monkeypatch, mode):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"),
                        tmp_path / "workloads")
        d = tmp_path / "workloads/rhaistrat-strategy.yaml"
        d.write_text(d.read_text().replace(
            "content: attachment-else-description", f"content: {mode}"))
        _bind_workload(tmp_path, "rhaistrat-strategy")

    def test_size_zero_attachment_is_not_a_candidate(self):
        from fetch_strategy import _find_strategy_attachment
        assert _find_strategy_attachment(
            [self._issue()["fields"]["attachment"][0]], "RHAISTRAT-1") \
            is not None
        empty = self._issue(body=b"")["fields"]["attachment"][0]
        assert _find_strategy_attachment([empty], "RHAISTRAT-1") is None

    def test_attachment_mode_empty_body_refuses(self, tmp_path, monkeypatch):
        """Whitespace-only bytes behind a non-zero size: the download
        reveals the emptiness — treat as missing, refuse."""
        self._bind_mode(tmp_path, monkeypatch, "attachment")
        issue = self._issue(body=b"   \n")
        issue["fields"]["issuetype"]["name"] = "Feature"
        from fetch_strategy import SourceContentError
        with patch("fetch_strategy.download_attachment",
                   return_value=b"   \n"):
            with pytest.raises(SourceContentError, match="is empty"):
                _write_strategy(issue, server="s", user="u", token="t")

    def test_attachment_else_description_empty_falls_back(self, tmp_path,
                                                          monkeypatch):
        """The fallback mode keeps its contract: an empty attachment
        means the description is the body."""
        self._bind_mode(tmp_path, monkeypatch, "attachment-else-description")
        issue = self._issue(body=b"")
        issue["fields"]["issuetype"]["name"] = "Feature"
        with patch("fetch_strategy.download_attachment", return_value=b""):
            path = _write_strategy(issue, server="s", user="u", token="t")
        assert "The description text" in open(path).read()

    def test_batch_skips_empty_attachment_and_accounts(self, tmp_path,
                                                      monkeypatch):
        """A size-0 attachment skips the Initiative ticket like a
        missing one — and lands in the skip accounting file the run
        report reads."""
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"),
                        tmp_path / "workloads")
        good = self._issue(key="RHAISTRAT-1", body=b"real body")
        empty = self._issue(key="RHAISTRAT-2", body=b"")
        ids_file = str(tmp_path / "ids.txt")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues",
                   return_value=[good, empty]), \
             patch("fetch_strategy.download_attachment",
                   return_value=b"real body"):
            from fetch_strategy import cmd_fetch
            cmd_fetch(["jql", "--ids-file", ids_file])
        with open(ids_file) as f:
            assert f.read().split() == ["RHAISTRAT-1"]
        skips = yaml.safe_load(open("tmp/fetch-skips.yaml"))
        assert skips["missing_attachment"] == 1

    def test_batch_without_skips_leaves_no_stale_accounting(self, tmp_path,
                                                            monkeypatch):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"),
                        tmp_path / "workloads")
        (tmp_path / "tmp").mkdir(exist_ok=True)
        (tmp_path / "tmp/fetch-skips.yaml").write_text(
            "missing_attachment: 5\n")
        good = self._issue(key="RHAISTRAT-1", body=b"real body")
        ids_file = str(tmp_path / "ids.txt")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues",
                   return_value=[good]), \
             patch("fetch_strategy.download_attachment",
                   return_value=b"real body"):
            from fetch_strategy import cmd_fetch
            cmd_fetch(["jql", "--ids-file", ids_file])
        assert not (tmp_path / "tmp/fetch-skips.yaml").exists()


class TestFetchOneRefusalMarkers:
    """E8 (jctanner): every terminal fetch-one failure writes
    .fetch-refused — door checks, unclaimed pairs, and download
    failures included. The dispatcher reads the marker instead of
    polling a strategy file that will never appear."""

    def _issue(self, issuetype="Initiative", attachment_body=b"body"):
        attachment = [{
            "filename": "RHAISTRAT-1-strategy.md",
            "content": "https://j.example/1", "size": len(attachment_body),
            "created": "2026-01-01T00:00:00Z"}] if attachment_body else []
        return {"key": "RHAISTRAT-1",
                "fields": {"summary": "s", "description": "d",
                           "labels": ["strat-creator-human-sign-off",
                                      "strat-creator-rubric-pass"],
                           "issuelinks": [], "status": {}, "priority": {},
                           "attachment": attachment,
                           "project": {"key": "RHAISTRAT"},
                           "issuetype": {"name": issuetype}}}

    def _workloads(self, tmp_path, monkeypatch, bind=None):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"),
                        tmp_path / "workloads")
        if bind:
            _bind_workload(tmp_path, bind)

    def _marker(self, tmp_path):
        p = tmp_path / "artifacts/strat-tasks/RHAISTRAT-1.fetch-refused"
        assert p.exists(), "no refusal marker written"
        return p.read_text()

    def test_door_check_failure_writes_marker(self, tmp_path, monkeypatch):
        self._workloads(tmp_path, monkeypatch, bind="rhai-initiative")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue",
                   return_value=self._issue(issuetype="Feature")):
            from fetch_strategy import cmd_fetch_one
            with pytest.raises(SystemExit, match="does not match"):
                cmd_fetch_one(["RHAISTRAT-1"])
        assert "issue type" in self._marker(tmp_path)

    def test_unclaimed_pair_writes_marker(self, tmp_path, monkeypatch):
        """Path 3 makes this reachable on the default no-flag path: a
        ticket whose (project, issue_type) no descriptor claims is
        terminal for the wave."""
        self._workloads(tmp_path, monkeypatch)  # stateless: auto-select
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue",
                   return_value=self._issue(issuetype="Bug")):
            from fetch_strategy import cmd_fetch_one
            with pytest.raises(ValueError, match="no workload claims"):
                cmd_fetch_one(["RHAISTRAT-1"])
        assert "no workload claims" in self._marker(tmp_path)

    def test_download_failure_writes_marker(self, tmp_path, monkeypatch):
        self._workloads(tmp_path, monkeypatch, bind="rhai-initiative")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue",
                   return_value=self._issue()), \
             patch("fetch_strategy.download_attachment",
                   side_effect=urllib.error.URLError("net down")):
            from fetch_strategy import cmd_fetch_one
            with pytest.raises(SystemExit, match="failed to download"):
                cmd_fetch_one(["RHAISTRAT-1"])
        assert "failed to download" in self._marker(tmp_path)

    def test_empty_attachment_writes_marker(self, tmp_path, monkeypatch):
        self._workloads(tmp_path, monkeypatch, bind="rhai-initiative")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue",
                   return_value=self._issue(attachment_body=b"")):
            from fetch_strategy import cmd_fetch_one
            with pytest.raises(SystemExit, match="attachment missing"):
                cmd_fetch_one(["RHAISTRAT-1"])
        assert "attachment missing" in self._marker(tmp_path)

    def test_success_clears_marker(self, tmp_path, monkeypatch):
        self._workloads(tmp_path, monkeypatch, bind="rhai-initiative")
        stale = tmp_path / "artifacts/strat-tasks"
        stale.mkdir(parents=True)
        (stale / "RHAISTRAT-1.fetch-refused").write_text("old refusal\n")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy._fetch_issue",
                   return_value=self._issue()), \
             patch("fetch_strategy.download_attachment", return_value=b"b"):
            from fetch_strategy import cmd_fetch_one
            assert cmd_fetch_one(["RHAISTRAT-1"]) is None
        assert not (stale / "RHAISTRAT-1.fetch-refused").exists()


class TestBatchSkipsUnhealthyTicket:
    """F2 (jctanner round-3): one unhealthy ticket must not abort the
    batch — the healthy ones are published, the bad one is skipped and
    counted."""

    def _issue(self, key, body):
        return {"key": key,
                "fields": {"summary": "s", "description": "d",
                           "labels": ["strat-creator-human-sign-off",
                                      "strat-creator-rubric-pass"],
                           "issuelinks": [], "status": {}, "priority": {},
                           "attachment": [{
                               "filename": f"{key}-strategy.md",
                               "content": "https://j.example/1",
                               "size": len(body),
                               "created": "2026-01-01T00:00:00Z"}],
                           "project": {"key": "RHAISTRAT"},
                           "issuetype": {"name": "Initiative"}}}

    def test_whitespace_attachment_skips_ticket_not_batch(self, tmp_path,
                                                          monkeypatch):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"),
                        tmp_path / "workloads")
        good = self._issue("RHAISTRAT-1", b"real body")
        bad = self._issue("RHAISTRAT-2", b"   \n")  # nonzero size, empty
        ids_file = str(tmp_path / "ids.txt")
        with patch("fetch_strategy.require_env",
                   return_value=("s", "u", "t")), \
             patch("fetch_strategy.verify_jira_auth"), \
             patch("fetch_strategy._search_issues",
                   return_value=[good, bad]), \
             patch("fetch_strategy.download_attachment",
                   side_effect=[b"real body", b"   \n"]):
            from fetch_strategy import cmd_fetch
            cmd_fetch(["jql", "--ids-file", ids_file])
        with open(ids_file) as f:
            assert f.read().split() == ["RHAISTRAT-1"]
        skips = yaml.safe_load(open("tmp/fetch-skips.yaml"))
        assert skips["missing_attachment"] == 1
        assert (tmp_path / "artifacts/strat-tasks/RHAISTRAT-1.md").exists()
        assert not (tmp_path / "artifacts/strat-tasks/RHAISTRAT-2.md").exists()
