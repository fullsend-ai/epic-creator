#!/usr/bin/env python3
"""Tests for skills/repository-resolution/scripts/sources.py — the source loader."""
import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skills" / "repository-resolution" / "scripts"))
import sources  # noqa: E402
from sources import SourceConfigError, SourceError  # noqa: E402

SCHEMA = ROOT / "skills" / "repository-resolution" / "schema" / \
    "resolver.schema.json"
ARCH_URL = "https://github.com/example/architecture-context"


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e",
                            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e"))


def _make_repo(path, files):
    path.mkdir(parents=True)
    _git(path, "init", "--quiet")
    for rel, content in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    _git(path, "add", "-A")
    _git(path, "commit", "--quiet", "-m", "init")
    return path


def _local_fetcher(remotes):
    """A fetcher that serves HTTPS source URLs from local repositories."""
    calls = []

    def fetch(url, ref, paths, workdir, release=None):
        calls.append((url, ref, paths) if release is None
                     else (url, ref, paths, release))
        repo = remotes[url]
        sha = subprocess.run(["git", "rev-parse", f"{ref}^{{commit}}"], cwd=repo,
                             check=True, capture_output=True, text=True).stdout.strip()
        return repo, sha

    fetch.calls = calls
    return fetch


def _config(**overrides):
    config = {
        "version": 1,
        "group": "test",
        "sources": [{
            "id": "architecture", "url": ARCH_URL, "ref": "main",
            "paths": ["architecture/v1/"], "role": "architecture",
        }],
        "repository_data": {"source": "architecture",
                            "path": "architecture/v1/component-map.json",
                            "host": "github.com"},
    }
    config.update(overrides)
    return config


def _write_config(tmp_path, config):
    path = tmp_path / "resolver.yaml"
    path.write_text(yaml.safe_dump(config))
    return path


@pytest.fixture
def arch_repo(tmp_path):
    repo = _make_repo(tmp_path / "arch", {
        "architecture/v1/component-map.json": '{"components": {}}\n',
        "architecture/v1/dashboard.md": "The dashboard lives in odh-dashboard.\n",
        "architecture/v2/other.md": "not declared\n",
    })
    _git(repo, "branch", "-M", "main")
    return repo


class TestRealConfig:
    def test_shipped_config_is_valid(self):
        config, _ = sources.read_config(ROOT / "config" / "resolver.yaml")
        assert config["group"] == "rhai"

    def test_consumer_override_is_the_shipped_schema_plus_jira(self):
        """config/_schema/resolver.schema.json is a hand-maintained copy of
        the skill's shipped schema, extended with the consumer jira
        section. This pins the copy to the original: a change to the
        shipped contract must be carried over deliberately or this fails,
        so the two cannot drift apart silently."""
        shipped = json.loads((ROOT / "skills/repository-resolution/schema" /
                              "resolver.schema.json").read_text())
        override = json.loads((ROOT / "config/_schema" /
                               "resolver.schema.json").read_text())
        jira = override["properties"].pop("jira")
        for meta in ("$id", "title", "description"):
            shipped.pop(meta, None)
            override.pop(meta, None)
        assert override == shipped
        assert jira["required"] == ["repository_url_field"]


