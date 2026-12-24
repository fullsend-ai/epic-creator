#!/usr/bin/env python3
"""Load the declared sources of a repository-resolution configuration.

Usage:
    python3 sources.py validate --config <group-skill>/SKILL.md
    python3 sources.py load --config <group-skill>/SKILL.md --out <dir>

`validate` checks the configuration only; nothing is fetched.

`load` validates the configuration, then for each declared source resolves
`ref` to a commit SHA, selects the source's release directory when it
declares one, snapshots the declared paths at that commit into
`<dir>/<source id>/`, records a content hash, and writes `<dir>/manifest.json`.
The repository data file must exist in its snapshot. Mapping keys missing
from the repository data are recorded in the manifest as warnings and
printed; they never stop the run.

Release selection: a source may declare `release` (the directory holding
one subdirectory per release, the release name prefix, and an optional
`version`). Its paths, and `repository_data.path` when it is the data
source, name the selected release with a whole `{release}` segment. At the
resolved commit the release is the explicit `version` (which must be a
directory there), else the newest `<prefix>X.Y[.Z][-suffix]` directory:
version components compare numerically (`<prefix>3.10` after
`<prefix>3.9`); a bare `<prefix>X.Y` outranks its own suffixed siblings
(`<prefix>3.7` after `<prefix>3.7-ea.1`); among suffixed siblings the
numbers in the suffix compare numerically (`-ea.10` after `-ea.2`). Names
that rank equal are ordered by name, so every host picks the same one.

Loader contract (ADR-0176):
- a source URL is credential-free HTTPS or the literal `self` (the consuming
  repository, pinned to its HEAD); anything else is rejected;
- declared paths are relative, canonical, and stay inside the source root;
- refs are resolved to a commit SHA before any content is read;
- snapshots are read from git objects at that SHA, never from a working tree.

Every failure is a hard error before resolution starts. Errors are labelled
`config` (the declaration is wrong; retrying will not help) or `fetch` (the
source could not be retrieved; a later retry may succeed). The label is for
reporting only — both stop the run.
"""

import argparse
import hashlib
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path

import yaml

MANIFEST_NAME = "manifest.json"
SELF = "self"
SELF_REF = "HEAD"
# A group may declare several architecture sources (ADR 0184): a group
# whose knowledge spans repositories declares each of them, and evidence
# may be cited from any.
ROLE_LIMITS = {"architecture": (1, None), "mapping": (0, 1), "inventory": (0, 1)}
_FULL_SHA_LEN = 40
RELEASE_TOKEN = "{release}"
_RELEASE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class SourceError(Exception):
    """A source could not be validated or loaded. Always a hard failure."""

    kind = "error"


class SourceConfigError(SourceError):
    kind = "config"


class SourceFetchError(SourceError):
    kind = "fetch"


# --- configuration -----------------------------------------------------------

# Keys a SKILL.md frontmatter carries for the skill itself (fullsend ADR
# 0184). They are not part of the source declaration, so the loader strips
# them before validation rather than teaching every schema about them.
SKILL_ONLY_KEYS = frozenset(("name", "description", "allowed-tools"))


def _read_frontmatter(config_path):
    """Parse a SKILL.md frontmatter block. Returns the frontmatter's
    YAML text, or None for a file without frontmatter.

    A group skill (ADR 0184) carries the source declaration in its
    frontmatter and the reading manual in its body; the loader reads only
    the frontmatter.
    """
    try:
        text = Path(config_path).read_text(encoding="utf-8")
    except OSError as e:
        raise SourceConfigError(f"cannot read {config_path}: {e.strerror}") from e
    # Delimiters are complete lines ('---' alone on a line), not
    # substrings: a YAML value like description: "before---after" must
    # not truncate the frontmatter (review rounds 4-6).
    lines = text.split("\n")
    if not lines or lines[0].rstrip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---":
            frontmatter = "\n".join(lines[1:i])
            remainder = "\n".join(lines[i + 1:])
            if not remainder.strip():
                # A closer with nothing after it: plain YAML wrapped in
                # document separators, not a skill — read whole.
                return None
            return frontmatter
    # No closer: plain YAML with a leading document separator, not a
    # broken skill — the plain-YAML path parses the whole file.
    return None


