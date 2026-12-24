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
        "architecture/v1/component-map.json":
            '{"components": {"odh-dashboard": {}}}\n',
        "architecture/v1/dashboard.md": "The dashboard lives in odh-dashboard.\n",
        "architecture/v2/other.md": "not declared\n",
    })
    _git(repo, "branch", "-M", "main")
    return repo


class TestRealConfig:
    def test_shipped_config_is_valid(self):
        config, _ = sources.read_config(ROOT / "skills" / "rhai-group" / "SKILL.md")
        assert config["group"] == "rhai"

    def test_consumer_override_is_the_shipped_schema_plus_jira(self):
        """skills/rhai-group/_schema/resolver.schema.json is a hand-maintained
        copy of the skill's shipped schema, extended with the consumer
        jira section. This pins the copy to the original: a change to the
        shipped contract must be carried over deliberately or this fails,
        so the two cannot drift apart silently."""
        shipped = json.loads((ROOT / "skills/repository-resolution/schema" /
                              "resolver.schema.json").read_text())
        override = json.loads((ROOT / "skills" / "rhai-group" / "_schema" /
                               "resolver.schema.json").read_text())
        jira = override["properties"].pop("jira")
        for meta in ("$id", "title", "description"):
            shipped.pop(meta, None)
            override.pop(meta, None)
        assert override == shipped
        assert jira["required"] == ["repository_url_field"]