class TestSchemaPriority:
    def test_consumer_schema_overrides_the_shipped_one(self, tmp_path):
        """A `_schema/resolver.schema.json` beside the config replaces the
        schema shipped with the skill — tightening validation for the
        group. The shipped one is the fallback, not the winner."""
        config = tmp_path / "resolver.yaml"
        config.write_text("version: 1\n")
        override = tmp_path / "_schema" / "resolver.schema.json"
        override.parent.mkdir()
        override.write_text("{}")
        assert sources._default_schema(config) == override

    def test_shipped_schema_when_no_override(self, tmp_path):
        config = tmp_path / "resolver.yaml"
        config.write_text("version: 1\n")
        chosen = sources._default_schema(config)
        assert chosen.name == "resolver.schema.json"
        assert "skills" in str(chosen) and "schema" in str(chosen)

    def test_malformed_schema_override_is_a_config_error(self, tmp_path):
        """A broken override schema is a classified configuration failure,
        not a SchemaError crash."""
        bad = tmp_path / "schema.json"
        bad.write_text('{"type": "not-a-type"}')
        with pytest.raises(SourceConfigError, match="not a valid JSON Schema"):
            sources.validate_config({"version": 1}, bad)

    def test_permissive_schema_override_still_enforces_the_floor(self, tmp_path):
        """An override that enforces nothing (even `{}`) cannot let a
        config through that the loader's own rules would crash on."""
        permissive = tmp_path / "schema.json"
        permissive.write_text("{}")
        with pytest.raises(SourceConfigError, match="missing"):
            sources.validate_config({"group": "x"}, permissive)
        with pytest.raises(SourceConfigError, match="must be a mapping"):
            sources.validate_config(["not", "a", "config"], permissive)
        with pytest.raises(SourceConfigError, match="list of source"):
            sources.validate_config({"version": 1, "group": "g",
                                     "sources": "nope",
                                     "repository_data": {}}, permissive)
        with pytest.raises(SourceConfigError, match="repository_data"):
            sources.validate_config({"version": 1, "group": "g", "sources": [],
                                     "repository_data": "nope"}, permissive)
        with pytest.raises(SourceConfigError, match="source declaration"):
            sources.validate_config({"version": 1, "group": "g",
                                     "sources": [{"url": "x"}],
                                     "repository_data": {}}, permissive)
        with pytest.raises(SourceConfigError, match="repository_data is missing"):
            sources.validate_config({"version": 1, "group": "g", "sources": [],
                                     "repository_data": {}}, permissive)


class TestValidation:
    def _invalid(self, config, match):
        with pytest.raises(SourceConfigError, match=match):
            sources.validate_config(config, SCHEMA)

    def _with_source(self, **changes):
        config = _config()
        config["sources"][0].update(changes)
        return config

    @pytest.mark.parametrize("url", [
        "file:///etc",
        "http://github.com/a/b",
        "https://token@github.com/a/b",
        "https://user:pass@github.com/a/b",
        "https://github.com/a/b?x=1",
        "https://github.com/a/b#frag",
        "https://github.com:8443/a/b",
        "ssh://git@github.com/a/b",
        "git@github.com:a/b.git",
        "/local/path",
    ])
    def test_rejects_non_contract_urls(self, url):
        self._invalid(self._with_source(url=url), "invalid|HTTPS|credentials")

    def test_check_url_rejects_dot_segments(self):
        with pytest.raises(SourceConfigError, match="not canonical"):
            sources.check_url("https://github.com/a/../b")

    @pytest.mark.parametrize("path", ["../outside", "a/../../b", "/etc", "a/.."])
    def test_rejects_escaping_paths(self, path):
        self._invalid(self._with_source(paths=[path]), "invalid|'..'|relative|escapes")

    def test_rejects_duplicate_ids(self):
        config = _config()
        config["sources"].append(dict(config["sources"][0], role="mapping"))
        self._invalid(config, "duplicate source ids")

    def test_requires_exactly_one_architecture_source(self):
        config = _config()
        config["sources"].append(dict(config["sources"][0], id="arch2"))
        self._invalid(config, "role 'architecture'")
        self._invalid(self._with_source(role="mapping"), "role 'architecture'")

    def test_repository_data_must_name_declared_source(self):
        config = _config()
        config["repository_data"]["source"] = "missing"
        self._invalid(config, "not a declared source")

    def test_self_source_is_pinned_to_head(self):
        config = _config()
        config["sources"].append({"id": "mapping", "url": "self", "ref": "main",
                                  "paths": ["config/x.yaml"], "role": "mapping"})
        self._invalid(config, "pinned to HEAD")

    def test_shipped_schema_rejects_consumer_sections(self):
        """The skill is consumer-agnostic: its shipped schema accepts no
        jira section — a consumer extends the schema on its own side."""
        config = _config()
        config["jira"] = {"repository_url_field": "customfield_10933"}
        self._invalid(config, "jira")

    def test_consumer_override_requires_the_jira_field(self):
        """epic-creator's consumer-side schema (config/_schema/) is what
        validates its own config: the jira section is required there, and
        a jira section without repository_url_field is rejected."""
        override = ROOT / "config" / "_schema" / "resolver.schema.json"
        config = _config()
        config["jira"] = {"repository_url_field": "customfield_10933"}
        sources.validate_config(config, override)
        del config["jira"]["repository_url_field"]
        with pytest.raises(SourceConfigError, match="repository_url_field"):
            sources.validate_config(config, override)

    def test_unknown_keys_are_invalid(self):
        self._invalid(_config(extra=True), "invalid")

    def test_invalid_yaml_is_config_error(self, tmp_path):
        path = tmp_path / "resolver.yaml"
        path.write_text("sources: [unclosed\n")
        with pytest.raises(SourceConfigError, match="not valid YAML"):
            sources.read_config(path, SCHEMA)