def read_config(config_path, schema_path=None):
    """Read and validate the configuration. Returns (config, raw_bytes).

    The configuration is either a YAML file (the resolver configuration of
    ADR-0176) or a group skill (ADR 0184): a SKILL.md whose frontmatter
    holds the same declaration and whose body holds the reading manual.
    Skill-only frontmatter keys (name, description) are stripped before
    validation. `raw_bytes` is the whole file either way, so digests cover
    the manual too — editing the body changes the run's binding.
    """
    config_path = Path(config_path)
    frontmatter = _read_frontmatter(config_path)
    if frontmatter is not None:
        try:
            config = yaml.safe_load(frontmatter)
        except yaml.YAMLError as e:
            raise SourceConfigError(
                f"{config_path} has invalid frontmatter: {e}") from e
        if not isinstance(config, dict):
            raise SourceConfigError(
                f"{config_path} frontmatter is not a mapping")
        for key in SKILL_ONLY_KEYS:
            config.pop(key, None)
        config = _validate(config, config_path, schema_path)
        return config, config_path.read_bytes()
    try:
        raw = config_path.read_bytes()
    except OSError as e:
        raise SourceConfigError(f"cannot read {config_path}: {e.strerror}") from e
    try:
        # The first document, whatever separators it uses: plain YAML
        # may carry the standard leading '---' or be fully wrapped in
        # '--- ... ---' (both single-document files; safe_load rejects
        # the wrapped form as a multi-document stream).
        config = next(iter(yaml.safe_load_all(raw)), None)
    except yaml.YAMLError as e:
        raise SourceConfigError(f"{config_path} is not valid YAML: {e}") from e
    config = _validate(config, config_path, schema_path)
    return config, raw


def _validate(config, config_path, schema_path):
    validate_config(config, schema_path or _default_schema(config_path))
    return config


def _default_schema(config_path):
    """The schema a config is validated against, by default.

    The contract the skill enforces ships WITH the skill, so code and
    schema cannot drift: `skills/repository-resolution/schema/`. A group
    skill or config sitting next to its own `_schema/resolver.schema.json`
    overrides the shipped one (a consumer extending validation for its
    group), and `load()` accepts an explicit schema_path in either case.
    """
    # Consumer-side override wins: <config dir>/_schema/resolver.schema.json
    override = Path(config_path).parent / "_schema" / "resolver.schema.json"
    if override.exists():
        return override
    return Path(__file__).resolve().parent.parent / "schema" / \
        "resolver.schema.json"


