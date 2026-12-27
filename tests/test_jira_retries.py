"""Jira transport regressions for submission, reads, and attachments."""

import io
import json
import os
import sys
import urllib.error
import urllib.request
from email.utils import formatdate
from unittest.mock import MagicMock, call, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import jira_utils as jira


SERVER = "https://jira.example.com"
AUTH = (SERVER, "user", "private-token")
FILE = {"filename": "plan.yaml", "content": SERVER + "/attachment/1"}


def failure(code, headers=None):
    return urllib.error.HTTPError(
        SERVER + "/private-path", code, "private-reason", headers,
        io.BytesIO(b"private-body"))


def response(payload):
    result = MagicMock()
    result.__enter__.return_value = result
    result.status = 200
    result.headers = {}
    result.read.return_value = (payload if isinstance(payload, bytes)
                                else json.dumps(payload).encode())
    return result


@pytest.fixture(autouse=True)
def transport():
    with patch("urllib.request.urlopen") as request, \
         patch("jira_utils.time.sleep") as sleep:
        yield request, sleep


@pytest.mark.parametrize("link", [False, True], ids=["identity", "dependency"])
def test_recovers_after_three_503s(transport, link, capsys):
    request, sleep = transport
    request.side_effect = [failure(503) for _ in range(3)] + [
        response({"active": True, "accountId": "bot"})]
    if link:
        jira.create_issue_link(*AUTH, "Blocks", "TEST-1", "TEST-2")
    else:
        assert jira.verify_jira_auth(*AUTH) == "bot"
    assert request.call_count == 4
    assert sleep.call_count == 3
    operation = "POST /issueLink" if link else "GET /myself"
    assert f"{operation} attempt 3/6" in capsys.readouterr().err


def test_exhaustion_has_one_less_sleep_than_attempts(transport, capsys):
    request, sleep = transport
    request.side_effect = [failure(status) for status in (500, 502, 503, 504, 429, 503)]
    with patch("jira_utils.random.uniform", side_effect=lambda low, high: high):
        with pytest.raises(jira.JiraReadError, match="HTTP 503"):
            jira.verify_jira_auth(*AUTH)
    assert request.call_count == 6
    assert [c.args[0] for c in sleep.call_args_list] == pytest.approx(
        [2.4, 4.8, 9.6, 19.2, 38.4])
    last = capsys.readouterr().err.splitlines()[-1]
    assert "attempt 6/6" in last and "exhausted" in last
    assert "retrying" not in last


def test_retry_after_and_safe_logging(transport, capsys):
    request, sleep = transport
    headers = {"Retry-After": "13", "ATL-TraceId": "123abc",
               "X-AREQUESTID": "1x23x4", "X-Request-Id": "bad\nprivate-token",
               "Set-Cookie": "private-cookie"}
    request.side_effect = [failure(503, headers), response({"issues": []})]
    jira.api_call_with_retry(SERVER, "/search/jql?jql=private-query", *AUTH[1:])
    sleep.assert_called_once_with(13)
    output = capsys.readouterr().err
    for item in ["GET /search/jql", "attempt 1/6", "HTTP 503", "13s",
                 "atl-traceid=123abc", "x-arequestid=1x23x4"]:
        assert item in output
    assert "private" not in output


def test_download_honors_date_and_falls_back_for_bad_header(transport):
    request, sleep = transport
    request.side_effect = [
        failure(429, {"retry-after": formatdate(1011, usegmt=True)}),
        failure(500, {"Retry-After": "invalid"}), response(b"plan")]
    with patch("jira_utils.time.time", return_value=1000), \
         patch("jira_utils.random.uniform", return_value=0):
        assert jira.download_attachment(FILE["content"], *AUTH[1:]) == b"plan"
    assert sleep.call_args_list == [call(11), call(4)]


def test_excessive_retry_after_stops_instead_of_retrying_early(transport):
    request, sleep = transport
    request.side_effect = failure(503, {"Retry-After": "999999"})
    with pytest.raises(jira.JiraReadError, match="HTTP 503"):
        jira.verify_jira_auth(*AUTH)
    assert request.call_count == 1
    sleep.assert_not_called()


@pytest.mark.parametrize("write", [
    lambda: jira.create_issue(*AUTH, "TEST", "Epic", "title", {}, "Major"),
    lambda: jira.add_comment(*AUTH, "TEST-1", {}),
    lambda: jira.do_transition(*AUTH, "TEST-1", "1"),
], ids=["create", "comment", "transition"])
@pytest.mark.parametrize("error", [failure(500), failure(503, {"Retry-After": "3"}),
                                   TimeoutError(), urllib.error.URLError("timeout")])
def test_ambiguous_writes_are_not_repeated(transport, write, error):
    request, sleep = transport
    request.side_effect = error
    with pytest.raises(type(error)):
        write()
    assert request.call_count == 1
    sleep.assert_not_called()


def upload():
    return jira.add_attachment(*AUTH, "TEST-1", "plan.yaml", "plan")


def test_upload_retries_rate_limit_then_checks_ambiguous_failure(transport):
    request, sleep = transport
    request.side_effect = [
        failure(429, {"Retry-After": "6"}), failure(500, {"Retry-After": "9"}),
        response({"fields": {"attachment": []}}), response([FILE])]
    assert upload() == [FILE]
    assert [c.args[0].get_method() for c in request.call_args_list] == [
        "POST", "POST", "GET", "POST"]
    assert sleep.call_args_list == [call(6), call(9)]


