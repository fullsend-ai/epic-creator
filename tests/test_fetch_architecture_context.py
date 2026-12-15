#!/usr/bin/env python3
"""Tests for scripts/fetch-architecture-context.sh (legacy path).

The script's legacy path detects the corpus version from the GitHub
directory listing and sparse-clones that version. These tests pin the
selection rules: version components order numerically, a bare rhoai-X.Y
(GA) corpus outranks its own -ea.N siblings at the same version, a newer
early-access corpus outranks an older GA corpus, and non-directory
entries never shadow a corpus. See tracking issue #132.
"""

import os
import stat
import subprocess

REPO_ROOT = os.path.join(os.path.dirname(__file__), "..")
SCRIPT = os.path.join(REPO_ROOT, "scripts", "fetch-architecture-context.sh")


def _shim(fakebin, name, body):
    path = fakebin / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def _curl_shim(fakebin, listing):
    _shim(fakebin, "curl", "printf '%s' '" + listing + "'\n")


def _git_shim(fakebin, body):
    """A git that serves the clone/sparse/pull calls the script makes."""
    _shim(
        fakebin,
        "git",
        'if [ "$1" = "clone" ]; then\n'
        "  for dest; do :; done\n" + body + "  exit 0\n"
        "fi\n"
        'if [ "$2" = "sparse-checkout" ]; then\n'
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = "-C" ]; then\n'
        "  exit 0\n"
        "fi\n"
        "exit 0\n",
    )


def _run(wd, fakebin):
    env = dict(os.environ)
    env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
    env.pop("EPIC_SKIP_BOOTSTRAP", None)
    env.pop("EPIC_CREATOR_REPOSITORY_MODE", None)
    return subprocess.run(
        ["bash", SCRIPT], capture_output=True, text=True, env=env, cwd=str(wd)
    )


def _serve(fakebin, versions, winner):
    """A clone shim that materializes the served corpus directories."""
    lines = [f'mkdir -p "$dest/architecture/{v}" "$dest/.git"\n' for v in versions]
    lines.append(f'echo "# platform" > "$dest/architecture/{winner}/PLATFORM.md"\n')
    _git_shim(fakebin, "".join(lines))


def test_ga_corpus_outranks_its_ea_sibling(tmp_path):
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _curl_shim(
        fakebin,
        '[{"name":"rhoai-3.7","type":"dir"},{"name":"rhoai-3.7-ea.1","type":"dir"}]',
    )
    _serve(fakebin, ["rhoai-3.7", "rhoai-3.7-ea.1"], "rhoai-3.7")

    result = _run(tmp_path, fakebin)

    assert result.returncode == 0, result.stderr
    assert "rhoai-3.7" in result.stdout
    assert "rhoai-3.7-ea.1" not in result.stdout


def test_a_newer_ea_corpus_outranks_an_older_ga(tmp_path):
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _curl_shim(
        fakebin,
        '[{"name":"rhoai-3.7","type":"dir"},{"name":"rhoai-3.8-ea.1","type":"dir"}]',
    )
    _serve(fakebin, ["rhoai-3.7", "rhoai-3.8-ea.1"], "rhoai-3.8-ea.1")

    result = _run(tmp_path, fakebin)

    assert result.returncode == 0, result.stderr
    assert "rhoai-3.8-ea.1" in result.stdout


def test_numeric_version_components_order_numerically(tmp_path):
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _curl_shim(
        fakebin,
        '[{"name":"rhoai-3.9","type":"dir"},{"name":"rhoai-3.10","type":"dir"}]',
    )
    _serve(fakebin, ["rhoai-3.9", "rhoai-3.10"], "rhoai-3.10")

    result = _run(tmp_path, fakebin)

    assert result.returncode == 0, result.stderr
    assert "rhoai-3.10" in result.stdout


def test_numeric_ea_sequence_orders_numerically(tmp_path):
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _curl_shim(
        fakebin,
        '[{"name":"rhoai-3.7-ea.2","type":"dir"},'
        '{"name":"rhoai-3.7-ea.10","type":"dir"}]',
    )
    _serve(fakebin, ["rhoai-3.7-ea.2", "rhoai-3.7-ea.10"], "rhoai-3.7-ea.10")

    result = _run(tmp_path, fakebin)

    assert result.returncode == 0, result.stderr
    assert "rhoai-3.7-ea.10" in result.stdout


def test_non_directory_entries_never_shadow_a_corpus(tmp_path):
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _curl_shim(
        fakebin,
        '[{"name":"rhoai-3.7","type":"file"},{"name":"rhoai-3.7-ea.1","type":"dir"}]',
    )
    _serve(fakebin, ["rhoai-3.7-ea.1"], "rhoai-3.7-ea.1")

    result = _run(tmp_path, fakebin)

    assert result.returncode == 0, result.stderr
    assert "rhoai-3.7-ea.1" in result.stdout


def test_an_empty_listing_fails_loudly(tmp_path):
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _curl_shim(fakebin, "[]")

    result = _run(tmp_path, fakebin)

    assert result.returncode == 1
    assert "Could not detect latest architecture version" in result.stdout