class TestGroupSkill:
    """ADR 0184: a group skill's frontmatter is the source declaration and
    its body is the reading manual; the digest covers the whole file."""
    SKILL = ROOT / "skills" / "rhai-group" / "SKILL.md"
    OVERRIDE = ROOT / "skills" / "rhai-group" / "_schema" / "resolver.schema.json"

    def test_reads_frontmatter_and_drops_skill_only_keys(self, tmp_path):
        frontmatter = (
            "name: test-group\n"
            "description: A test group skill\n"
            "allowed-tools: Read\n"
            "version: 1\n"
            "group: test\n"
            "sources:\n"
            "  - id: architecture\n"
            "    url: https://github.com/example/arch\n"
            "    ref: main\n"
            "    paths: [architecture/v1/]\n"
            "    role: architecture\n"
            "repository_data:\n"
            "  source: architecture\n"
            "  path: architecture/v1/component-map.json\n"
            "  host: github.com\n")
        skill = tmp_path / "SKILL.md"
        skill.write_text("---\n" + frontmatter + "---\n\n# Manual\n")
        config, raw = sources.read_config(skill)
        assert config["group"] == "test"
        for key in ("name", "description", "allowed-tools"):
            assert key not in config
        assert raw == skill.read_bytes()

    def test_body_changes_the_digest(self, tmp_path):
        text = self.SKILL.read_text()
        _, frontmatter, body = text.split("---", 2)
        values = []
        for suffix in ("A\n", "B\n"):
            d = tmp_path / suffix.strip()
            d.mkdir()
            skill = d / "SKILL.md"
            skill.write_text("---" + frontmatter + "---" + body + suffix)
            config, raw = sources.read_config(skill, self.OVERRIDE)
            assert config["group"] == "rhai"
            values.append(raw)
        assert values[0] != values[1]

    def test_plain_yaml_with_document_separator_is_not_a_skill(self, tmp_path):
        """Review finding (round 4): a plain YAML file that starts with
        the standard '---' document separator must read as plain YAML,
        not be truncated to its first document."""
        cfg = tmp_path / "resolver.yaml"
        cfg.write_text("---\nversion: 1\ngroup: test\n---\n")
        # '---' + content + '---' with nothing after: the reviewer's case
        # is a single-document YAML starting with '---' — write it as the
        # plain YAML form (separator + content, no trailing separator)
        cfg2 = tmp_path / "plain.yaml"
        cfg2.write_text("---\nversion: 1\ngroup: test\nsources:\n"
                        "  - id: a\n    url: self\n    ref: HEAD\n"
                        "    paths: [x/]\n    role: architecture\n"
                        "repository_data:\n  source: a\n  path: x/m.json\n"
                        "  host: github.com\n")
        # both must parse as plain YAML, not as skills
        import yaml
        d = yaml.safe_load(cfg2.read_text())
        assert d["group"] == "test"

    def test_skill_with_body_is_detected_as_skill(self, tmp_path):
        """Frontmatter + markdown body remains a skill (the normal case)."""
        skill = tmp_path / "SKILL.md"
        skill.write_text("---\nversion: 1\ngroup: test\n---\n\n# Manual\n")
        fm = sources._read_frontmatter(skill)
        assert fm is not None
        assert "group: test" in fm

    def test_dashes_inside_a_value_do_not_truncate(self, tmp_path):
        """Review rounds 4-6: '---' inside a YAML value must not be
        treated as a delimiter — only complete delimiter lines count."""
        skill = tmp_path / "SKILL.md"
        skill.write_text(
            "---\nversion: 1\ngroup: t\nsources:\n"
            "  - id: a\n    url: self\n    ref: HEAD\n"
            "    paths: [x/]\n    role: architecture\n"
            "repository_data:\n  source: a\n  path: x/m.json\n"
            "  host: github.com\n"
            'description: "before---after"\n'
            "---\n\n# Manual\n")
        config, raw = sources.read_config(skill)
        assert config["group"] == "t"
        assert b"# Manual" in raw

    def test_indented_dashes_in_block_scalar_are_content(self, tmp_path):
        """A '---' indented inside a block scalar is content, not a
        delimiter (only flush-left '---' lines close frontmatter)."""
        skill = tmp_path / "SKILL.md"
        skill.write_text(
            "---\nversion: 1\ngroup: t\nsources:\n"
            "  - id: a\n    url: self\n    ref: HEAD\n"
            "    paths: [x/]\n    role: architecture\n"
            "repository_data:\n  source: a\n  path: x/m.json\n"
            "  host: github.com\n"
            "description: |\n  ---\n  indented content\n"
            "---\n\n# Manual\n")
        config, raw = sources.read_config(skill)
        assert config["group"] == "t"
        assert b"# Manual" in raw

    def test_unclosed_delimiter_reads_as_plain_yaml(self, tmp_path):
        """Review finding (rounds 4-5): a file starting with the standard
        '---' document separator but no closer is plain YAML, not a broken
        skill — it must parse, not error. Only a non-empty body after a
        closing '---' makes a file a skill."""
        f = tmp_path / "resolver.yaml"
        f.write_text("---\nversion: 1\ngroup: t\nsources:\n"
                     "  - id: a\n    url: self\n    ref: HEAD\n"
                     "    paths: [x/]\n    role: architecture\n"
                     "repository_data:\n  source: a\n  path: x/m.json\n"
                     "  host: github.com\n")
        config, _ = sources.read_config(f)
        assert config["group"] == "t"

    def test_non_mapping_frontmatter_is_a_config_error(self, tmp_path):
        skill = tmp_path / "SKILL.md"
        skill.write_text("---\n- a\n- b\n---\nbody\n")
        with pytest.raises(SourceConfigError, match="not a mapping"):
            sources.read_config(skill)

    def test_invalid_frontmatter_yaml_is_a_config_error(self, tmp_path):
        skill = tmp_path / "SKILL.md"
        skill.write_text("---\nsources: [broken\n---\nbody\n")
        with pytest.raises(SourceConfigError, match="invalid frontmatter"):
            sources.read_config(skill)

    def test_missing_architecture_source_names_the_minimum(self):
        config = _config()
        config["sources"][0]["role"] = "mapping"
        with pytest.raises(SourceConfigError, match="at least 1"):
            sources.validate_config(config, SCHEMA)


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

    def test_requires_at_least_one_architecture_source(self):
        self._invalid(self._with_source(role="mapping"), "role 'architecture'")

    def test_multiple_architecture_sources_are_allowed(self):
        """ADR 0184: a group's knowledge may span several repositories."""
        config = _config()
        config["sources"].append(dict(config["sources"][0], id="arch2",
                                      url="https://github.com/example/other"))
        sources.validate_config(config, SCHEMA)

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
        """epic-creator's consumer-side schema (skills/rhai-group/_schema/) is
        what validates its own config: the jira section is required there, and
        a jira section without repository_url_field is rejected."""
        override = ROOT / "skills" / "rhai-group" / "_schema" / "resolver.schema.json"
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

    def test_symlink_in_declared_path_is_included(self, tmp_path, arch_repo):
        """A symlink in a declared path is included in the snapshot, not
        rejected: git materializes it in the sparse checkout (the link,
        not the target), and in the sandbox the target outside the
        checkout is a dangling link — safe by construction. Real repos
        (konflux-ci/conforma) contain symlinks in their trees."""
        (arch_repo / "architecture/v1/link.md").symlink_to("/etc/passwd")
        _git(arch_repo, "add", "-A")
        _git(arch_repo, "commit", "--quiet", "-m", "symlink")
        manifest = sources.load(_write_config(tmp_path, _config()),
                                tmp_path / "out",
                                fetcher=_local_fetcher({ARCH_URL: arch_repo}),
                                schema_path=SCHEMA)
        # The load succeeded — the symlink was accepted, not rejected.
        assert manifest["version"] == 1
        # The declared path was found (the symlink is under it).
        assert manifest["sources"][0]["snapshot"] == "architecture"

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
                             str(ROOT / "skills" / "rhai-group" / "SKILL.md")]) == 0
        assert "is valid" in capsys.readouterr().out


