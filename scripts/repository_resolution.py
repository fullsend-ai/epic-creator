#!/usr/bin/env python3
"""Pipeline glue for repository resolution (ADR-0176).

The resolution skill (skills/repository-resolution/) owns resolution. This
module owns what epic-creator does around it: the feature flag, loading the
declared sources once per run, preparing each strategy's request, and
verifying each result before decomposition uses it.

Usage:
    python3 scripts/repository_resolution.py flag
    python3 scripts/repository_resolution.py load
    python3 scripts/repository_resolution.py prepare <ID>
    python3 scripts/repository_resolution.py verify <ID> ...
    python3 scripts/repository_resolution.py check-epics <ID>
"""

import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
ROOT = Path(__file__).resolve().parent.parent
SKILL_SCRIPTS = ROOT / "skills" / "repository-resolution" / "scripts"
sys.path.insert(0, str(SKILL_SCRIPTS))

# Re-exported so consumers catch loader failures without depending on the
# sys.path insert above.
from lookup import ResolutionError  # noqa: E402,F401 (re-export)
from sources import (  # noqa: E402,F401
    SourceConfigError,
    SourceError,
    SourceFetchError,
)

FLAG = "EPIC_CREATOR_REPOSITORY_MODE"
CONFIG_PATH = "config/resolver.yaml"
SOURCES_DIR = "tmp/repo-resolution/sources"
MANIFEST_PATH = f"{SOURCES_DIR}/manifest.json"
RESOLUTION_DIR = "artifacts/repo-resolution"


class FlagError(ValueError):
    """The feature flag has a value other than unset, empty, true, or false."""


def repository_mode(env=None):
    """Return True when repository resolution is on.

    Unset or empty means off (the production default). `true` and `false`
    are the only accepted values; anything else is a hard configuration
    error, so a malformed flag never silently selects legacy behavior.
    """
    value = (os.environ if env is None else env).get(FLAG, "")
    if value == "":
        return False
    if value in ("true", "false"):
        return value == "true"
    raise FlagError(f"{FLAG} must be 'true' or 'false' (or unset), got {value!r}")


def request_path(strat_id):
    return f"{RESOLUTION_DIR}/{strat_id}-request.json"


def result_path(strat_id):
    return f"{RESOLUTION_DIR}/{strat_id}-result.json"


def verified_path(strat_id):
    return f"{RESOLUTION_DIR}/{strat_id}-verified.json"


def marker_path(strat_id):
    return f"{RESOLUTION_DIR}/{strat_id}-resolve-complete"


def load_sources(config=CONFIG_PATH, out=SOURCES_DIR):
    """Validate the resolver config and snapshot every declared source.

    Raises sources.SourceError on any configuration or fetch failure.
    """
    import sources
    if os.path.exists(out):
        shutil.rmtree(out)
    sources.load(config, out, repo_root=str(ROOT))
    return f"{out}/manifest.json"


def ensure_sources(config=CONFIG_PATH, out=SOURCES_DIR):
    """Reuse sources already loaded for this configuration, else load them.

    The fullsend pre-script loads sources on the host (the sandbox has no
    GitHub access). A manifest is reused only when it was produced from the
    current configuration file, every snapshot directory is present, and no
    `self` source has been left behind by a later commit (a `self` source
    tracks this repository's HEAD, which can advance between runs in the
    same workspace).
    """
    from sources import read_manifest
    manifest_path = f"{out}/manifest.json"
    if os.path.exists(manifest_path):
        manifest, root = read_manifest(manifest_path)
        try:
            digest = hashlib.sha256(Path(config).read_bytes()).hexdigest()
        except OSError as e:
            raise SourceConfigError(f"cannot read {config}: {e.strerror}") from e
        if manifest.get("config_digest") == digest and all(
                (Path(root) / s["snapshot"]).is_dir() for s in manifest["sources"]) \
                and _self_sources_are_current(manifest):
            return manifest_path
    return load_sources(config, out)