def validate_config(config, schema_path):
    try:
        import jsonschema
    except ImportError as e:
        raise SourceConfigError(
            "jsonschema is required to validate the resolver configuration") from e
    try:
        schema = json.loads(Path(schema_path).read_text())
    except (OSError, ValueError) as e:
        raise SourceConfigError(f"cannot read schema {schema_path}: {e}") from e

    try:
        validator = jsonschema.Draft202012Validator(schema)
        errors = sorted(validator.iter_errors(config), key=lambda e: list(e.path))
    except (jsonschema.SchemaError, jsonschema.exceptions.UnknownType) as e:
        # A malformed schema (a broken consumer-side override, for example)
        # is a configuration failure, not a crash. UnknownType (an unknown
        # "type" keyword) subclasses plain Exception, not SchemaError.
        raise SourceConfigError(
            f"schema {schema_path} is not a valid JSON Schema: {e}") from e
    if errors:
        details = "; ".join(
            f"{'/'.join(str(p) for p in e.path) or '<root>'}: {e.message}"
            for e in errors)
        raise SourceConfigError(f"resolver configuration is invalid: {details}")

    # The shipped schema enforces the required keys, but a consumer-side
    # override may be more permissive (even `{}`); the rules below assume
    # they are present, so enforce the floor here regardless of schema.
    if not isinstance(config, dict):
        raise SourceConfigError(
            f"resolver configuration must be a mapping, got "
            f"{type(config).__name__}")
    missing = [key for key in ("version", "group", "sources", "repository_data")
               if key not in config]
    if missing:
        raise SourceConfigError(
            f"resolver configuration is missing: {', '.join(missing)}")
    if not isinstance(config["sources"], list) or not all(
            isinstance(s, dict) for s in config["sources"]):
        raise SourceConfigError("sources must be a list of source declarations")
    if not isinstance(config["repository_data"], dict):
        raise SourceConfigError("repository_data must be a mapping")
    for source in config["sources"]:
        missing_keys = [k for k in ("id", "url", "ref", "paths", "role")
                        if k not in source]
        if missing_keys:
            raise SourceConfigError(
                f"a source declaration is missing: {', '.join(missing_keys)}")
    missing_keys = [k for k in ("source", "path", "host")
                    if k not in config["repository_data"]]
    if missing_keys:
        raise SourceConfigError(
            f"repository_data is missing: {', '.join(missing_keys)}")
    for source in config["sources"]:
        if "release" in source:
            _check_release_spec(source["id"], source["release"])

    # Rules a JSON Schema cannot express.
    ids = [s["id"] for s in config["sources"]]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise SourceConfigError(f"duplicate source ids: {', '.join(duplicates)}")

    for role, (low, high) in ROLE_LIMITS.items():
        count = sum(1 for s in config["sources"] if s["role"] == role)
        within = count >= low and (high is None or count <= high)
        if not within:
            expected = (f"at least {low}" if high is None else
                        str(low) if low == high else f"{low} to {high}")
            raise SourceConfigError(
                f"expected {expected} source(s) with role '{role}', found {count}")

    data_source = config["repository_data"]["source"]
    if data_source not in ids:
        raise SourceConfigError(
            f"repository_data.source '{data_source}' is not a declared source")

    # `{release}` names the release a source selects at load: only a source
    # declaring `release` may use it, and such a source must use it.
    for source in config["sources"]:
        templated = [p for p in source["paths"]
                     if _check_template(p, f"source '{source['id']}'")]
        if "release" in source and not templated:
            raise SourceConfigError(
                f"source '{source['id']}' declares a release but none of its "
                f"paths names it with '{RELEASE_TOKEN}'")
        if templated and "release" not in source:
            raise SourceConfigError(
                f"source '{source['id']}' uses '{RELEASE_TOKEN}' in its paths "
                f"but declares no release")
    if _check_template(config["repository_data"]["path"], "repository_data.path") \
            and "release" not in next(s for s in config["sources"]
                                      if s["id"] == data_source):
        raise SourceConfigError(
            f"repository_data.path uses '{RELEASE_TOKEN}' but source "
            f"'{data_source}' declares no release")
    # repository_data.path must live inside its source's declared paths —
    # the snapshot only contains the declared paths, so anything else
    # passes validation but fails later in load_component_map.
    data_path = canonical_path(config["repository_data"]["path"])
    source_decl = next(s for s in config["sources"] if s["id"] == data_source)
    if not any(
            data_path == canonical_path(p).rstrip("/") or
            data_path.startswith(canonical_path(p).rstrip("/") + "/")
            for p in source_decl["paths"]):
        raise SourceConfigError(
            f"repository_data.path "
            f"'{config['repository_data']['path']}' is not inside any "
            f"declared path of source '{data_source}'")

    for source in config["sources"]:
        check_url(source["url"])
        if source["url"] == SELF and source["ref"] != SELF_REF:
            raise SourceConfigError(
                f"source '{source['id']}': a 'self' source is pinned to "
                f"{SELF_REF}, got ref '{source['ref']}'")
        for path in source["paths"]:
            canonical_path(path)
    canonical_path(config["repository_data"]["path"])