class TestLoad:
    def test_snapshots_declared_paths_at_resolved_sha(self, tmp_path, arch_repo):
        fetcher = _local_fetcher({ARCH_URL: arch_repo})
        out = tmp_path / "out"
        manifest = sources.load(_write_config(tmp_path, _config()), out,
                                fetcher=fetcher, schema_path=SCHEMA)

        source = manifest["sources"][0]
        head = subprocess.run(["git", "rev-parse", "main"], cwd=arch_repo, check=True,
                              capture_output=True, text=True).stdout.strip()
        assert source["sha"] == head
        assert source["paths"] == ["architecture/v1"]
        assert source["files"] == 2
        assert (out / "architecture/architecture/v1/dashboard.md").read_text() == \
            "The dashboard lives in odh-dashboard.\n"
        assert not (out / "architecture/architecture/v2").exists()
        assert (out / "manifest.json").exists()
        assert fetcher.calls == [(ARCH_URL, "main", ["architecture/v1"])]

    def test_manifest_carries_no_consumer_sections(self, tmp_path, arch_repo):
        """The manifest describes sources only; consumer settings (Jira
        fields and the like) never pass through the skill."""
        fetcher = _local_fetcher({ARCH_URL: arch_repo})
        manifest = sources.load(_write_config(tmp_path, _config()), tmp_path / "out",
                                fetcher=fetcher, schema_path=SCHEMA)
        assert "jira" not in manifest

    def test_agent_files_are_copied_and_recorded(self, tmp_path, arch_repo):
        (arch_repo / "AGENTS.md").write_text("# Agents\n")
        (arch_repo / "AGENT_USAGE.md").write_text("# Usage\n")
        _git(arch_repo, "add", "-A")
        _git(arch_repo, "commit", "--quiet", "-m", "agent files")
        fetcher = _local_fetcher({ARCH_URL: arch_repo})
        out = tmp_path / "out"
        manifest = sources.load(_write_config(tmp_path, _config()), out,
                                fetcher=fetcher, schema_path=SCHEMA)
        entry = manifest["sources"][0]
        assert "AGENTS.md" in entry["root_files"]
        assert "AGENT_USAGE.md" in entry["root_files"]
        assert (out / "architecture/AGENT_USAGE.md").read_text() == "# Usage\n"
        # guidance files are not part of the content hash (not evidence)
        assert entry["files"] == 2

    def test_agent_files_absent_is_an_empty_list(self, tmp_path, arch_repo):
        fetcher = _local_fetcher({ARCH_URL: arch_repo})
        manifest = sources.load(_write_config(tmp_path, _config()), tmp_path / "out",
                                fetcher=fetcher, schema_path=SCHEMA)
        assert "AGENTS.md" not in manifest["sources"][0]["root_files"]

    def test_self_source_has_no_agent_files(self, tmp_path, arch_repo):
        consumer = _make_repo(tmp_path / "consumer",
                              {"config/mapping.yaml": "committed: true\n"})
        config = _config()
        config["sources"].append({"id": "mapping", "url": "self", "ref": "HEAD",
                                  "paths": ["config/mapping.yaml"], "role": "mapping"})
        manifest = sources.load(_write_config(tmp_path, config), tmp_path / "out",
                                repo_root=consumer,
                                fetcher=_local_fetcher({ARCH_URL: arch_repo}),
                                schema_path=SCHEMA)
        by_id = {s["id"]: s for s in manifest["sources"]}
        assert by_id["mapping"]["root_files"] == []

    def test_content_hash_is_stable_and_content_sensitive(self, tmp_path, arch_repo):
        fetcher = _local_fetcher({ARCH_URL: arch_repo})
        config = _write_config(tmp_path, _config())
        first = sources.load(config, tmp_path / "a", fetcher=fetcher, schema_path=SCHEMA)
        second = sources.load(config, tmp_path / "b", fetcher=fetcher, schema_path=SCHEMA)
        assert first["sources"][0]["content_hash"] == second["sources"][0]["content_hash"]

        (arch_repo / "architecture/v1/dashboard.md").write_text("changed\n")
        _git(arch_repo, "commit", "--quiet", "-am", "change")
        third = sources.load(config, tmp_path / "c", fetcher=fetcher, schema_path=SCHEMA)
        assert third["sources"][0]["content_hash"] != first["sources"][0]["content_hash"]

    def test_self_source_reads_committed_head_not_working_tree(self, tmp_path, arch_repo):
        consumer = _make_repo(tmp_path / "consumer",
                              {"config/mapping.yaml": "committed: true\n"})
        (consumer / "config/mapping.yaml").write_text("uncommitted: true\n")
        config = _config()
        config["sources"].append({"id": "mapping", "url": "self", "ref": "HEAD",
                                  "paths": ["config/mapping.yaml"], "role": "mapping"})
        out = tmp_path / "out"
        sources.load(_write_config(tmp_path, config), out, repo_root=consumer,
                     fetcher=_local_fetcher({ARCH_URL: arch_repo}), schema_path=SCHEMA)
        assert (out / "mapping/config/mapping.yaml").read_text() == "committed: true\n"

    def test_missing_declared_path_is_config_error(self, tmp_path, arch_repo):
        config = _config()
        config["sources"][0]["paths"] = ["architecture/v1", "architecture/v9"]
        with pytest.raises(SourceConfigError, match="architecture/v9"):
            sources.load(_write_config(tmp_path, config), tmp_path / "out",
                         fetcher=_local_fetcher({ARCH_URL: arch_repo}),
                         schema_path=SCHEMA)

    def test_symlink_in_declared_path_is_rejected(self, tmp_path, arch_repo):
        (arch_repo / "architecture/v1/link.md").symlink_to("/etc/passwd")
        _git(arch_repo, "add", "-A")
        _git(arch_repo, "commit", "--quiet", "-m", "symlink")
        with pytest.raises(SourceConfigError, match="non-regular file"):
            sources.load(_write_config(tmp_path, _config()), tmp_path / "out",
                         fetcher=_local_fetcher({ARCH_URL: arch_repo}),
                         schema_path=SCHEMA)

    def test_refuses_non_empty_output_directory(self, tmp_path, arch_repo):
        out = tmp_path / "out"
        out.mkdir()
        (out / "stale.json").write_text("{}")
        with pytest.raises(SourceConfigError, match="not empty"):
            sources.load(_write_config(tmp_path, _config()), out,
                         fetcher=_local_fetcher({ARCH_URL: arch_repo}),
                         schema_path=SCHEMA)

    def test_invalid_config_fetches_nothing(self, tmp_path, arch_repo):
        config = _config()
        config["sources"][0]["url"] = "file:///etc"
        fetcher = _local_fetcher({ARCH_URL: arch_repo})
        with pytest.raises(SourceConfigError):
            sources.load(_write_config(tmp_path, config), tmp_path / "out",
                         fetcher=fetcher, schema_path=SCHEMA)
        assert fetcher.calls == []


