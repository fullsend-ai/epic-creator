#!/usr/bin/env python3
"""Pipeline glue for repository resolution (ADR-0176).

The resolution skill (skills/repository-resolution/) owns resolution. This
module owns what epic-creator does around it: the feature flag, loading the
declared sources once per run, preparing each strategy's request, and
verifying each result before decomposition uses it.

Usage:
    python3 scripts/repository_resolution.py flag
    python3 scripts/repository_resolution.py load
    python3 scripts/repository_resolution.py ensure-loaded
    python3 scripts/repository_resolution.py prepare <ID>
    python3 scripts/repository_resolution.py verify <ID> ...
    python3 scripts/repository_resolution.py check-epics <ID>
"""

import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, os.path.dirname(__file__))
ROOT = Path(__file__).resolve().parent.parent
SKILL_SCRIPTS = ROOT / "skills" / "repository-resolution" / "scripts"
# Appended, not inserted at the front: the skill's generically named modules
# (lookup, sources, verify) must not shadow anything else on sys.path — they
# are found only when no earlier entry provides the name.
sys.path.append(str(SKILL_SCRIPTS))

import sources  # noqa: E402
import verify as skill_verify  # noqa: E402
from artifact_utils import read_frontmatter  # noqa: E402
from lookup import (ResolutionError, parse_repo, read_request,  # noqa: E402
                       repo_str, repo_url)
from verify import load_result as _read_result  # noqa: E402
from repository_paths import (  # noqa: E402,F401
    MANIFEST_PATH,
    RESOLUTION_DIR,
    SOURCES_DIR,
    marker_path,
    request_path,
    result_path,
    verified_path,
)
from sources import (  # noqa: E402,F401
    SourceConfigError,
    SourceError,
    SourceFetchError,
    _read_frontmatter,
    read_manifest,
)

FLAG = "EPIC_CREATOR_REPOSITORY_MODE"
# The default source declaration (ADR 0184): a group skill, whose
# frontmatter holds the declaration and whose body holds the reading
# manual. A workload names a different group with its `group_skill` key.
CONFIG_PATH = "skills/rhai-group/SKILL.md"
# Marker string inside the warning comment submit.py leaves on unresolved
# epics; its presence is how a re-run recognizes its own earlier warning.
COMMENT_MARKER = "Repository resolution (epic-creator): unresolved"


def declaration_path(workload=None, env=None):
    """The source declaration this run should read (ADR 0184).

    The bound workload's `group_skill` names its group's skill; without a
    bound workload the default declaration is used. On the host, before a
    workload is bound, `--workload <id>` in FULLSEND_TASK names it.
    """
    from workload import current_workload
    wl = workload
    if wl is None:
        task = (os.environ if env is None else env).get("FULLSEND_TASK", "")
        wid = _workload_from_task(task)
        wl = None
        if wid:
            # An explicitly named workload must resolve: a typo in
            # --workload must not silently fall back to the default
            # group's declaration (review finding).
            from workload import load_registry
            registry = load_registry()
            if wid not in registry:
                raise ValueError(
                    f"FULLSEND_TASK names unknown workload {wid!r}")
            wl = registry[wid]
        else:
            try:
                wl = current_workload()
            except SystemExit:
                raise
            except Exception:
                wl = None
    path = ((wl or {}).get("group_skill")) if isinstance(wl, dict) else None
    if path:
        if os.path.isabs(path) or ".." in path.split(os.sep):
            raise ValueError(
                f"workload group_skill {path!r} must be relative and free "
                f"of '..'")
        if not os.path.exists(path):
            raise ValueError(f"workload group_skill {path!r} does not exist")
        return path
    return CONFIG_PATH


def _workload_from_task(task):
    """The `--workload <id>` a task string carries, or None."""
    if not task:
        return None
    parts = str(task).split()
    for i, part in enumerate(parts):
        if part == "--workload" and i + 1 < len(parts):
            return parts[i + 1]
        if part.startswith("--workload="):
            return part.split("=", 1)[1]
    return None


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