def _check_release_spec(source_id, spec):
    """The floor for a `release` declaration, whatever the schema allowed."""
    if not isinstance(spec, dict) or not isinstance(spec.get("directory"), str) \
            or not spec["directory"] or not isinstance(spec.get("prefix"), str) \
            or not spec["prefix"]:
        raise SourceConfigError(
            f"source '{source_id}': release must declare 'directory' and "
            f"'prefix'")
    canonical_path(spec["directory"])
    version = spec.get("version")
    if version is not None and (not isinstance(version, str) or
                                not _RELEASE_NAME.match(version)):
        raise SourceConfigError(
            f"source '{source_id}': release version must be a single "
            f"directory name, got {version!r}")


def _check_template(path, where):
    """Whether a declared path uses `{release}`; it must be a whole segment."""
    uses = False
    for segment in path.split("/"):
        if segment == RELEASE_TOKEN:
            uses = True
        elif "{" in segment or "}" in segment:
            raise SourceConfigError(
                f"{where}: '{RELEASE_TOKEN}' must be a whole path segment, "
                f"got {path!r}")
    return uses


def expand_release(path, release):
    """A declared path with its `{release}` segment(s) replaced."""
    return "/".join(release if segment == RELEASE_TOKEN else segment
                    for segment in path.split("/"))


def check_url(url):
    """Enforce the loader contract on a source URL. Returns it unchanged."""
    if url == SELF:
        return url
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise SourceConfigError(f"source URL must be HTTPS or 'self': {url!r}")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise SourceConfigError("source URL must not carry credentials")
    if parts.port is not None or not parts.hostname:
        raise SourceConfigError(f"source URL must name a host without a port: {url!r}")
    if parts.query or parts.fragment:
        raise SourceConfigError(f"source URL must not have a query or fragment: {url!r}")
    if any(seg in ("", ".", "..") for seg in parts.path.split("/")[1:]):
        raise SourceConfigError(f"source URL path is not canonical: {url!r}")
    return url


def canonical_path(path):
    """Return a declared path in canonical form, or raise if it escapes the root."""
    if not path or path.startswith("/") or "\\" in path:
        raise SourceConfigError(f"declared path must be relative: {path!r}")
    if any(seg == ".." for seg in path.split("/")):
        raise SourceConfigError(f"declared path must not contain '..': {path!r}")
    normalized = posixpath.normpath(path)
    if normalized in (".", "") or normalized.startswith("../"):
        raise SourceConfigError(f"declared path escapes the source root: {path!r}")
    return normalized


# --- git ---------------------------------------------------------------------

def _git(args, cwd=None, input_bytes=None):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="/bin/false")
    cmd = ["git", "-c", "credential.helper=", "-c", "core.askPass=/bin/false",
           "-c", "protocol.file.allow=never", *args]
    try:
        result = subprocess.run(cmd, cwd=cwd, env=env, input=input_bytes,
                                capture_output=True, check=False)
    except OSError as e:
        raise SourceFetchError(f"cannot run git: {e.strerror}") from e
    return result


def _git_ok(args, cwd=None, error=SourceFetchError, what="git command"):
    result = _git(args, cwd=cwd)
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise error(f"{what} failed: {message[-1] if message else 'no output'}")
    return result.stdout.decode("utf-8", "replace").strip()


def fetch_remote(url, ref, paths, workdir, release=None):
    """Fetch `ref` of an HTTPS source into a fresh repository. Returns (git_dir, sha).

    Only the declared paths are materialised (sparse, partial clone), so large
    architecture repositories are not downloaded in full. With a `release`
    declaration, the `{release}` segment of the paths is the release selected
    at the fetched commit (the loader selects it again from the same git
    objects, so both agree).
    """
    repo = Path(workdir)
    _git_ok(["init", "--quiet", str(repo)], what="git init")
    _git_ok(["remote", "add", "origin", url], cwd=repo, what="git remote add")
    _git_ok(["config", "remote.origin.promisor", "true"], cwd=repo, what="git config")
    _git_ok(["config", "remote.origin.partialclonefilter", "blob:none"], cwd=repo,
            what="git config")
    _git_ok(["fetch", "--quiet", "--depth", "1", "--filter=blob:none", "--no-tags",
             "origin", ref], cwd=repo, what=f"fetching {url} at {ref}")
    sha = _git_ok(["rev-parse", "--verify", "FETCH_HEAD^{commit}"], cwd=repo,
                  what="resolving fetched ref")
    if release is not None:
        selected = select_release(repo, sha, release)["selected"]
        paths = [expand_release(p, selected) for p in paths]
    _git_ok(["sparse-checkout", "set", "--no-cone", *[f"/{p}" for p in paths]],
            cwd=repo, what="git sparse-checkout")
    _git_ok(["checkout", "--quiet", "--detach", sha], cwd=repo,
            what=f"checking out {sha}")
    return repo, sha


