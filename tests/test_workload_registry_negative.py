"""E5: Registry negative tests — per jctanner 1:10 PM EST on ae21ab2."""

import pathlib
import tempfile

import pytest
import yaml

from scripts.workload import load_registry


def test_rejects_duplicate_workload_id(tmp_path):
    d = tmp_path / "workloads"
    d.mkdir()
    (d / "_schema").mkdir(parents=True)
    # Copy schema from real repo
    src_schema = pathlib.Path(__file__).parents[1] / "workloads" / "_schema" / "workload.schema.json"
    (d / "_schema" / "workload.schema.json").write_text(src_schema.read_text())
    # Two descriptors with same id
    (d / "a.yaml").write_text("id: dup\nproject: RHAISTRAT\nsource:\n  project: RHAISTRAT\n  issue_type: Feature\n  id_pattern: RHAISTRAT-\\\\d+\n  content: combined\n")
    (d / "b.yaml").write_text("id: dup\nproject: RHAISTRAT\nsource:\n  project: RHAISTRAT\n  issue_type: Bug\n  id_pattern: RHAISTRAT-\\\\d+\n  content: combined\n")
    with pytest.raises((ValueError, Exception), match="(?i)duplicate.*id"):
        load_registry(workloads_dir=str(d))


def test_rejects_unknown_schema_version(tmp_path):
    d = tmp_path / "workloads"
    d.mkdir()
    (d / "_schema").mkdir(parents=True)
    src_schema = pathlib.Path(__file__).parents[1] / "workloads" / "_schema" / "workload.schema.json"
    (d / "_schema" / "workload.schema.json").write_text(src_schema.read_text())
    (d / "bad.yaml").write_text("id: bad\nschema_version: 99\nproject: RHAISTRAT\nsource:\n  project: RHAISTRAT\n  issue_type: Feature\n  id_pattern: RHAISTRAT-\\\\d+\n  content: combined\n")
    with pytest.raises((ValueError, Exception)):
        load_registry(workloads_dir=str(d))