def load_sources(config=None, out=None):
    """Validate the resolver config and snapshot every declared source.

    Raises sources.SourceError on any configuration or fetch failure.
    Paths default at call time (not definition time), so a test or caller
    rebinding CONFIG_PATH/SOURCES_DIR on this module is honored.
    """
    config = config or declaration_path()
    out = out or SOURCES_DIR
    if os.path.exists(out):
        shutil.rmtree(out)
    manifest = sources.load(config, out, repo_root=str(ROOT))
    # The selected release and any load warnings (mapping keys dropped from
    # Phase 1) go to the run log, so a run is attributable.
    for line in sources.report_lines(manifest):
        print(line, file=sys.stderr)
    return f"{out}/manifest.json"


def ensure_sources(config=None, out=None):
    """Reuse sources already loaded for this configuration, else load them.

    The fullsend pre-script loads sources on the host (the sandbox has no
    GitHub access). A manifest is reused only when it was produced from the
    current configuration file, every snapshot directory is present, and no
    `self` source has been left behind by a later commit (a `self` source
    tracks this repository's HEAD, which can advance between runs in the
    same workspace).
    """
    config = config or declaration_path()
    out = out or SOURCES_DIR
    manifest_path = f"{out}/manifest.json"
    if os.path.exists(manifest_path):
        # A damaged cache — unparseable JSON or a structurally invalid
        # manifest — is a cache miss, not a fatal error: load_sources()
        # below rebuilds it. Only config and fetch failures stay fatal.
        try:
            manifest, root = read_manifest(manifest_path)
        except SourceConfigError:
            manifest = None
        if manifest is not None:
            try:
                digest = hashlib.sha256(Path(config).read_bytes()).hexdigest()
            except OSError as e:
                raise SourceConfigError(f"cannot read {config}: {e.strerror}") from e
            try:
                reusable = (
                    isinstance(manifest, dict)
                    and manifest.get("config_digest") == digest
                    and _manifest_snapshots_present(manifest, root)
                    and _self_sources_are_current(manifest))
                # Built inside the guard: a manifest whose release or
                # warnings records are malformed is a cache miss too.
                lines = sources.report_lines(manifest) if reusable else []
            except (KeyError, TypeError, AttributeError):
                reusable = False
            if reusable:
                # Same run-log lines as a fresh load: bootstrap reuses the
                # host's snapshot, so this is where a run shows its release.
                for line in lines:
                    print(line, file=sys.stderr)
                return manifest_path
    return load_sources(config, out)


def _manifest_snapshots_present(manifest, root):
    """True when every declared source still has its snapshot directory.

    Structural damage counts as absent: a manifest that is valid JSON can
    still carry no `sources` list, or entries without a `snapshot`.
    """
    sources = manifest.get("sources")
    if not isinstance(sources, list):
        return False
    for source in sources:
        if not isinstance(source, dict):
            return False
        snapshot = source.get("snapshot")
        if not isinstance(snapshot, str) or not snapshot.strip():
            return False
        if not (Path(root) / snapshot).is_dir():
            return False
    return True