def resolve_self(repo_root):
    """Resolve the consuming repository's HEAD. Returns (git_dir, sha)."""
    sha = _git_ok(["rev-parse", "--verify", f"{SELF_REF}^{{commit}}"], cwd=repo_root,
                  error=SourceConfigError, what="resolving this repository's HEAD")
    return Path(repo_root), sha


# --- release selection -------------------------------------------------------

def release_sort_key(name, prefix):
    """The ordering key of a `<prefix>X.Y[.Z][-suffix]` name, or None.

    The rule every consumer of opendatahub-io/architecture-context
    implements from the directory names alone: version components compare
    numerically; a bare name (a GA corpus) outranks its own suffixed
    (`-ea.N`) siblings at the same version; among suffixed siblings the
    numbers in the suffix compare numerically.
    """
    match = re.fullmatch(re.escape(prefix) +
                         r"([0-9]+(?:\.[0-9]+)*)(?:-([A-Za-z0-9._-]+))?", name)
    if match is None:
        return None
    numbers = tuple(int(part) for part in match.group(1).split("."))
    suffix = match.group(2)
    if suffix is None:
        return (numbers, 1, ())
    return (numbers, 0, tuple((1, int(part)) if part.isdigit() else (0, part)
                              for part in re.split(r"([0-9]+)", suffix) if part))


def newest_release(names, prefix):
    """The newest release among `names`, or None when none matches the prefix.

    Names whose keys are equal (`<prefix>3.07` and `<prefix>3.7`) are
    ordered by name, so the choice never depends on listing order.
    """
    ranked = []
    for name in names:
        key = release_sort_key(name, prefix) if isinstance(name, str) else None
        if key is not None:
            ranked.append((key, name))
    return max(ranked)[1] if ranked else None


def _release_dirs(git_dir, sha, directory):
    """Names of the directories directly inside `directory` at `sha`."""
    listing = _git(["ls-tree", "-z", "--full-tree", sha, "--", directory + "/"],
                   cwd=git_dir)
    if listing.returncode != 0:
        raise SourceFetchError(f"listing release directory '{directory}' failed")
    dirs = set()
    for entry in listing.stdout.decode("utf-8").split("\0"):
        if not entry:
            continue
        meta, rel = entry.split("\t", 1)
        kind = meta.split()[1]
        name = rel[len(directory) + 1:] if rel.startswith(directory + "/") else ""
        if kind == "tree" and name and "/" not in name:
            dirs.add(name)
    return dirs


def select_release(git_dir, sha, spec):
    """Select a source's release directory at `sha` from git objects.

    Returns {"directory", "selected", "selected_by"}: `selected_by` is
    "version" (the explicit pin) or "newest" (the newest release by
    release_sort_key).
    """
    directory = canonical_path(spec["directory"])
    dirs = _release_dirs(git_dir, sha, directory)
    if not dirs:
        raise SourceConfigError(
            f"release directory '{directory}' not found (or holds no "
            f"directories) at {sha}")
    version = spec.get("version")
    if version:
        if version not in dirs:
            raise SourceConfigError(
                f"release version '{version}' is not a directory in "
                f"'{directory}' at {sha}")
        return {"directory": directory, "selected": version,
                "selected_by": "version"}
    selected = newest_release(dirs, spec["prefix"])
    if selected is None:
        raise SourceConfigError(
            f"no '{spec['prefix']}X.Y' release directory in '{directory}' "
            f"at {sha}")
    return {"directory": directory, "selected": selected,
            "selected_by": "newest"}