class TestCli:
    def test_errors_exit_nonzero_with_kind(self, tmp_path, capsys):
        config = _config()
        config["sources"][0]["url"] = "file:///etc"
        path = _write_config(tmp_path, config)
        (tmp_path / "_schema").mkdir()
        (tmp_path / "_schema" / "resolver.schema.json").write_text(SCHEMA.read_text())
        assert sources.main(["validate", "--config", str(path)]) == 2
        err = capsys.readouterr().err
        assert "ERROR [config]" in err
        assert "not an unresolved result" in err

    def test_validate_ok(self, capsys):
        assert sources.main(["validate", "--config",
                             str(ROOT / "config" / "resolver.yaml")]) == 0
        assert "is valid" in capsys.readouterr().out


# --- release selection -------------------------------------------------------

RELEASE_SPEC = {"directory": "architecture", "prefix": "rhoai-",
                "pointer": "early-access"}


def _release_repo(path, releases, pointer=None):
    """An architecture repository with one directory per release and an
    optional `architecture/early-access` symlink to one of them."""
    files = {f"architecture/{r}/component-map.json":
             json.dumps({"components": {"odh-dashboard": {
                 "repo_org": "opendatahub-io", "repo_name": "odh-dashboard"}}})
             for r in releases}
    files.update({f"architecture/{r}/PLATFORM.md": f"{r}\n" for r in releases})
    repo = _make_repo(path, files)
    if pointer is not None:
        (repo / "architecture/early-access").symlink_to(pointer)
        _git(repo, "add", "-A")
        _git(repo, "commit", "--quiet", "-m", "pointer")
    _git(repo, "branch", "-M", "main")
    return repo