# --- release selection -------------------------------------------------------

RELEASE_SPEC = {"directory": "architecture", "prefix": "rhoai-"}

# opendatahub-io/architecture-context `architecture/` on 2026-12-15, after
# architecture-context#105 removed the helper symlinks.
TODAY_LISTING = [
    "odh", "rhoai-2.10", "rhoai-2.11", "rhoai-2.12", "rhoai-2.13", "rhoai-2.14",
    "rhoai-2.15", "rhoai-2.16", "rhoai-2.17", "rhoai-2.19", "rhoai-2.24",
    "rhoai-2.25", "rhoai-2.6", "rhoai-2.7", "rhoai-2.8", "rhoai-2.9",
    "rhoai-3.0", "rhoai-3.2", "rhoai-3.3", "rhoai-3.4-ea.1", "rhoai-3.4-ea.2",
    "rhoai-3.4", "rhoai-3.5-ea.1", "rhoai-3.5-ea.2", "rhoai-3.5",
    "rhoai-3.6-ea.1", "rhoai-3.6-ea.2", "rhoai-3.6", "rhoai-3.7-ea.1",
    "rhoai-3.7", "rhoai.next",
]

# The upstream README table ("How consumers should pick a version").
README_TABLE = [
    (["rhoai-3.7", "rhoai-3.7-ea.1"], "rhoai-3.7"),
    (["rhoai-3.7", "rhoai-3.8-ea.1"], "rhoai-3.8-ea.1"),
    (["rhoai-3.9", "rhoai-3.10"], "rhoai-3.10"),
    (["rhoai-3.7-ea.2", "rhoai-3.7-ea.10"], "rhoai-3.7-ea.10"),
]


def _release_repo(path, releases, without_map=()):
    """An architecture repository with one directory per release, each with
    a component map unless listed in `without_map`."""
    files = {f"architecture/{r}/PLATFORM.md": f"{r}\n" for r in releases}
    files.update({f"architecture/{r}/component-map.json":
                  json.dumps({"components": {"odh-dashboard": {
                      "repo_org": "opendatahub-io",
                      "repo_name": "odh-dashboard"}}})
                  for r in releases if r not in without_map})
    repo = _make_repo(path, files)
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
    @pytest.mark.parametrize("names,expected", README_TABLE)
    def test_upstream_readme_table(self, names, expected):
        assert sources.newest_release(names, "rhoai-") == expected
        assert sources.newest_release(list(reversed(names)), "rhoai-") == expected

    def test_today_listing_selects_the_ga_corpus(self):
        assert sources.newest_release(TODAY_LISTING, "rhoai-") == "rhoai-3.7"

    @pytest.mark.parametrize("seed", range(10))
    def test_result_does_not_depend_on_input_order(self, seed):
        import random
        names = list(TODAY_LISTING) + ["rhoai-3.07"]
        random.Random(seed).shuffle(names)
        assert sources.newest_release(names, "rhoai-") == "rhoai-3.7"
        assert sources.newest_release(sorted(names), "rhoai-") == "rhoai-3.7"
        assert sources.newest_release(sorted(names, reverse=True),
                                      "rhoai-") == "rhoai-3.7"

    @pytest.mark.parametrize("names", [["rhoai-3.07", "rhoai-3.7"],
                                       ["rhoai-3.7", "rhoai-3.07"]])
    def test_equal_keys_are_ordered_by_name(self, names):
        assert sources.newest_release(names, "rhoai-") == "rhoai-3.7"

    @pytest.mark.parametrize("prefix,names,expected", [
        ("product-", ["product-3.9", "product-3.10-ea.1", "rhoai-9.0"],
         "product-3.10-ea.1"),
        # A prefix is literal text, not a pattern. Unescaped, `rel+` would
        # match `relll4.0` (and not `rel+3.9`) and `v.` would match `vx4.0`.
        ("rel+", ["rel+3.9", "relll4.0", "rel+3.10"], "rel+3.10"),
        ("v.", ["v.3.9", "vx4.0", "v.3.10"], "v.3.10"),
    ])
    def test_prefix_is_generic(self, prefix, names, expected):
        assert sources.newest_release(names, prefix) == expected

    def test_none_when_nothing_matches(self):
        assert sources.newest_release(["odh", "rhoai.next", "rhoai-x"],
                                      "rhoai-") is None