def _repo_head():
    """This repository's current HEAD, or None outside a git checkout."""
    try:
        result = subprocess.run(["git", "rev-parse", "--verify", "HEAD"],
                                cwd=ROOT, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout.decode().strip()


def _self_sources_are_current(manifest):
    """Whether every `self` source still resolves to its recorded commit."""
    head = None
    for source in manifest.get("sources", []):
        if source.get("url") != "self":
            continue
        if head is None:
            head = _repo_head()
        if head is not None and source.get("sha") != head:
            return False
    return True


def prepare_request(strat_id):
    """Write the resolver request (description + components) for a strategy."""
    from artifact_utils import read_frontmatter
    data, body = read_frontmatter(f"artifacts/strat-tasks/{strat_id}.md")
    if not data:
        raise ValueError(f"strategy {strat_id} has no frontmatter")
    request = {"description": body.strip(),
               "components": list(data.get("components") or [])}
    os.makedirs(RESOLUTION_DIR, exist_ok=True)
    for stale in (result_path(strat_id), verified_path(strat_id),
                  marker_path(strat_id)):
        if os.path.exists(stale):
            os.remove(stale)
    with open(request_path(strat_id), "w") as f:
        json.dump(request, f, indent=2)
    return request_path(strat_id)


def verify_strategy(strat_id, manifest_path=None):
    """Run the skill's verification on one strategy's result.

    Writes `<ID>-verified.json` and returns it. A result that fails
    verification is moved aside (`<ID>-result.invalid.json`) so a retry
    starts clean. Configuration/source failures raise.
    """
    import verify as skill_verify
    from lookup import read_request
    from sources import read_manifest

    manifest, root = read_manifest(manifest_path or MANIFEST_PATH)
    request = read_request(request_path(strat_id))
    try:
        result = json.loads(Path(result_path(strat_id)).read_text())
        errors = skill_verify.verify(manifest, root, request, result)
    except (OSError, ValueError) as e:
        result, errors = None, [f"result: cannot read {result_path(strat_id)}: {e}"]

    record = {
        "strat_id": strat_id,
        "verified": not errors,
        "errors": errors,
        "result_status": result.get("status") if isinstance(result, dict) else None,
        "sources": [{"id": s["id"], "url": s["url"], "sha": s["sha"]}
                    for s in manifest["sources"]],
    }
    if errors and os.path.exists(result_path(strat_id)):
        os.replace(result_path(strat_id),
                   f"{RESOLUTION_DIR}/{strat_id}-result.invalid.json")
    with open(verified_path(strat_id), "w") as f:
        json.dump(record, f, indent=2)
    return record


def epic_files(strat_id, epic_dir="artifacts/epic-tasks"):
    """Main-plan and branch epic files of a strategy (no summary/signal files)."""
    paths = glob.glob(f"{epic_dir}/{strat_id}-E[0-9][0-9][0-9].md") + \
        glob.glob(f"{epic_dir}/{strat_id}-BRANCH-*-E[0-9][0-9][0-9].md")
    return sorted(paths)


def check_epics(strat_id, manifest_path=None, epic_dir="artifacts/epic-tasks"):
    """Check every epic's repository assignment against verified results.

    Returns a list of errors (empty when every epic is consistent):
    - every epic names a result file under artifacts/repo-resolution/;
    - that result (with its request) passes the skill's verification;
    - a resolved epic's repository_key is one of that result's repositories;
    - an unresolved epic (repository_key null) points at an unresolved result.
    Configuration/source failures raise. `epic_dir` is where the caller
    loaded the epics from (submit.py's --artifacts-dir), so validation
    always checks the files being submitted.
    """
    import verify as skill_verify
    from artifact_utils import read_frontmatter
    from lookup import read_request
    from sources import read_manifest

    manifest, root = read_manifest(manifest_path or MANIFEST_PATH)
    checked = {}
    errors = []
    files = epic_files(strat_id, epic_dir)
    if not files:
        return [f"{strat_id}: no epic files found"]
    for path in files:
        name = os.path.basename(path)
        data, _ = read_frontmatter(path)
        data = data or {}
        key = data.get("repository_key")
        res_path = data.get("repository_resolution")
        if not res_path:
            errors.append(f"{name}: repository_resolution is not set")
            continue
        if not res_path.startswith(f"{RESOLUTION_DIR}/") or \
                not res_path.endswith("-result.json"):
            errors.append(f"{name}: repository_resolution {res_path!r} is not a "
                          "result file")
            continue
        stem = res_path[len(RESOLUTION_DIR) + 1:-len("-result.json")]
        if stem != strat_id and not stem.startswith(f"{strat_id}-E") \
                and not stem.startswith(f"{strat_id}-BRANCH-"):
            errors.append(f"{name}: repository_resolution {res_path!r} belongs to "
                          f"another work item (expected {strat_id!r} or a slice "
                          "of it)")
            continue
        if res_path not in checked:
            req_path = res_path[:-len("-result.json")] + "-request.json"
            try:
                result = json.loads(Path(res_path).read_text())
                request = read_request(req_path)
                result_errors = skill_verify.verify(manifest, root, request, result)
            except (OSError, ValueError) as e:
                result, result_errors = None, [f"cannot read {res_path}: {e}"]
            checked[res_path] = (result, result_errors)
        result, result_errors = checked[res_path]
        if result_errors:
            errors.extend(f"{name}: {res_path}: {e}" for e in result_errors)
            continue
        if result["status"] == "resolved":
            keys = [r["key"] for r in result["repositories"]]
            if key not in keys:
                errors.append(f"{name}: repository_key {key!r} is not in {res_path} "
                              f"(resolved: {keys})")
        elif key is not None:
            errors.append(f"{name}: repository_key {key!r} set, but {res_path} is "
                          "unresolved")
    return errors


COMMENT_MARKER = "Repository resolution (epic-creator): unresolved"


def _source_line(manifest, evidence):
    source = next((s for s in manifest["sources"] if s["id"] == evidence["source"]),
                  None)
    if source is None:
        return f"`{evidence['path']}`"
    return f"`{evidence['path']}` in {source['url']} at `{source['sha']}`"


def _evidence_md(manifest, evidence_list):
    lines = []
    for ev in evidence_list:
        lines.append(f"- {_source_line(manifest, ev)}")
        quote = " ".join(ev["quote"].split())
        lines.append(f"  > {quote}")
    return "\n".join(lines) if lines else "- (none)"


def publication(frontmatter, manifest_path=None):
    """What to publish for one epic in repository mode.

    Built only from the verified result file the epic names — never from
    model-written epic text. Returns a dict:
      status: "resolved" | "unresolved"
      url: canonical repository URL (resolved only)
      field_id: the configured Jira URL field
      evidence_md: markdown evidence attachment (resolved only)
      comment_md: warning comment (unresolved only)
    Raises ValueError when the epic has no usable result; callers run
    check_epics first, so this should not happen on a verified run.
    """
    from lookup import resolve_details
    from sources import read_manifest

    manifest, root = read_manifest(manifest_path or MANIFEST_PATH)
    res_path = frontmatter.get("repository_resolution")
    if not res_path:
        raise ValueError(f"{frontmatter.get('epic_id')}: no repository_resolution")
    result = json.loads(Path(res_path).read_text())
    # The jira section is consumer configuration (epic-creator's), optional in
    # the schema so the skill stays standalone. Publishing needs it.
    field_id = (manifest.get("jira") or {}).get("repository_url_field")
    if not field_id:
        raise ValueError(
            "resolver configuration declares no jira.repository_url_field; "
            "epic-creator cannot publish a repository URL without it")
    epic_id = frontmatter.get("epic_id")

    if result["status"] == "resolved":
        key = frontmatter.get("repository_key")
        repo = next((r for r in result["repositories"] if r["key"] == key), None)
        if repo is None:
            raise ValueError(f"{epic_id}: repository {key!r} is not in {res_path}")
        md = "\n".join([
            f"# Repository resolution — {epic_id}",
            "",
            f"Repository: {repo['url']} (key `{repo['key']}`)",
            f"Phase 1 hint: {repo['hint']}",
            "",
            "## Evidence (cited verbatim from the pinned architecture context)",
            "",
            _evidence_md(manifest, repo["evidence"]),
            "",
        ])
        return {"status": "resolved", "url": repo["url"], "field_id": field_id,
                "evidence_md": md, "comment_md": None}

    candidates = result.get("candidates") or []
    try:
        details = resolve_details(manifest, root, candidates) if candidates else []
        candidate_lines = [f"- {d['url']} (key `{d['key']}`)" for d in details]
    except (ValueError, OSError, KeyError):
        candidate_lines = [f"- `{c}`" for c in candidates]
    md = "\n".join([
        f"**{COMMENT_MARKER}**",
        "",
        "No repository could be assigned to this epic with evidence, so the "
        "repository field is empty. Please set it manually, or fix the inputs "
        "and re-run resolution.",
        "",
        f"**Reason:** {result['reason']}",
        "",
        "**Candidates:**",
        "\n".join(candidate_lines) if candidate_lines else "- (none)",
        "",
        "**Available evidence:**",
        _evidence_md(manifest, result.get("evidence") or []),
    ])
    return {"status": "unresolved", "url": None, "field_id": field_id,
            "evidence_md": None, "comment_md": md}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__, file=sys.stderr)
        return 1
    command, args = argv[0], argv[1:]

    def _flag():
        print("on" if repository_mode() else "off")

    def _load():
        print(load_sources())

    def _prepare():
        if len(args) != 1:
            print(__doc__, file=sys.stderr)
            return 1
        print(prepare_request(args[0]))

    def _verify():
        if not args:
            print(__doc__, file=sys.stderr)
            return 1
        failed = 0
        for strat_id in args:
            record = verify_strategy(strat_id)
            state = "verified" if record["verified"] else "INVALID"
            print(f"{strat_id}: {state} ({record['result_status']})")
            for error in record["errors"]:
                print(f"  - {error}", file=sys.stderr)
            failed += not record["verified"]
        return 1 if failed else 0

    def _check_epics():
        if len(args) != 1:
            print(__doc__, file=sys.stderr)
            return 1
        errors = check_epics(args[0])
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        print(f"{args[0]}: {'OK' if not errors else f'{len(errors)} problem(s)'}")
        return 1 if errors else 0

    commands = {"flag": _flag, "load": _load, "prepare": _prepare,
                "verify": _verify, "check-epics": _check_epics}
    handler = commands.get(command)
    if handler is None:
        print(__doc__, file=sys.stderr)
        return 1
    try:
        return handler() or 0
    except (FlagError, SourceError, ResolutionError, ValueError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