def _head(repo):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True,
                          capture_output=True, text=True).stdout.strip()


def _release_config(**release):
    config = _config()
    config["sources"][0]["paths"] = ["architecture/{release}/"]
    config["sources"][0]["release"] = {**RELEASE_SPEC, **release}
    config["repository_data"]["path"] = "architecture/{release}/component-map.json"
    return config


class TestNewestRelease:
    @pytest.mark.parametrize("names,expected", [
        (["rhoai-3.9", "rhoai-3.10"], "rhoai-3.10"),
        (["rhoai-3.6-ea.2", "rhoai-3.6-ea.10"], "rhoai-3.6-ea.10"),
        # strat-creator's suffix convention: a suffixed name sorts after the
        # bare version it extends, as the former string sort had it.
        (["rhoai-3.6", "rhoai-3.6-ea.2"], "rhoai-3.6-ea.2"),
        (["rhoai-3.9", "rhoai-3.10", "rhoai-3.10-ea.1", "rhoai-3.7-ea.1",
          "rhoai-2.25"], "rhoai-3.10-ea.1"),
        (["rhoai-2.9", "rhoai-2.10", "rhoai-2.x", "rhoai.next", "odh"],
         "rhoai-2.10"),
    ])
    def test_numeric_order(self, names, expected):
        assert sources.newest_release(names, "rhoai-") == expected

    def test_none_when_nothing_is_numbered(self):
        assert sources.newest_release(["odh", "rhoai.next"], "rhoai-") is None