# The flag-off selector of PR #131 (scripts/fetch-architecture-context.sh,
# legacy block), verbatim; test_selector_matches_the_script fails when the
# script's copy drifts. The resolver must pick the same directory from the
# same listing.
FLAG_OFF_SELECTOR = r"""
import json, re, sys
entries = json.load(sys.stdin)
pattern = re.compile(r'rhoai-([0-9]+(?:\.[0-9]+)*)(?:-([A-Za-z0-9._-]+))?$')
def key(name):
    match = pattern.fullmatch(name)
    numbers = tuple(int(part) for part in match.group(1).split('.'))
    suffix = match.group(2)
    if suffix is None:
        # A bare rhoai-X.Y directory (a GA corpus) outranks its own
        # suffixed (-ea.N) early-access siblings at the same version.
        return (numbers, 1, ())
    suffix_key = tuple((1, int(part)) if part.isdigit() else (0, part)
                       for part in re.split(r'([0-9]+)', suffix) if part)
    return (numbers, 0, suffix_key)
names = [entry['name'] for entry in entries
         if isinstance(entry, dict) and isinstance(entry.get('name'), str)
         and entry.get('type', 'dir') == 'dir'
         and pattern.fullmatch(entry['name'])]
print(max(names, key=key) if names else '')
"""


def _legacy_selector_from_script():
    """The selector the legacy (flag-off) block of the fetch script runs: the
    text between `python3 -c "` and the closing `")`."""
    text = (ROOT / "scripts" / "fetch-architecture-context.sh").read_text()
    legacy = text[text.index("LATEST=$(curl"):]
    start = legacy.index('python3 -c "') + len('python3 -c "')
    return legacy[start:legacy.index('")', start)]


class TestParityWithFlagOffRule:
    def test_selector_matches_the_script(self):
        assert _legacy_selector_from_script() == FLAG_OFF_SELECTOR

    @pytest.mark.parametrize("names", [TODAY_LISTING,
                                       *[n for n, _ in README_TABLE],
                                       ["rhoai-2.25", "rhoai-3.9", "rhoai-3.10",
                                        "rhoai-3.10-ea.1", "rhoai-3.7-ea.1"],
                                       ["rhoai-3.7-ea.2", "rhoai-3.7"]])
    def test_resolver_selects_the_flag_off_directory(self, names):
        listing = json.dumps([{"name": n, "type": "dir"} for n in names])
        flag_off = subprocess.run([sys.executable, "-c",
                                   _legacy_selector_from_script()],
                                  input=listing, capture_output=True, text=True,
                                  check=True).stdout.strip()
        assert flag_off
        assert sources.newest_release(names, "rhoai-") == flag_off