def describe_release(source_id, release):
    """One line naming a source's selected release and how it was chosen."""
    how = {"version": "explicit version",
           "newest": "newest release"}[release["selected_by"]]
    return (f"{source_id}: release {release['directory']}/"
            f"{release['selected']} ({how})")


def snapshot(git_dir, sha, paths, dest):
    """Write the declared paths at `sha` into `dest` from git objects.

    Returns the sorted list of (relative path, file sha256). Symlinks and
    submodules are rejected: a snapshot holds regular files only.
    """
    listing = _git(["ls-tree", "-r", "-z", "--full-tree", sha, "--", *paths],
                   cwd=git_dir)
    if listing.returncode != 0:
        raise SourceFetchError("listing snapshot files failed")
    entries = [e for e in listing.stdout.decode("utf-8").split("\0") if e]

    found = {p: False for p in paths}
    files = []
    for entry in entries:
        meta, rel = entry.split("\t", 1)
        mode, kind, obj = meta.split()
        if kind == "commit":
            # A submodule reference (git ls-tree mode 160000): a commit
            # pointer with no snapshot content. Mark the parent path as
            # found (the path exists — the submodule just contributes no
            # files) and skip the content hash.
            rel_canonical = canonical_path(rel)
            for p in paths:
                if rel_canonical == p or rel_canonical.startswith(p.rstrip("/") + "/"):
                    found[p] = True
            continue
        if kind != "blob" or mode not in ("100644", "100755", "120000"):
            raise SourceConfigError(
                f"declared paths contain a non-regular file: {rel} ({mode})")
        if mode == "120000":
            # A symlink: git materializes it in the sparse checkout.
            # Skip the content hash — the link carries no content.
            # A symlink: git materializes it in the sparse checkout as
            # a link to its target. Include it in the snapshot (the
            # target may be outside the declared paths, but the link
            # itself is data the group declared). Skip the found-path
            # marking and file listing — symlinks carry no content
            # hash worth recording.
            rel_canonical = canonical_path(rel)
            for p in paths:
                if rel_canonical == p or rel_canonical.startswith(p.rstrip("/") + "/"):
                    found[p] = True
            continue
        rel_canonical = canonical_path(rel)
        for p in paths:
            if rel_canonical == p or rel_canonical.startswith(p.rstrip("/") + "/"):
                found[p] = True
        files.append((rel_canonical, obj))

    missing = sorted(p for p, hit in found.items() if not hit)
    if missing:
        raise SourceConfigError(
            f"declared paths not found at {sha}: {', '.join(missing)}")

    dest = Path(dest)
    digests = []
    for rel, obj in sorted(files):
        blob = _git(["cat-file", "blob", obj], cwd=git_dir)
        if blob.returncode != 0:
            raise SourceFetchError(f"reading {rel} at {sha} failed")
        target = dest / rel
        if not target.resolve().is_relative_to(dest.resolve()):
            raise SourceConfigError(f"snapshot path escapes the snapshot root: {rel}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob.stdout)
        digests.append((rel, hashlib.sha256(blob.stdout).hexdigest()))
    return digests


def content_hash(digests):
    h = hashlib.sha256()
    for rel, digest in digests:
        h.update(f"{digest}  {rel}\n".encode("utf-8"))
    return h.hexdigest()


# --- load --------------------------------------------------------------------

def load(config_path, out_dir, repo_root=".", fetcher=fetch_remote, schema_path=None):
    """Validate the configuration and snapshot every declared source.

    Returns the manifest dict (also written to `<out_dir>/manifest.json`).
    A failed load removes `out_dir`, so a re-run is not refused as non-empty.

    `fetcher(url, ref, paths, workdir)` returns (git_dir, sha). For a source
    that declares `release` it is called with one more keyword argument,
    `release=<the release spec>`, and must select that release's directory
    before checking out `paths` (see fetch_remote); a custom fetcher must
    accept it.
    """
    config, raw = read_config(config_path, schema_path)
    out_dir = Path(out_dir)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise SourceConfigError(f"output directory is not empty: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    # A failed load leaves nothing behind: a direct re-run on the same
    # `out_dir` would otherwise stop at "output directory is not empty".
    try:
        return _load_into(config, raw, out_dir, repo_root, fetcher,
                     config_path=str(config_path))
    except BaseException:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise


def _load_into(config, raw, out_dir, repo_root, fetcher, config_path=""):
    """Snapshot every source into the empty `out_dir` and write the manifest."""
    sources = []
    selected = {}
    for source in config["sources"]:
        paths = [canonical_path(p) for p in source["paths"]]
        spec = source.get("release")
        release = None
        agent_files = []
        with tempfile.TemporaryDirectory(prefix="resolver-source-") as tmp:
            if source["url"] == SELF:
                git_dir, sha = resolve_self(repo_root)
            elif spec is not None:
                git_dir, sha = fetcher(source["url"], source["ref"], paths,
                                       Path(tmp) / "repo", release=spec)
            else:
                git_dir, sha = fetcher(source["url"], source["ref"], paths,
                                       Path(tmp) / "repo")
            if len(sha) != _FULL_SHA_LEN:
                raise SourceFetchError(
                    f"source '{source['id']}' did not resolve to a full commit SHA")
            if spec is not None:
                release = select_release(git_dir, sha, spec)
                selected[source["id"]] = release["selected"]
                paths = [canonical_path(expand_release(p, release["selected"]))
                         for p in paths]
            digests = snapshot(git_dir, sha, paths, out_dir / source["id"])
            # A declared source is a repository; its root comes with it.
            # Root-level regular files are copied at the pinned SHA so the
            # resolver can find the repo's own agent/usage guidance —
            # wherever that repo keeps it, by whatever name. The loader
            # recognizes nothing: which file is guidance is the reader's
            # judgment, and root files are not part of the declared paths,
            # so they are reading guidance, never citable evidence.
            if source["url"] != SELF:
                root = _git(["ls-tree", "--full-tree", sha], cwd=git_dir)
                if root.returncode != 0:
                    raise SourceFetchError(f"listing root of source "
                                           f"'{source['id']}' failed")
                for entry in root.stdout.decode("utf-8").splitlines():
                    meta, rel = (entry.split("\t", 1) + [""])[:2]
                    parts = meta.split()
                    if len(parts) < 3 or parts[1] != "blob" or "/" in rel:
                        continue
                    if parts[0] not in ("100644", "100755"):
                        continue
                    blob = _git(["cat-file", "blob", parts[2]], cwd=git_dir)
                    if blob.returncode != 0:
                        raise SourceFetchError(f"reading root file {rel} failed")
                    (out_dir / source["id"] / rel).write_bytes(blob.stdout)
                    agent_files.append(rel)
                agent_files.sort()
        entry = {
            "id": source["id"],
            "role": source["role"],
            "url": source["url"],
            "ref": source["ref"],
            "sha": sha,
            "paths": paths,
            "snapshot": source["id"],
            "files": len(digests),
            "root_files": agent_files,
            "content_hash": content_hash(digests),
        }
        if release is not None:
            entry["release"] = release
        sources.append(entry)

    data = config["repository_data"]
    data_path = data["path"]
    if data["source"] in selected:
        data_path = expand_release(data_path, selected[data["source"]])
    data_path = canonical_path(data_path)
    # The repository data must be in the snapshot: a release (or a pinned
    # path) without it would only fail later, at the first lookup.
    data_entry = next(s for s in sources if s["id"] == data["source"])
    if not (out_dir / data_entry["snapshot"] / data_path).is_file():
        raise SourceConfigError(
            f"repository_data.path '{data_path}' not found in source "
            f"'{data['source']}' at {data_entry['sha']}")
    manifest = {
        "version": 1,
        "group": config["group"],
        "config_digest": hashlib.sha256(raw).hexdigest(),
        # The declaration these snapshots came from (ADR 0184): lets the
        # pipeline verify a later workload binding matches the loaded
        # group, instead of handing one group's manual to another
        # group's snapshots (review finding).
        "config_path": str(config_path),
        "repository_data": {**data, "path": data_path},
        "sources": sources,
    }
    # Parse the repository data too, not just stat it: a file that cannot be
    # read, or that holds no components, would only fail later, at Phase 1.
    # Imported here: lookup imports this module at its top.
    import lookup
    try:
        lookup.load_component_map(manifest, out_dir)
    # lookup.SourceError too: run as a script, this module is __main__ and
    # lookup imports its own copy of `sources`.
    except (lookup.ResolutionError, lookup.SourceError, SourceError) as e:
        raise SourceConfigError(
            f"repository_data '{data_path}' in source '{data['source']}' "
            f"is unusable: {e}") from e
    dropped, warnings = _check_hint_keys(manifest, out_dir)
    if dropped is not None:
        manifest["dropped_hint_keys"] = dropped
    manifest["warnings"] = warnings
    (out_dir / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def _check_hint_keys(manifest, out_dir):
    """Mapping keys missing from the repository data: (dropped keys, warnings).

    Hints are hints: Phase 1 drops a key the selected repository data does
    not know (lookup.load_mapping), and this reports those keys once, at
    load, so a stale mapping reduces recall visibly instead of stopping the
    run. Returns (None, []) without a mapping source. A mapping file that
    cannot be parsed is not judged here: it is reported as a warning, and
    the Phase 1 lookup still fails on it. (The repository data was parsed
    by `load` before this runs.)
    """
    if not any(s["role"] == "mapping" for s in manifest["sources"]):
        return None, []
    # Imported here: lookup imports this module at its top.
    import lookup
    try:
        dropped = lookup.stale_mapping_keys(manifest, out_dir)
    # lookup.SourceError too: run as a script, this module is __main__ and
    # lookup imports its own copy of `sources`.
    except (lookup.ResolutionError, lookup.SourceError, SourceError) as e:
        return None, [(f"mapping keys not checked against the repository "
                       f"data: {e}")]
    if not dropped:
        return [], []
    return dropped, [(f"mapping keys missing from the repository data "
                      f"{manifest['repository_data']['path']} are dropped from "
                      f"Phase 1 hints: {', '.join(dropped)}")]


def report_lines(manifest):
    """The release selections and warnings of a manifest, one line each."""
    lines = [describe_release(s["id"], s["release"])
             for s in manifest.get("sources", []) if s.get("release")]
    lines += [f"warning: {w}" for w in manifest.get("warnings", [])]
    return lines


def read_manifest(path):
    """Read a manifest and return (manifest, snapshot root directory)."""
    path = Path(path)
    try:
        manifest = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise SourceConfigError(f"cannot read manifest {path}: {e}") from e
    return manifest, path.parent


def source_dir(manifest, root, source_id):
    for source in manifest["sources"]:
        if source["id"] == source_id:
            return Path(root) / source["snapshot"]
    raise SourceConfigError(f"source '{source_id}' is not in the manifest")


# --- CLI ---------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_validate = sub.add_parser("validate", help="validate the configuration only")
    p_validate.add_argument("--config", required=True)
    p_load = sub.add_parser("load", help="validate and snapshot every source")
    p_load.add_argument("--config", required=True)
    p_load.add_argument("--out", required=True)
    p_load.add_argument("--repo-root", default=".")
    args = parser.parse_args(argv)

    try:
        if args.command == "validate":
            read_config(args.config)
            print(f"OK: {args.config} is valid")
        else:
            manifest = load(args.config, args.out, repo_root=args.repo_root)
            for s in manifest["sources"]:
                print(f"{s['id']}: {s['url']} {s['ref']} -> {s['sha']} "
                      f"({s['files']} files)", file=sys.stderr)
            for line in report_lines(manifest):
                print(line, file=sys.stderr)
            print(Path(args.out) / MANIFEST_NAME)
    except SourceError as e:
        print(f"ERROR [{e.kind}]: {e}", file=sys.stderr)
        print("This is a configuration or source failure, not an unresolved "
              "result. Stop the run and report it.", file=sys.stderr)
        # Exit 2 = configuration/source failure, the same contract verify.py
        # documents (exit 1 is an invalid result, which this script never
        # produces).
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
