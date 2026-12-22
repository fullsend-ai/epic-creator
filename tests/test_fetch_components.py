import io
from pathlib import Path
import sys
import urllib.error
from unittest.mock import Mock, patch

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_components
import submit


@pytest.fixture
def component_output(tmp_path, monkeypatch):
    monkeypatch.delenv("EPIC_SKIP_BOOTSTRAP", raising=False)
    monkeypatch.delenv("EPIC_SKIP_COMPONENT_FETCH", raising=False)
    output = tmp_path / ".context" / "rhai-components.txt"
    monkeypatch.setattr(fetch_components, "OUTPUT_PATH", str(output))
    return output


@pytest.mark.parametrize("bootstrap_skip", [None, "1"])
@pytest.mark.parametrize("component_skip", [None, ""])
def test_fetches_components_with_architecture_bootstrap_skipped(
        component_output, monkeypatch, bootstrap_skip, component_skip):
    if bootstrap_skip is not None:
        monkeypatch.setenv("EPIC_SKIP_BOOTSTRAP", bootstrap_skip)
    if component_skip is not None:
        monkeypatch.setenv("EPIC_SKIP_COMPONENT_FETCH", component_skip)
    credentials = ("https://jira.example.com", "user", "test-token")
    monkeypatch.setattr(fetch_components, "require_env", lambda: credentials)
    monkeypatch.setattr(fetch_components, "verify_jira_auth", Mock())
    api = Mock(return_value=[{"name": "Widget B"}, {"name": " Widget A "}])
    monkeypatch.setattr(fetch_components, "api_call_with_retry", api)

    fetch_components.main()

    api.assert_called_once_with(
        credentials[0], f"/project/{fetch_components.PROJECT}/components",
        credentials[1], credentials[2])
    assert component_output.read_text() == "Widget A\nWidget B\n"


@pytest.mark.parametrize("use_eval_config", [False, True])
def test_component_skip_preserves_fixture_without_credentials_or_network(
        component_output, monkeypatch, use_eval_config):
    if use_eval_config:
        config_path = (Path(__file__).resolve().parents[1]
                       / "eval" / "epic-decompose.yaml")
        env = yaml.safe_load(config_path.read_text())["execution"]["env"]
    else:
        env = {"EPIC_SKIP_COMPONENT_FETCH": "1"}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    component_output.parent.mkdir()
    fixture = b"Fixture Component\n"
    component_output.write_bytes(fixture)
    credentials = Mock(side_effect=AssertionError("Unexpected credential lookup"))
    api = Mock(side_effect=AssertionError("Unexpected API request"))
    auth = Mock(side_effect=AssertionError("Unexpected identity check"))
    monkeypatch.setattr(fetch_components, "require_env", credentials)
    monkeypatch.setattr(fetch_components, "api_call_with_retry", api)
    monkeypatch.setattr(fetch_components, "verify_jira_auth", auth)

    fetch_components.main()

    credentials.assert_not_called()
    api.assert_not_called()
    auth.assert_not_called()
    assert component_output.read_bytes() == fixture


def test_eval_does_not_intercept_component_fetch():
    config_path = (Path(__file__).resolve().parents[1]
                   / "eval" / "epic-decompose.yaml")
    config = yaml.safe_load(config_path.read_text())
    matches = [tool["match"] for tool in config["inputs"]["tools"]]

    assert any("fetch_strategy.py" in match for match in matches)
    assert not any("fetch_components.py" in match for match in matches)


def test_fetch_and_submit_share_working_directory_component_cache(
        tmp_path, monkeypatch):
    monkeypatch.delenv("EPIC_SKIP_BOOTSTRAP", raising=False)
    monkeypatch.delenv("EPIC_SKIP_COMPONENT_FETCH", raising=False)
    monkeypatch.chdir(tmp_path)

    expected = tmp_path / ".context" / "rhai-components.txt"
    assert Path(fetch_components.OUTPUT_PATH).resolve() == expected.resolve()
    assert Path(submit.COMPONENTS_PATH).resolve() == expected.resolve()
    assert not expected.exists()

    credentials = ("https://jira.example.com", "user", "test-token")
    monkeypatch.setattr(fetch_components, "require_env", lambda: credentials)
    monkeypatch.setattr(fetch_components, "verify_jira_auth", Mock())
    api = Mock(return_value=[{"name": "Widget B"}, {"name": " Widget A "}])
    monkeypatch.setattr(fetch_components, "api_call_with_retry", api)

    fetch_components.main()

    api.assert_called_once_with(
        credentials[0], f"/project/{fetch_components.PROJECT}/components",
        credentials[1], credentials[2])
    assert expected.read_text() == "Widget A\nWidget B\n"
    assert submit._load_valid_components() == {"Widget A", "Widget B"}


def test_failed_identity_check_stops_before_component_read(
        component_output, monkeypatch, capsys):
    credentials = ("https://jira.example.com", "user", "test-token")
    monkeypatch.setattr(fetch_components, "require_env", lambda: credentials)
    auth = Mock(side_effect=fetch_components.JiraReadError(
        "Jira authentication check failed: HTTP 401."))
    api = Mock(side_effect=AssertionError("Unexpected component read"))
    monkeypatch.setattr(fetch_components, "verify_jira_auth", auth)
    monkeypatch.setattr(fetch_components, "api_call_with_retry", api)

    with pytest.raises(SystemExit) as failure:
        fetch_components.main()

    assert failure.value.code == 1
    auth.assert_called_once_with(*credentials)
    api.assert_not_called()
    assert "Jira authentication check failed: HTTP 401." in capsys.readouterr().err
    assert not component_output.exists()


def test_rejected_token_is_reported_as_auth_error_not_missing_project(
        component_output, monkeypatch, capsys):
    """A bad token gets Jira's anonymous 404; the header must win."""
    monkeypatch.setenv("JIRA_SERVER", "https://jira.example.com")
    monkeypatch.setenv("JIRA_USER", "bot@example.com")
    monkeypatch.setenv("JIRA_TOKEN", "test-token")
    body = b"Issue does not exist or you do not have permission to see it."
    error = urllib.error.HTTPError(
        "https://jira.example.com/rest/api/3/myself", 404, "Not Found",
        {"X-Seraph-LoginReason": "AUTHENTICATED_FAILED"}, io.BytesIO(body))

    with patch("urllib.request.urlopen", side_effect=error) as request:
        with pytest.raises(SystemExit) as failure:
            fetch_components.main()

    assert failure.value.code == 1
    request.assert_called_once()
    assert request.call_args.args[0].full_url.endswith("/rest/api/3/myself")
    output = capsys.readouterr().err
    assert "Jira rejected the credentials for JIRA_USER" in output
    assert "AUTHENTICATED_FAILED" in output
    assert "HTTP 404" not in output
    assert "test-token" not in output
    assert not component_output.exists()