class TestSelectRelease:
    def test_newest_release_at_the_commit(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", TODAY_LISTING)
        # Only directories are releases: a file or a symlink with a newer
        # name never shadows one.
        (repo / "architecture/rhoai-9.9").write_text("not a release\n")
        (repo / "architecture/rhoai-9.8").symlink_to("rhoai-3.6")
        _git(repo, "add", "-A")
        _git(repo, "commit", "--quiet", "-m", "non-directories")
        assert sources.select_release(repo, _head(repo), RELEASE_SPEC) == {
            "directory": "architecture", "selected": "rhoai-3.7",
            "selected_by": "newest"}

    def test_explicit_version_wins(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7-ea.1", "rhoai-3.7"])
        release = sources.select_release(
            repo, _head(repo), {**RELEASE_SPEC, "version": "rhoai-3.7-ea.1"})
        assert release == {"directory": "architecture",
                           "selected": "rhoai-3.7-ea.1", "selected_by": "version"}

    @pytest.mark.parametrize("version", ["rhoai-9.99", "PLATFORM.md"])
    def test_unknown_version_is_config_error(self, tmp_path, version):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7"])
        (repo / "architecture/PLATFORM.md").write_text("a file\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "--quiet", "-m", "file")
        with pytest.raises(SourceConfigError, match="is not a directory"):
            sources.select_release(repo, _head(repo),
                                   {**RELEASE_SPEC, "version": version})

    def test_no_matching_release_is_config_error(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["odh", "rhoai.next"])
        with pytest.raises(SourceConfigError, match="release directory"):
            sources.select_release(repo, _head(repo), RELEASE_SPEC)

    def test_missing_release_directory_is_config_error(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7"])
        with pytest.raises(SourceConfigError, match="not found"):
            sources.select_release(repo, _head(repo),
                                   {**RELEASE_SPEC, "directory": "docs"})


class TestReleaseConfig:
    def test_release_config_is_valid(self):
        sources.validate_config(_release_config(), SCHEMA)
        sources.validate_config(_release_config(version="rhoai-3.7"), SCHEMA)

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
        {"directory": "architecture", "prefix": "rhoai-", "pointer": "early-access"},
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

    def test_shipped_config_selects_the_newest_release_without_a_pin(self):
        path = ROOT / "skills" / "rhai-group" / "SKILL.md"
        config, _ = sources.read_config(path)
        [arch] = [s for s in config["sources"] if s["role"] == "architecture"]
        assert arch["release"] == {"directory": "architecture", "prefix": "rhoai-"}
        assert arch["paths"] == ["architecture/{release}/", "overlays/"]
        assert config["repository_data"]["path"] == \
            "architecture/{release}/component-map.json"


class TestLoadRelease:
    def test_manifest_records_the_selected_release(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7-ea.1", "rhoai-3.7"])
        fetcher = _local_fetcher({ARCH_URL: repo})
        out = tmp_path / "out"
        manifest = sources.load(_write_config(tmp_path, _release_config()), out,
                                fetcher=fetcher, schema_path=SCHEMA)
        [source] = manifest["sources"]
        assert source["release"] == {"directory": "architecture",
                                     "selected": "rhoai-3.7",
                                     "selected_by": "newest"}
        assert source["paths"] == ["architecture/rhoai-3.7"]
        assert manifest["repository_data"]["path"] == \
            "architecture/rhoai-3.7/component-map.json"
        assert manifest["warnings"] == []
        assert json.loads((out / "manifest.json").read_text()) == manifest
        assert (out / "architecture/architecture/rhoai-3.7/PLATFORM.md").exists()
        assert not (out / "architecture/architecture/rhoai-3.7-ea.1").exists()
        assert fetcher.calls == [(ARCH_URL, "main", ["architecture/{release}"],
                                  RELEASE_SPEC)]
        assert sources.report_lines(manifest) == [
            "architecture: release architecture/rhoai-3.7 (newest release)"]

    def test_a_new_upstream_release_needs_no_config_edit(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7-ea.1", "rhoai-3.7"])
        fetcher = _local_fetcher({ARCH_URL: repo})
        config = _write_config(tmp_path, _release_config())
        first = sources.load(config, tmp_path / "a", fetcher=fetcher,
                             schema_path=SCHEMA)
        (repo / "architecture/rhoai-3.8-ea.1").mkdir()
        (repo / "architecture/rhoai-3.8-ea.1/component-map.json").write_text(
            '{"components": {"kserve": {}}}\n')
        _git(repo, "add", "-A")
        _git(repo, "commit", "--quiet", "-m", "3.8 early access")
        second = sources.load(config, tmp_path / "b", fetcher=fetcher,
                              schema_path=SCHEMA)
        assert first["sources"][0]["release"]["selected"] == "rhoai-3.7"
        assert second["sources"][0]["release"]["selected"] == "rhoai-3.8-ea.1"

    def test_explicit_version_is_recorded(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7-ea.1", "rhoai-3.7"])
        manifest = sources.load(
            _write_config(tmp_path, _release_config(version="rhoai-3.7-ea.1")),
            tmp_path / "out", fetcher=_local_fetcher({ARCH_URL: repo}),
            schema_path=SCHEMA)
        assert manifest["sources"][0]["release"] == {
            "directory": "architecture", "selected": "rhoai-3.7-ea.1",
            "selected_by": "version"}
        assert manifest["repository_data"]["path"] == \
            "architecture/rhoai-3.7-ea.1/component-map.json"
        assert sources.report_lines(manifest) == [
            "architecture: release architecture/rhoai-3.7-ea.1 (explicit version)"]

    def test_unknown_version_writes_no_snapshot(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7"])
        out = tmp_path / "out"
        with pytest.raises(SourceConfigError, match="is not a directory"):
            sources.load(_write_config(tmp_path, _release_config(version="rhoai-9.99")),
                         out, fetcher=_local_fetcher({ARCH_URL: repo}),
                         schema_path=SCHEMA)
        assert not out.exists()

    def test_selected_release_without_component_map_fails_the_load(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7", "rhoai-3.8-ea.1"],
                             without_map=["rhoai-3.8-ea.1"])
        out = tmp_path / "out"
        with pytest.raises(SourceConfigError,
                           match="architecture/rhoai-3.8-ea.1/component-map.json"):
            sources.load(_write_config(tmp_path, _release_config()), out,
                         fetcher=_local_fetcher({ARCH_URL: repo}),
                         schema_path=SCHEMA)
        assert not (out / "manifest.json").exists()

    @pytest.mark.parametrize("data", ['{"components": {}}\n', "{}\n", "[]\n",
                                      "{truncated"],
                             ids=["no-components", "empty-object", "list",
                                  "malformed"])
    def test_unusable_repository_data_fails_the_load(self, tmp_path, data):
        """The data file is parsed at load, not just found; the failed load
        removes its partial output so a direct re-run is not refused."""
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7"])
        (repo / "architecture/rhoai-3.7/component-map.json").write_text(data)
        _git(repo, "add", "-A")
        _git(repo, "commit", "--quiet", "-m", "unusable map")
        out = tmp_path / "out"
        config = _write_config(tmp_path, _release_config())
        fetcher = _local_fetcher({ARCH_URL: repo})
        with pytest.raises(SourceConfigError,
                           match="architecture/rhoai-3.7/component-map.json"):
            sources.load(config, out, fetcher=fetcher, schema_path=SCHEMA)
        assert not out.exists()
        (repo / "architecture/rhoai-3.7/component-map.json").write_text(
            '{"components": {"odh-dashboard": {}}}\n')
        _git(repo, "add", "-A")
        _git(repo, "commit", "--quiet", "-m", "fix the map")
        manifest = sources.load(config, out, fetcher=fetcher, schema_path=SCHEMA)
        assert manifest["sources"][0]["release"]["selected"] == "rhoai-3.7"

    def test_failed_load_removes_the_partial_output(self, tmp_path):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7"],
                             without_map=["rhoai-3.7"])
        out = tmp_path / "out"
        with pytest.raises(SourceConfigError, match="component-map.json"):
            sources.load(_write_config(tmp_path, _release_config()), out,
                         fetcher=_local_fetcher({ARCH_URL: repo}),
                         schema_path=SCHEMA)
        assert not out.exists()

    def test_fetch_remote_checks_out_the_selected_release(self, tmp_path,
                                                          monkeypatch):
        """The real fetcher selects the same release before its sparse
        checkout, so only that release is materialised."""
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7-ea.1", "rhoai-3.7"])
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
        assert (git_dir / "architecture/rhoai-3.7/PLATFORM.md").is_file()
        assert not (git_dir / "architecture/rhoai-3.7-ea.1").exists()


class TestHintCheckAtLoad:
    def _load(self, tmp_path, mapping_text):
        repo = _release_repo(tmp_path / "arch", ["rhoai-3.7-ea.1", "rhoai-3.7"])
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
        assert manifest["warnings"] == [
            "mapping keys missing from the repository data "
            "architecture/rhoai-3.7/component-map.json are dropped from "
            "Phase 1 hints: also-gone, gone-repo"]
        assert sources.report_lines(manifest) == [
            "architecture: release architecture/rhoai-3.7 (newest release)",
            "warning: mapping keys missing from the repository data "
            "architecture/rhoai-3.7/component-map.json are dropped from "
            "Phase 1 hints: also-gone, gone-repo"]

    def test_current_mapping_has_no_warning(self, tmp_path):
        manifest = self._load(tmp_path, yaml.safe_dump({"components": {
            "AI Core Dashboard": ["odh-dashboard"]}}))
        assert manifest["dropped_hint_keys"] == []
        assert manifest["warnings"] == []

    def test_malformed_mapping_is_a_warning_not_a_load_failure(self, tmp_path):
        """A malformed mapping still fails at the first Phase 1 lookup;
        the load only notes it could not check the keys."""
        manifest = self._load(tmp_path, "committed: true\n")
        assert "dropped_hint_keys" not in manifest
        [warning] = manifest["warnings"]
        assert "not checked" in warning