def test_upload_recognizes_already_saved_bytes_after_timeout(transport):
    request, _ = transport
    request.side_effect = [
        TimeoutError(), response({"fields": {"attachment": [FILE]}}),
        response(b"plan")]
    assert upload() == [FILE]
    assert [c.args[0].get_method() for c in request.call_args_list] == [
        "POST", "GET", "GET"]


def test_verification_download_keeps_credentials_on_original_request(transport):
    request, _ = transport
    request.side_effect = [
        failure(503), response({"fields": {"attachment": [FILE]}}),
        response(b"plan")]
    assert upload() == [FILE]
    download = request.call_args.args[0]
    assert download.has_header("Authorization")
    redirected = urllib.request.HTTPRedirectHandler().redirect_request(
        download, None, 303, "See Other", {}, "https://media.example.com/file")
    assert not redirected.has_header("Authorization")


@pytest.mark.parametrize("attachments", [
    None, [FILE], [FILE, FILE], [{"filename": None}], [{"filename": " "}],
    [{"filename": 123}], [{"filename": "plan.yaml", "content": None}],
])
def test_upload_stops_if_verification_is_inconclusive(transport, attachments):
    request, _ = transport
    request.side_effect = [
        failure(503), response({"fields": {"attachment": attachments}}),
        response(b"diff")]
    with pytest.raises(jira.JiraReadError):
        upload()
    assert sum(c.args[0].get_method() == "POST" for c in request.call_args_list) == 1


def test_failed_dependency_link_reports_status_without_http_payload(transport, capsys):
    from submit import _create_dependency_links

    request, sleep = transport
    request.side_effect = [failure(503) for _ in range(6)]
    plan = [{"epic_id": "second", "dependencies": ["first"]}]
    keys = {"first": "TEST-1", "second": "TEST-2"}
    assert _create_dependency_links(*AUTH, plan, keys) == 1
    output = capsys.readouterr().err
    assert "ERROR linking TEST-1 -> TEST-2: HTTP 503" in output
    assert "private" not in output
    assert sleep.call_count == 5


@pytest.mark.parametrize("mode", ["attachment", "attachment-else-description", "combined"])
@pytest.mark.parametrize("error", [urllib.error.URLError, TimeoutError, ConnectionError])
def test_download_failure_stays_sanitized_in_strategy_caller(transport, capsys, mode, error):
    from fetch_strategy import SourceContentError, resolve_source_body

    request, _ = transport
    request.side_effect = error("private-transport-detail")
    file = dict(FILE, filename="TEST-1-strategy.md", size=100)
    issue = {"key": "TEST-1", "fields": {"attachment": [file], "description": "fallback"}}
    workload = {"id": "example", "source": {"content": mode}}
    if mode == "attachment-else-description":
        assert resolve_source_body(issue, workload, *AUTH) == ("fallback", None)
        message = ""
    else:
        with pytest.raises(SourceContentError if mode == "attachment" else SystemExit) as exc:
            resolve_source_body(issue, workload, *AUTH)
        message = str(exc.value)
    output = message + capsys.readouterr().err
    assert "failed to download" in output and "attempts exhausted" in output
    assert "private-transport-detail" not in output


def test_component_fetch_error_stays_sanitized(transport, capsys, monkeypatch):
    import fetch_components

    monkeypatch.delenv("EPIC_SKIP_COMPONENT_FETCH", raising=False)
    request, _ = transport
    request.side_effect = failure(503)
    with patch.object(fetch_components, "require_env", return_value=AUTH), \
         pytest.raises(SystemExit):
        fetch_components.main()
    output = capsys.readouterr().err
    assert "Error fetching components: HTTP 503" in output
    assert "private" not in output


def test_cleanup_lookup_stops_with_sanitized_error(transport, capsys):
    import cleanup_epics

    request, _ = transport
    request.side_effect = failure(503)
    with patch.object(cleanup_epics, "require_env", return_value=AUTH), \
         patch.object(sys, "argv", ["cleanup_epics.py", "RHAISTRAT-1", "--dry-run"]), \
         pytest.raises(SystemExit) as exc:
        cleanup_epics.main()
    assert exc.value.code == 1
    output = capsys.readouterr().err
    assert "ERROR looking up epics: HTTP 503" in output and "private" not in output


@pytest.mark.parametrize("failed_step", ["unlink", "label"])
def test_cleanup_error_stays_sanitized(transport, capsys, failed_step):
    import cleanup_epics

    request, _ = transport
    epic = {"key": "TEST-2", "fields": {"summary": "Test", "status": {"name": "Closed"}}}
    steps = [response({"issues": [epic]})]
    if failed_step == "label":
        steps.append(response(None))
    request.side_effect = steps + [failure(503) for _ in range(6)]
    _, errors = cleanup_epics.cleanup_strategy(
        *AUTH, "TEST-1", cleanup_epics._resolve_target(None))
    assert errors == 1
    output = capsys.readouterr().err
    assert "HTTP 503" in output and "private" not in output