def _repo_head():
    """This repository's current HEAD, or None outside a git checkout."""
    try:
        result = subprocess.run(["git", "rev-parse", "--verify", "HEAD"],
                                cwd=ROOT, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout.decode().strip()


def _self_sources_are_current(manifest):
    """Whether every `self` source still resolves to its recorded commit.

    Outside a git checkout (a fullsend sandbox running a host-loaded
    snapshot), currency cannot be checked: the reuse is reported on stderr
    instead of passing silently, and the reload that would fail without a
    checkout is not attempted.
    """
    head = None
    for source in manifest.get("sources", []):
        if source.get("url") != "self":
            continue
        if head is None:
            head = _repo_head()
            if head is None:
                print("warning: not a git checkout — cannot verify that `self` "
                      "sources are current; reusing the loaded snapshot",
                      file=sys.stderr)
                return True
        if source.get("sha") != head:
            return False
    return True


def prepare_request(strat_id):
    """Write the resolver request (description + components) for a strategy."""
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


def _load_request(path):
    """Read a request file as (request, error).

    A missing or malformed request is a per-strategy artifact problem —
    the agent wrote it — so it is an invalid result (retry the strategy),
    never a configuration failure (stop the run). read_request raises
    ResolutionError for exactly this class of problem.
    """
    try:
        return read_request(path), None
    except ResolutionError as e:
        return None, str(e)


def verify_strategy(strat_id, manifest_path=None):
    """Run the skill's verification on one strategy's result.

    Writes `<ID>-verified.json` and returns it. A result that fails
    verification is moved aside (`<ID>-result.invalid.json`) so a retry
    starts clean. Configuration/source failures raise.
    """
    manifest, root = read_manifest(manifest_path or MANIFEST_PATH)
    request, request_error = _load_request(request_path(strat_id))
    try:
        result = _read_result(result_path(strat_id))
        errors = ([f"request: {request_error}"] if request_error
                  else skill_verify.verify(manifest, root, request, result))
    except ValueError as e:
        result, errors = None, [f"result: {e}"]

    record = {
        "strat_id": strat_id,
        "verified": not errors,
        "errors": errors,
        "result_status": result.get("status") if isinstance(result, dict) else None,
        "sources": [{"id": s["id"], "url": s["url"], "sha": s["sha"]}
                    for s in manifest["sources"]],
    }
    if errors:
        if os.path.exists(result_path(strat_id)):
            os.replace(result_path(strat_id),
                       f"{RESOLUTION_DIR}/{strat_id}-result.invalid.json")
        # The completion marker is stale the moment the result is rejected:
        # preparation and dispatch are gated on its absence, so leaving it
        # would keep the retry cycle from re-resolving this strategy.
        if os.path.exists(marker_path(strat_id)):
            os.remove(marker_path(strat_id))
    with open(verified_path(strat_id), "w") as f:
        json.dump(record, f, indent=2)
    return record


def _slice_stem_matches(strat_id, stem):
    """Whether a result-file stem is this strategy's own or a slice of it.

    As strict as the result-path schema: exactly the strategy ID, an epic
    slice (`{ID}-E###`), or a branch slice (`{ID}-BRANCH-X...[-E###]`) —
    never a longer ID sharing the prefix (RHAISTRAT-12 vs RHAISTRAT-123).
    """
    return re.fullmatch(
        rf"{re.escape(strat_id)}(-BRANCH-[A-Z]+)?(-E[0-9]{{3}})?", stem) is not None


def epic_files(strat_id, epic_dir="artifacts/epic-tasks"):
    """Main-plan and branch epic files of a strategy (no summary/signal files)."""
    paths = glob.glob(f"{epic_dir}/{strat_id}-E[0-9][0-9][0-9].md") + \
        glob.glob(f"{epic_dir}/{strat_id}-BRANCH-*-E[0-9][0-9][0-9].md")
    return sorted(paths)


def epic_artifact_files(strat_id, epic_dir="artifacts/epic-tasks"):
    """Every per-epic file a decomposition of this strategy wrote: the epic
    files plus their ai-signals sidecars. Cleanup removes all of them —
    a leftover sidecar matches _scan_epics' glob and surfaces as a
    spurious warning on the next submission."""
    sidecars = glob.glob(
        f"{epic_dir}/{strat_id}-E[0-9][0-9][0-9]-ai-signals.md") + \
        glob.glob(f"{epic_dir}/{strat_id}-BRANCH-*-E[0-9][0-9][0-9]-ai-signals.md")
    return sorted(set(epic_files(strat_id, epic_dir)) | set(sidecars))


def _resolve_artifact_path(res_path, artifacts_dir="artifacts"):
    """Map a frontmatter result path to the tree being submitted.

    Frontmatter records run-relative paths (`artifacts/repo-resolution/...`);
    a --artifacts-dir run keeps the same tree shape under its own root,
    so the `artifacts/` prefix is rewritten to that root. Without this,
    a custom-dir run would validate its epics against whatever happens
    to sit in the default directory.
    """
    return res_path.replace(f"{RESOLUTION_DIR}/",
                            f"{artifacts_dir}/repo-resolution/", 1)


def check_epics(strat_id, manifest_path=None, epic_dir="artifacts/epic-tasks",
                artifacts_dir="artifacts"):
    """Check every epic's repository assignment against verified results.

    Returns a list of errors (empty when every epic is consistent):
    - every epic names a result file under artifacts/repo-resolution/;
    - that result (with its request) passes the skill's verification;
    - a resolved epic's `repository` coordinate is one of that result's
      repositories;
    - an unresolved epic (repository null) points at an unresolved result.
    Configuration/source failures raise. `epic_dir` and `artifacts_dir`
    are where the caller loaded the epics and results from (submit.py's
    --artifacts-dir), so validation always checks the files being
    submitted.
    """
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
        repo = data.get("repository")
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
        if not _slice_stem_matches(strat_id, stem):
            errors.append(f"{name}: repository_resolution {res_path!r} belongs to "
                          f"another work item (expected {strat_id!r} or a slice "
                          "of it)")
            continue
        if res_path not in checked:
            res_file = _resolve_artifact_path(res_path, artifacts_dir)
            req_file = res_file[:-len("-result.json")] + "-request.json"
            try:
                result = _read_result(res_file)
                request, request_error = _load_request(req_file)
                result_errors = ([f"request: {request_error}"] if request_error
                                 else skill_verify.verify(manifest, root,
                                                          request, result))
            except ValueError as e:
                result, result_errors = None, [str(e)]
            checked[res_path] = (result, result_errors)
        result, result_errors = checked[res_path]
        if result_errors:
            errors.extend(f"{name}: {res_path}: {e}" for e in result_errors)
            continue
        if result["status"] == "resolved":
            coordinates = []
            for r in result["repositories"]:
                try:
                    coordinates.append(repo_str(r["server"], r["org"], r["name"]))
                except ResolutionError:
                    coordinates.append(None)
            if repo not in coordinates:
                errors.append(f"{name}: repository {repo!r} is not in {res_path} "
                              f"(resolved: {coordinates})")
        elif repo is not None:
            errors.append(f"{name}: repository {repo!r} set, but {res_path} is "
                          "unresolved")
    return errors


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


def _jira_field_id(config_path=None):
    """The Jira field for published repository URLs, or None (consumer setting).

    The resolver skill is consumer-agnostic — it knows nothing about Jira —
    so this reads the `jira` section of the declaration the run actually
    uses: the bound workload's group skill, resolved exactly as the loader
    resolves it (declaration_path). Returns None when the group declares
    no publication field — a group without one publishes no repository
    URL and fails nowhere (ADR 0184).
    """
    path = config_path or declaration_path()
    # Parse without schema validation: publication reads one consumer
    # key, so a declaration that is invalid for other reasons must not
    # change this error into a schema error (and minimal test configs
    # are not full declarations).
    try:
        frontmatter = _read_frontmatter(Path(path))
        data = (frontmatter if frontmatter is not None
                else Path(path).read_text(encoding="utf-8"))
        config = yaml.safe_load(data) or {}
    except (OSError, yaml.YAMLError, SourceConfigError) as e:
        raise ValueError(
            f"cannot read resolver configuration {path}: {e}") from e
    return ((config or {}).get("jira") or {}).get("repository_url_field") or None


def publication(frontmatter, manifest_path=None, manifest_root=None,
                artifacts_dir="artifacts", field_id=None):
    """What to publish for one epic in repository mode.

    Built only from the verified result file the epic names — never from
    model-written epic text. Returns a dict:
      status: "resolved" | "unresolved"
      url: canonical repository URL (resolved only)
      field_id: the group's declared Jira field, or None when the group
        declares none (the URL is then simply not published)
      evidence_md: markdown evidence attachment (resolved only)
      comment_md: warning comment (unresolved only)
    Raises ValueError when the epic has no usable result; callers run
    check_epics first, so this should not happen on a verified run.
    `manifest_root` optionally carries a pre-read (manifest, root) pair,
    so a caller publishing many epics reads the manifest once.
    """
    manifest, root = manifest_root or read_manifest(manifest_path or MANIFEST_PATH)
    res_path = frontmatter.get("repository_resolution")
    if not res_path:
        raise ValueError(f"{frontmatter.get('epic_id')}: no repository_resolution")
    result = _read_result(_resolve_artifact_path(res_path, artifacts_dir))
    if field_id is None:
        field_id = _jira_field_id()
    epic_id = frontmatter.get("epic_id")

    if result["status"] == "resolved":
        coordinate = frontmatter.get("repository")
        repo = None
        for r in result["repositories"]:
            try:
                if repo_str(r["server"], r["org"], r["name"]) == coordinate:
                    repo = r
                    break
            except ResolutionError:
                continue
        if repo is None:
            raise ValueError(f"{epic_id}: repository {coordinate!r} is not in {res_path}")
        url = repo_url(repo["server"], repo["org"], repo["name"])
        md = "\n".join([
            f"# Repository resolution — {epic_id}",
            "",
            f"Repository: {url}",
            f"Phase 1 hint: {repo['hint']}",
            "",
            "## Evidence (cited verbatim from the pinned architecture context)",
            "",
            _evidence_md(manifest, repo["evidence"]),
            "",
        ])
        return {"status": "resolved", "url": url, "field_id": field_id,
                "evidence_md": md, "comment_md": None}

    candidates = result.get("candidates") or []
    candidate_lines = []
    for c in candidates:
        try:
            candidate_lines.append(f"- {repo_url(*parse_repo(c))}")
        except ResolutionError:
            candidate_lines.append(f"- `{c}`")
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


def cmd_flag(args):
    print("on" if repository_mode() else "off")


def cmd_load(args):
    print(load_sources())


def cmd_ensure_loaded(args):
    """Load the declared sources, or reuse a valid snapshot, for bootstrap.

    Unlike `load`, this is safe to call on every bootstrap: a snapshot is
    reused only when ensure_sources() proves it was produced from the
    current resolver configuration, every snapshot directory is present,
    and no `self` source has advanced. Anything else reloads here, on the
    host, where the sources are reachable — never leaving the reload to a
    sandbox that cannot fetch.
    """
    print(ensure_sources())


def cmd_prepare(args):
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 1
    print(prepare_request(args[0]))


def cmd_verify(args):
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


def cmd_check_epics(args):
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 1
    errors = check_epics(args[0])
    for error in errors:
        print(f"  - {error}", file=sys.stderr)
    print(f"{args[0]}: {'OK' if not errors else f'{len(errors)} problem(s)'}")
    return 1 if errors else 0


COMMANDS = {"flag": cmd_flag, "load": cmd_load,
            "ensure-loaded": cmd_ensure_loaded, "prepare": cmd_prepare,
            "verify": cmd_verify, "check-epics": cmd_check_epics}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__, file=sys.stderr)
        return 1
    command, args = argv[0], argv[1:]
    handler = COMMANDS.get(command)
    if handler is None:
        print(__doc__, file=sys.stderr)
        return 1
    try:
        return handler(args) or 0
    except (FlagError, SourceError, ResolutionError, ValueError, OSError) as e:
        # Same shape as the skill CLIs: ERROR [<kind>] for classified
        # failures, plain ERROR for the rest.
        kind = getattr(e, "kind", None)
        print(f"ERROR [{kind}]: {e}" if kind else f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