class TestSelectRelease:
    def test_pointer_wins_over_the_listing(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6", "rhoai-3.7-ea.1",
                                                 "rhoai-3.10"],
                             pointer="rhoai-3.7-ea.1")
        assert sources.select_release(repo, _head(repo), RELEASE_SPEC) == {
            "directory": "architecture", "selected": "rhoai-3.7-ea.1",
            "selected_by": "pointer", "pointer": "early-access"}

    def test_absent_pointer_falls_back_to_newest_with_a_warning(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.9", "rhoai-3.10"])
        release = sources.select_release(repo, _head(repo), RELEASE_SPEC)
        assert release["selected"] == "rhoai-3.10"
        assert release["selected_by"] == "newest"
        assert "early-access" in release["warning"]

    def test_no_pointer_declared_selects_newest_silently(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.9", "rhoai-3.10"],
                             pointer="rhoai-3.9")
        spec = {"directory": "architecture", "prefix": "rhoai-"}
        release = sources.select_release(repo, _head(repo), spec)
        assert release == {"directory": "architecture", "selected": "rhoai-3.10",
                           "selected_by": "newest"}

    def test_explicit_version_wins(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6", "rhoai-3.7-ea.1"],
                             pointer="rhoai-3.7-ea.1")
        release = sources.select_release(repo, _head(repo),
                                         {**RELEASE_SPEC, "version": "rhoai-3.6"})
        assert release == {"directory": "architecture", "selected": "rhoai-3.6",
                           "selected_by": "version"}

    def test_unknown_version_is_config_error(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6"])
        with pytest.raises(SourceConfigError, match="rhoai-9.99"):
            sources.select_release(repo, _head(repo),
                                   {**RELEASE_SPEC, "version": "rhoai-9.99"})

    @pytest.mark.parametrize("target", ["rhoai-4.0", "../architecture/rhoai-3.6",
                                        "rhoai-3.6/PLATFORM.md"])
    def test_pointer_to_no_release_directory_is_config_error(self, tmp_path, target):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6"], pointer=target)
        with pytest.raises(SourceConfigError, match="not a release directory"):
            sources.select_release(repo, _head(repo), RELEASE_SPEC)

    def test_pointer_that_is_a_directory_is_config_error(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6", "early-access"])
        with pytest.raises(SourceConfigError, match="not a pointer"):
            sources.select_release(repo, _head(repo), RELEASE_SPEC)

    def test_pointer_that_is_a_regular_file_is_config_error(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6"])
        (repo / "architecture/early-access").write_text("rhoai-3.6\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "--quiet", "-m", "file at the pointer path")
        with pytest.raises(SourceConfigError, match="regular file, not a pointer"):
            sources.select_release(repo, _head(repo), RELEASE_SPEC)

    def test_pointer_to_a_glob_named_directory_is_config_error(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6", "*"], pointer="*")
        with pytest.raises(SourceConfigError, match="not a release directory"):
            sources.select_release(repo, _head(repo), RELEASE_SPEC)

    def test_no_numbered_release_is_config_error(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["odh"])
        with pytest.raises(SourceConfigError, match="no numbered"):
            sources.select_release(repo, _head(repo), RELEASE_SPEC)

    def test_missing_release_directory_is_config_error(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6"])
        with pytest.raises(SourceConfigError, match="not found"):
            sources.select_release(repo, _head(repo),
                                   {**RELEASE_SPEC, "directory": "docs"})


class TestReleaseConfig:
    def test_release_config_is_valid(self):
        sources.validate_config(_release_config(), SCHEMA)
        sources.validate_config(_release_config(version="rhoai-3.6"), SCHEMA)

    def test_release_token_needs_a_release(self):
        config = _release_config()
        del config["sources"][0]["release"]
        with pytest.raises(SourceConfigError, match="declares no release"):
            sources.validate_config(config, SCHEMA)

    def test_release_needs_a_release_token(self):
        config = _release_config()
        config["sources"][0]["paths"] = ["architecture/v1/"]
        config["repository_data"]["path"] = "architecture/v1/component-map.json"
        with pytest.raises(SourceConfigError, match="none of its paths"):
            sources.validate_config(config, SCHEMA)

    def test_release_token_is_a_whole_segment(self):
        config = _release_config()
        config["sources"][0]["paths"] = ["architecture/{release}-docs/"]
        with pytest.raises(SourceConfigError, match="whole path segment"):
            sources.validate_config(config, SCHEMA)

    def test_repository_data_token_needs_its_source_release(self):
        config = _release_config()
        config["sources"].append({"id": "other", "url": ARCH_URL, "ref": "main",
                                  "paths": ["architecture/"], "role": "inventory"})
        config["repository_data"]["source"] = "other"
        with pytest.raises(SourceConfigError, match="declares no release"):
            sources.validate_config(config, SCHEMA)

    @pytest.mark.parametrize("release", [
        {"directory": "architecture"},
        {"directory": "architecture", "prefix": "rhoai-", "version": "../x"},
        {"directory": "architecture", "prefix": "rhoai-", "pointer": "a/b"},
        {"directory": "architecture", "prefix": "rhoai-", "extra": True},
    ])
    def test_malformed_release_is_invalid(self, release):
        config = _release_config()
        config["sources"][0]["release"] = release
        with pytest.raises(SourceConfigError):
            sources.validate_config(config, SCHEMA)

    def test_permissive_override_still_checks_the_release(self, tmp_path):
        permissive = tmp_path / "schema.json"
        permissive.write_text("{}")
        config = _release_config()
        config["sources"][0]["release"] = {"directory": "architecture",
                                           "prefix": "rhoai-", "version": "a/b"}
        with pytest.raises(SourceConfigError, match="single directory name"):
            sources.validate_config(config, permissive)

    def test_shipped_config_selects_by_pointer_without_a_pin(self):
        config, _ = sources.read_config(ROOT / "config" / "resolver.yaml")
        [arch] = [s for s in config["sources"] if s["role"] == "architecture"]
        assert arch["release"] == RELEASE_SPEC
        assert "architecture/{release}/" in arch["paths"]
        assert config["repository_data"]["path"] == \
            "architecture/{release}/component-map.json"


class TestLoadRelease:
    def test_manifest_records_the_selected_release(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6", "rhoai-3.7-ea.1"],
                             pointer="rhoai-3.7-ea.1")
        fetcher = _local_fetcher({ARCH_URL: repo})
        out = tmp_path / "out"
        manifest = sources.load(_write_config(tmp_path, _release_config()), out,
                                fetcher=fetcher, schema_path=SCHEMA)
        [source] = manifest["sources"]
        assert source["release"] == {
            "directory": "architecture", "selected": "rhoai-3.7-ea.1",
            "selected_by": "pointer", "pointer": "early-access"}
        assert source["paths"] == ["architecture/rhoai-3.7-ea.1"]
        assert manifest["repository_data"]["path"] == \
            "architecture/rhoai-3.7-ea.1/component-map.json"
        assert manifest["warnings"] == []
        assert (out / "architecture/architecture/rhoai-3.7-ea.1/PLATFORM.md").exists()
        assert not (out / "architecture/architecture/rhoai-3.6").exists()
        assert fetcher.calls == [(ARCH_URL, "main", ["architecture/{release}"],
                                  RELEASE_SPEC)]
        assert sources.report_lines(manifest) == [
            ("architecture: release architecture/rhoai-3.7-ea.1 "
             "(pointer 'early-access')")]

    def test_moving_the_pointer_moves_the_release(self, tmp_path):
        """A release bump is one upstream commit: no config edit here."""
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6", "rhoai-3.7-ea.1"],
                             pointer="rhoai-3.6")
        fetcher = _local_fetcher({ARCH_URL: repo})
        config = _write_config(tmp_path, _release_config())
        first = sources.load(config, tmp_path / "a", fetcher=fetcher,
                             schema_path=SCHEMA)
        (repo / "architecture/early-access").unlink()
        (repo / "architecture/early-access").symlink_to("rhoai-3.7-ea.1")
        _git(repo, "commit", "--quiet", "-am", "move pointer")
        second = sources.load(config, tmp_path / "b", fetcher=fetcher,
                              schema_path=SCHEMA)
        assert first["sources"][0]["release"]["selected"] == "rhoai-3.6"
        assert second["sources"][0]["release"]["selected"] == "rhoai-3.7-ea.1"

    def test_explicit_version_is_recorded(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6", "rhoai-3.7-ea.1"],
                             pointer="rhoai-3.7-ea.1")
        manifest = sources.load(
            _write_config(tmp_path, _release_config(version="rhoai-3.6")),
            tmp_path / "out", fetcher=_local_fetcher({ARCH_URL: repo}),
            schema_path=SCHEMA)
        assert manifest["sources"][0]["release"]["selected_by"] == "version"
        assert manifest["repository_data"]["path"] == \
            "architecture/rhoai-3.6/component-map.json"

    def test_unknown_version_writes_no_snapshot(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6"])
        out = tmp_path / "out"
        with pytest.raises(SourceConfigError, match="rhoai-9.99"):
            sources.load(_write_config(tmp_path, _release_config(version="rhoai-9.99")),
                         out, fetcher=_local_fetcher({ARCH_URL: repo}),
                         schema_path=SCHEMA)
        assert not (out / "manifest.json").exists()
        assert not (out / "architecture").exists()

    def test_absent_pointer_is_a_manifest_warning(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.9", "rhoai-3.10"])
        manifest = sources.load(_write_config(tmp_path, _release_config()),
                                tmp_path / "out",
                                fetcher=_local_fetcher({ARCH_URL: repo}),
                                schema_path=SCHEMA)
        assert manifest["sources"][0]["release"]["selected"] == "rhoai-3.10"
        [warning] = manifest["warnings"]
        assert "early-access" in warning and "rhoai-3.10" in warning

    def test_fetch_remote_checks_out_the_selected_release(self, tmp_path,
                                                          monkeypatch):
        """The real fetcher selects the same release before its sparse
        checkout, so only that release is materialised."""
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6", "rhoai-3.7-ea.1"],
                             pointer="rhoai-3.7-ea.1")
        real_git = sources._git

        def local_git(args, cwd=None, input_bytes=None):
            # The loader forbids local-file remotes; this test serves one.
            return real_git(["-c", "protocol.file.allow=always", *args],
                            cwd=cwd, input_bytes=input_bytes)

        monkeypatch.setattr(sources, "_git", local_git)
        git_dir, sha = sources.fetch_remote(
            repo.as_uri(), "main", ["architecture/{release}"],
            tmp_path / "work", release=RELEASE_SPEC)
        assert sha == _head(repo)
        assert (git_dir / "architecture/rhoai-3.7-ea.1/PLATFORM.md").is_file()
        assert not (git_dir / "architecture/rhoai-3.6").exists()


class TestHintCheckAtLoad:
    def _load(self, tmp_path, mapping_text):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7-ea.1"],
                             pointer="rhoai-3.7-ea.1")
        consumer = _make_repo(tmp_path / "consumer",
                              {"config/mapping.yaml": mapping_text})
        config = _release_config()
        config["sources"].append({"id": "mapping", "url": "self", "ref": "HEAD",
                                  "paths": ["config/mapping.yaml"],
                                  "role": "mapping"})
        return sources.load(_write_config(tmp_path, config), tmp_path / "out",
                            repo_root=consumer,
                            fetcher=_local_fetcher({ARCH_URL: repo}),
                            schema_path=SCHEMA)

    def test_stale_key_is_reported_and_the_load_succeeds(self, tmp_path):
        manifest = self._load(tmp_path, yaml.safe_dump({"components": {
            "AI Core Dashboard": ["odh-dashboard", "gone-repo"],
            "Retired": ["also-gone"]}}))
        assert manifest["dropped_hint_keys"] == ["also-gone", "gone-repo"]
        [warning] = manifest["warnings"]
        assert "also-gone, gone-repo" in warning
        assert "rhoai-3.7-ea.1/component-map.json" in warning
        assert "warning: " + warning in sources.report_lines(manifest)

    def test_current_mapping_has_no_warning(self, tmp_path):
        manifest = self._load(tmp_path, yaml.safe_dump({"components": {
            "AI Core Dashboard": ["odh-dashboard"]}}))
        assert manifest["dropped_hint_keys"] == []
        assert manifest["warnings"] == []

    def test_unreadable_mapping_is_a_warning_not_a_load_failure(self, tmp_path):
        """A malformed mapping still fails at the first Phase 1 lookup;
        the load only notes it could not check the keys."""
        manifest = self._load(tmp_path, "committed: true\n")
        assert "dropped_hint_keys" not in manifest
        [warning] = manifest["warnings"]
        assert "not checked" in warning


class TestReleaseCli:
    def test_prints_the_selected_release(self, tmp_path, capsys):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.6", "rhoai-3.7-ea.1"],
                             pointer="rhoai-3.7-ea.1")
        assert sources.main(["release", "--git-dir", str(repo),
                             "--directory", "architecture", "--prefix", "rhoai-",
                             "--pointer", "early-access"]) == 0
        captured = capsys.readouterr()
        assert captured.out == "rhoai-3.7-ea.1\n"
        assert "pointer 'early-access'" in captured.err

    def test_missing_checkout_exits_two(self, tmp_path, capsys):
        assert sources.main(["release", "--git-dir", str(tmp_path / "none"),
                             "--directory", "architecture",
                             "--prefix", "rhoai-"]) == 2
        assert "is not a checkout" in capsys.readouterr().err
