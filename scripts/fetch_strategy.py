#!/usr/bin/env python3
"""Fetch RHAISTRAT strategies from Jira REST API.

Usage:
    python3 scripts/fetch_strategy.py fetch "<JQL>" --ids-file <path> [--limit N]
    python3 scripts/fetch_strategy.py fetch-one <source-id> [--reprocess]
"""

# PEP 604 unions appear in annotations only (workload.py's included): the
# future import keeps a Python 3.9 host on the legacy fetch path alive.
from __future__ import annotations

import hashlib
import json
import glob
import http.client
import os
import re
import sys
import tempfile
import urllib.error

import yaml

sys.path.insert(0, os.path.dirname(__file__))
from jira_utils import (JiraReadError, require_env, get_issue, verify_jira_auth,
                        search_issues_page, has_existing_epics as _has_existing_epics,
                        adf_to_markdown, download_attachment, safe_error_message)
from workload import current_workload as _current_workload


class SourceContentError(Exception):
    """The ticket's planning content is unusable (missing, empty, or
    undownloadable attachment under a content mode that requires it).

    A per-ticket problem, not a run-level one (jctanner round-3 F2):
    batch loops catch it and skip ONE ticket instead of aborting the
    whole batch; fetch-one converts it to a refusal marker + exit.
    """


class AttachmentDownloadError(SourceContentError):
    """A download failure (transport, not content): the attachment may
    be perfectly healthy and a retry can succeed. Counted separately
    from missing attachments so the skip report does not send operators
    hunting a phantom missing file (qodo review, AISDLC-991 WI-01)."""


def _repository_mode():
    """Read the feature flag lazily: importing the resolver stack on every
    flag-off fetch run is wasted work. A malformed flag value is a hard
    error (the documented contract), never a silent legacy fallback."""
    from repository_resolution import repository_mode
    return repository_mode()


def _jira_fields():
    """Field list for Jira reads.

    Jira components are resolution hints (ADR-0176 Phase 1) — fetched
    only in repository mode. project and issuetype are always present:
    selection path 3 (ADR 0166) names the workload from the ticket's
    (project, issue_type), so the pair must arrive with every ticket;
    the door re-checks it against the bound descriptor.
    """
    fields = ["summary", "description", "labels", "issuelinks",
              "status", "priority", "attachment", "project", "issuetype"]
    if _repository_mode():
        fields.insert(3, "components")
    return fields


def _fetch_issue(server, user, token, key):
    return get_issue(server, user, token, key, fields=_jira_fields())


def _attachment_name_pattern(key, workload):
    """Filename regex for the strategy attachment.

    The bound workload's attachment_template decides; without one
    (legacy flow) today's hard-coded RHAISTRAT convention applies.
    """
    tmpl = ((workload or {}).get("source", {}).get("attachment_template")
            or "{key}-strategy.md")
    if not workload:
        # Legacy flow guarantee (round-10 review): main matched any
        # RHAISTRAT-<n>-strategy.md revision on the issue, not only the
        # one named for this key; a stale re-numbered attachment must
        # stay findable exactly as it was.
        return r"^RHAISTRAT-\d+-strategy\.md$"
    return "^" + re.escape(tmpl).replace(re.escape("{key}"),
                                         re.escape(key)) + "$"


def _find_strategy_attachment(attachments, key, workload=None):
    """Find the best strategy-content attachment from the attachment list.

    Matches the workload's attachment_template (default
    RHAISTRAT-NNNN-strategy.md).
    When multiple exist (e.g. re-uploaded revisions), the most recently
    created one is the strategy body — picked FIRST, then classified:
    a newest revision that Jira reports as empty (size 0) is not a
    strategy body, and an older non-empty revision must not be
    resurrected in its place (AISDLC-991 WI-08, round-3 4a). Treating
    the newest-empty as missing skips the ticket instead of planning on
    a stale or empty document (jctanner E8).
    Returns (filename, content_url, size) or None.
    """
    candidates = []
    pattern = re.compile(_attachment_name_pattern(key, workload))
    for a in (attachments or []):
        fn = a.get("filename", "")
        if pattern.match(fn):
            candidates.append(a)
    if not candidates:
        return None
    # Pick the most recently uploaded revision; ties broken by
    # attachment id then content URL so this picker and strat-creator's
    # read the same revision when Jira lists several with one timestamp
    # (qodo #20).
    best = max(candidates, key=lambda a: (a.get("created", ""),
                                          a.get("id", 0) or 0,
                                          a.get("content", "")))
    if not best.get("size", 0):
        # The newest revision is empty: the strategy body is missing —
        # the older revision is stale content, not a fallback.
        return None
    return best["filename"], best["content"], best.get("size", 0)


def _check_intake(issue_data, workload):
    """ADR 0166 door checks: stop the fetch before any artifact or ID is
    published when the issue does not agree with the bound workload.

    A run without a bound workload checks nothing — the legacy flow
    guarantee. Raises SystemExit on the first failed check.
    """
    if not workload:
        return
    src = workload.get("source", {})
    wid = workload.get("id")
    key = issue_data["key"]
    fields = issue_data.get("fields", {})
    pattern = src.get("id_pattern")
    if pattern and not re.fullmatch(pattern, key):
        raise SystemExit(
            f"{key}: key does not match workload {wid} id_pattern {pattern}")
    project = fields.get("project", {}).get("key")
    if project != src.get("project"):
        raise SystemExit(
            f"{key}: project {project!r} does not match workload {wid} "
            f"project {src.get('project')}")
    itype = fields.get("issuetype", {}).get("name")
    if itype != src.get("issue_type"):
        raise SystemExit(
            f"{key}: issue type {itype!r} does not match workload {wid} "
            f"issue type {src.get('issue_type')}")
    missing = [label for label in (src.get("ready_labels") or [])
               if label not in set(fields.get("labels") or [])]
    if missing:
        raise SystemExit(
            f"{key}: missing approval labels for workload {wid}: "
            f"{', '.join(missing)}")


def _plain_description(fields):
    """The issue description as plain markdown (shared by fetch and the
    submission-time freshness recheck so both see identical text)."""
    desc_raw = fields.get("description")
    if isinstance(desc_raw, dict):
        return adf_to_markdown(desc_raw).strip()
    if desc_raw:
        return str(desc_raw).strip()
    return ""


def _render_links(fields):
    """The issuelinks rendering the strategy file records."""
    links = []
    for link in fields.get("issuelinks", []):
        if "outwardIssue" in link:
            target = link["outwardIssue"]["key"]
            direction = link["type"].get("outward", "")
            links.append(f"{direction} {target}")
        elif "inwardIssue" in link:
            target = link["inwardIssue"]["key"]
            direction = link["type"].get("inward", "")
            links.append(f"{direction} {target}")
    return links


def _station_written_labels(workload):
    """Labels this station itself writes on the source issue.

    Freshness digests exclude them (the strat-creator S1 pattern): our
    own processed/created labeling must never count as a source change,
    which is what made the old timestamp anchor self-tripping."""
    if not workload:
        return set()
    written = set()
    plabel = (workload.get("source") or {}).get("processed_label")
    if plabel:
        written.add(plabel)
    for v in ((workload.get("submission") or {}).get("labels") or {}).values():
        if isinstance(v, str):
            written.add(v)
    return written


def content_fingerprint(fields, body, components, workload):
    """Digest of exactly what the run consumed from the source issue.

    The fingerprint model (ported from strat-creator's strat_freshness,
    its answer to qodo #13): digest the CONTENT the plan depends on —
    title, status, priority, components, links, the mode-resolved body,
    and the labels a human controls — excluding the labels this station
    itself writes. A human edit to any of it changes the fingerprint;
    our own label writes do not. Never a timestamp.
    """
    station_labels = _station_written_labels(workload)
    payload = {
        "title": fields.get("summary", ""),
        "status": (fields.get("status") or {}).get("name", ""),
        "priority": (fields.get("priority") or {}).get("name", ""),
        "components": sorted(c.get("name") for c in
                             (fields.get("components") or [])
                             if isinstance(c, dict)),
        "labels": sorted(x for x in (fields.get("labels") or [])
                         if x not in station_labels),
        "links": _render_links(fields),
        "body": body,
    }
    if components is not None:
        payload["resolved_components"] = components
    canon = json.dumps(payload, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(canon.encode()).hexdigest()


def resolve_source_body(issue_data, workload, server=None, user=None,
                        token=None):
    """The strategy body per the workload's `content` mode (ADR 0166).

    Shared by fetch and the submission-time freshness recheck: both must
    resolve identical bodies from identical issues, or the fingerprint
    comparison would measure conversion drift, not change.
    """
    key = issue_data["key"]
    fields = issue_data["fields"]
    description = _plain_description(fields)
    # Planning content comes from the workload's `content` mode
    # (ADR 0166): combined, description, attachment, or
    # attachment-else-description.
    if workload:
        mode = workload.get("source", {}).get("content", "combined")
    else:
        # Legacy flow guarantee: no bound workload keeps today's exact
        # behavior — named attachment when present, else description.
        mode = "attachment-else-description"
    wid = (workload or {}).get("id")
    attachments = fields.get("attachment", [])
    attach_info = _find_strategy_attachment(attachments, key, workload)
    attachment_source = None

    def _download(ainfo):
        fn, url, size = ainfo
        content = download_attachment(url, user, token, server=server)
        return fn, content.decode("utf-8", errors="replace").strip()

    if mode == "description":
        pass  # the description already is the body; attachments ignored
    elif mode == "attachment":
        if not attach_info:
            raise SourceContentError(
                f"{key}: strategy attachment missing and content mode is "
                f"attachment for workload {wid}")
        if not (server and user and token):
            raise SourceContentError(
                f"{key}: attachment {attach_info[0]} requires Jira "
                f"credentials (content mode is attachment for workload "
                f"{wid})")
        try:
            attach_fn, attach_body = _download(attach_info)
        except (urllib.error.HTTPError, urllib.error.URLError,
                ValueError, UnicodeDecodeError) as e:
            raise AttachmentDownloadError(
                f"{key}: failed to download strategy attachment "
                f"{attach_info[0]} (content mode is attachment for "
                f"workload {wid}): {e}")
        if not attach_body.strip():
            # An empty or whitespace-only attachment is missing content
            # (jctanner E8): planning on an empty document is worse than
            # refusing — same terminal outcome as no attachment at all.
            raise SourceContentError(
                f"{key}: strategy attachment {attach_fn} is empty and "
                f"content mode is attachment for workload {wid}")
        description = attach_body
        attachment_source = attach_fn
    elif mode == "attachment-else-description":
        if attach_info and server and user and token:
            try:
                attach_fn, attach_body = _download(attach_info)
                if attach_body.strip():
                    description = attach_body
                    attachment_source = attach_fn
                    print(f"  {key}: using attachment {attach_fn} "
                          f"as strategy body", file=sys.stderr)
                else:
                    # Empty attachment: fall back to the description
                    # rather than planning on an empty document.
                    print(f"  {key}: WARNING: attachment {attach_fn} is "
                          f"empty, using description", file=sys.stderr)
            except (urllib.error.HTTPError, urllib.error.URLError,
                    ValueError, UnicodeDecodeError) as e:
                print(f"  {key}: WARNING: failed to download attachment "
                      f"{attach_info[0]}: {e}", file=sys.stderr)
        elif attach_info:
            print(f"  {key}: WARNING: no credentials, using description",
                  file=sys.stderr)
    elif mode == "combined":
        # The description plus every readable text attachment, together
        # (ADR 0166): the mode's contract is that everything on the
        # ticket is content — no template scoping (the downstream agents
        # already treat the strategy file, attachments included, as
        # untrusted Jira data they never take instructions from). A
        # failed download is fatal rather than warned — fatal for the
        # TICKET (jctanner round-3 F2 shape): SourceContentError lets the
        # batch loop skip this one issue, where a bare SystemExit would
        # abort the whole batch. Combined means the whole ticket is the
        # content, and silently planning on a subset of it is worse than
        # refusing to fetch.
        parts = []
        if description:
            parts.append(description)
        attachment_names = []
        if not (server and user and token):
            print(f"  {key}: WARNING: no credentials, combined body "
                  "limited to the description", file=sys.stderr)
        else:
            for a in attachments:
                fn = a.get("filename", "")
                if not fn.lower().endswith((".md", ".txt")):
                    continue
                try:
                    _, body = _download((fn, a.get("content"),
                                          a.get("size", 0)))
                    parts.append(f"--- attachment: {fn} ---\n\n{body}")
                    attachment_names.append(fn)
                except (urllib.error.HTTPError, urllib.error.URLError,
                        ValueError, UnicodeDecodeError) as e:
                    raise AttachmentDownloadError(
                        f"{key}: failed to download attachment {fn} "
                        f"(content mode is combined for workload {wid}): "
                        f"{e}")
        description = "\n\n".join(parts) if parts else description
        if attachment_names:
            attachment_source = ", ".join(attachment_names)
    else:
        raise SystemExit(
            f"{key}: unknown content mode {mode!r} for workload {wid}")
    return description, attachment_source


def _write_strategy(issue_data, output_dir="artifacts/strat-tasks",
                    server=None, user=None, token=None, workload=None):
    key = issue_data["key"]
    fields = issue_data["fields"]
    title = fields.get("summary", "")
    desc_raw = fields.get("description")
    labels = fields.get("labels", [])
    # Jira components are optional resolution hints (ADR-0176 Phase 1),
    # written only in repository mode so flag-off files match main's.
    components = ([c["name"] for c in (fields.get("components") or [])
                   if isinstance(c, dict) and c.get("name")]
                  if _repository_mode() else None)
    status = fields.get("status", {}).get("name", "")
    priority = fields.get("priority", {}).get("name", "")

    # Workload binding (ADR 0166): door checks stop the fetch before any
    # artifact is published; None keeps today's legacy flow unchanged.
    # Allow caller to pass the already-selected workload (stateless CLI path);
    # fall back to state file for in-pipeline invocations.
    if workload is None:
        workload = _current_workload()
    # A file left over from an earlier run must never survive a failed
    # fetch under a bound workload: FETCH completion is file existence,
    # so a stale artifact would be bound past the checks below. Remove
    # it up front; success rewrites it in full. Legacy runs keep the
    # overwrite-in-place semantics they always had.
    if workload:
        stale = os.path.join(output_dir, f"{key}.md")
        if os.path.exists(stale):
            os.remove(stale)
    _check_intake(issue_data, workload)

    # Planning content (ADR 0166): shared resolver — fetch and the
    # submission-time recheck must derive identical bodies.
    description, attachment_source = resolve_source_body(
        issue_data, workload, server=server, user=user, token=token)


    links = _render_links(fields)

    os.makedirs(output_dir, exist_ok=True)
    path = os.path.join(output_dir, f"{key}.md")

    frontmatter = {
        "strat_id": key,
        "title": title,
        "status": status,
        "priority": priority,
        "labels": labels if labels else [],
        "links": links if links else [],
    }
    if components is not None:
        frontmatter["components"] = components
    if workload:
        frontmatter["workload_id"] = workload["id"]
        # Content-freshness fingerprint (ADR 0166, strat-creator S1
        # pattern): digest of what this run consumed, station-written
        # labels excluded. Submission recomputes it live and compares —
        # no timestamps, no self-tripping on our own label writes.
        frontmatter["source_fingerprint"] = content_fingerprint(
            fields, description, components, workload)
        # The fingerprint's components payload exists only in repository
        # mode, so a fetch/submit flag mismatch would read as a content
        # change. Record the flag so the refusal can say what actually
        # happened (jctanner E8).
        frontmatter["source_repository_mode"] = _repository_mode()
    if attachment_source:
        frontmatter["attachment_source"] = attachment_source

    with open(path, "w") as f:
        f.write("---\n")
        f.write(yaml.dump(frontmatter, default_flow_style=False,
                          sort_keys=False, allow_unicode=True))
        f.write("---\n\n")
        f.write(description)
        f.write("\n")

    if workload:
        # The DOWNSTREAM artifacts are purged only AFTER the
        # replacement source is written (combined-pass fix, qodo): a
        # rejected re-fetch (intake, download failure) must keep the
        # existing plan intact rather than erase it with no
        # replacement — the next successful fetch invalidates it here,
        # and the pipeline's FETCH-boundary rebind does the same
        # in-run (WI-14). Every bound fetch, so an interrupted purge
        # cannot leave a stale plan behind either.
        _purge_downstream_artifacts(key, output_dir)

    return path


def _search_issues(server, user, token, jql, limit=100):
    """Search for issues using JQL with pagination via /search/jql."""
    all_issues = []
    fields = ",".join(_jira_fields())
    next_page_token = None
    seen_tokens = set()

    while len(all_issues) < limit:
        batch_size = min(50, limit - len(all_issues))
        issues, next_page_token = search_issues_page(
            server, user, token, jql, max_results=batch_size, fields=fields,
            next_page_token=next_page_token)
        all_issues.extend(issues)
        if next_page_token is None:
            break
        if not issues or next_page_token in seen_tokens:
            raise JiraReadError("Jira strategy search did not make pagination progress.")
        seen_tokens.add(next_page_token)

    return all_issues


def _guarded_key(key):
    """Only well-formed tracker keys may shape filesystem paths."""
    return bool(re.fullmatch(r"[A-Z][A-Z0-9]*-\d+", key or ""))


def _purge_downstream_artifacts(key, output_dir="artifacts/strat-tasks"):
    """Remove a strategy's downstream artifacts (AISDLC-991 WI-04,
    tracked follow-up #1).

    A re-fetch under the bound workload invalidates the plan built from
    the previous fetch: a stale decomposition/review must never be
    published against a re-fetched source. The epic files, reviews, and
    repo-resolution records are removed so DECOMPOSE re-plans from the
    new content. The submission journal is deliberately NOT touched —
    crash-window recovery and cleanup revokes still apply to the
    previously created epics.
    """
    if not _guarded_key(key):
        # The same rule as _write_fetch_refusal: a crafted key must not
        # turn the purge into a path traversal.
        print(f"  refusing to purge downstream of malformed key {key!r}",
              file=sys.stderr)
        return
    root = os.path.dirname(os.path.normpath(output_dir)) or "."
    for pattern in (f"{root}/epic-tasks/{key}-*.md",
                    f"{root}/epic-reviews/{key}-*",
                    f"{root}/repo-resolution/{key}-*"):
        for stale in sorted(glob.glob(pattern)):
            os.remove(stale)
            print(f"  removed stale {stale} (re-fetched {key})",
                  file=sys.stderr)


def _write_fetch_refusal(key, reason):
    """Record a per-ID fetch refusal so the dispatcher sees a terminal
    outcome instead of waiting forever (qodo #3)."""
    if not _guarded_key(key):
        return
    os.makedirs("artifacts/strat-tasks", exist_ok=True)
    with open(f"artifacts/strat-tasks/{key}.fetch-refused", "w") as f:
        f.write(reason + "\n")


def _clear_fetch_refusal(key):
    """A successful fetch supersedes any stale refusal marker."""
    if not _guarded_key(key):
        return
    try:
        os.remove(f"artifacts/strat-tasks/{key}.fetch-refused")
    except FileNotFoundError:
        pass


def _auto_select_workload(issue):
    """ADR 0166 selection path 3: the ticket names the workload.

    Without an explicit --workload selection, the ticket's
    (project, issue_type) picks the descriptor that declares it —
    rfe/strat-creator's type_registry pattern, and the only answer for
    RHAISTRAT, where Features and Initiatives share one key prefix.
    A registry on disk that fails to load STOPS the run (fail-closed);
    no registry directory at all (stateless legacies, eval fixtures)
    keeps the unbound legacy flow.
    """
    import pathlib
    if not pathlib.Path("workloads").is_dir():
        return None
    from workload import load_registry, select_workload
    reg = load_registry()
    wl = select_workload(source_issue=issue, registry=reg)
    try:
        from pipeline_state import bind_workload
        bind_workload(wl["id"])
    except Exception as e:
        # Stateless one-shot (no run state) still runs under the
        # in-memory selection; a state that exists but cannot be read
        # fails closed in current_workload anyway.
        print(f"workload auto-bind not persisted: {e}", file=sys.stderr)
    return wl


def _guard_reprocess(reprocess, key=None):
    """Code-side guard for the prompt rule (round-9/10 reviews): inside a
    bound run, overriding the workload's skip policy is honored only when
    the operator opted in at init (the tmp/fetch-reprocess marker). No
    pipeline state — a human at the CLI — is the operator's own act and
    always stands. ``key`` (fetch-one only) records the refusal as a
    terminal outcome for the wave (qodo #3)."""
    if not reprocess:
        return
    marker = "tmp/fetch-reprocess"
    state_file = "tmp/pipeline-state.yaml"
    if not os.path.exists(state_file) or os.path.exists(marker):
        return
    try:
        with open(state_file) as f:
            run_state = yaml.safe_load(f) or {}
    except Exception:
        run_state = {}
    if isinstance(run_state, dict) and run_state.get("workload_id"):
        message = ("--reprocess refused: this run is bound to "
                   f"{run_state['workload_id']} and its operator did not "
                   "opt in (no tmp/fetch-reprocess marker)")
        if key:
            _write_fetch_refusal(key, message)
        raise SystemExit(message)


def cmd_fetch(args):
    import argparse
    parser = argparse.ArgumentParser(prog="fetch_strategy.py fetch")
    parser.add_argument("jql", help="JQL query string")
    parser.add_argument("--ids-file", required=True,
                        help="Output file for fetched IDs")
    parser.add_argument("--limit", type=int, default=100,
                        help="Max issues to fetch")
    parser.add_argument("--skip-if-has-epics", action="store_true",
                        help="Skip strategies that already have linked epics")
    parser.add_argument("--data-dir", help="Data directory (unused, for compat)")
    parser.add_argument("--reprocess", action="store_true",
                        help="ignore the workload's skip policy "
                             "(processed-label / child-epics) for this "
                             "fetch; honored only with the run's "
                             "tmp/fetch-reprocess opt-in marker when a "
                             "bound run is in progress")
    opts = parser.parse_args(args)
    _guard_reprocess(opts.reprocess)

    # A failed fetch must not leave IDs from an earlier run available to use.
    try:
        os.unlink(opts.ids_file)
    except FileNotFoundError:
        pass

    server, user, token = require_env()
    if not all([server, user, token]):
        raise JiraReadError("JIRA_SERVER, JIRA_USER, and JIRA_TOKEN must be set.")

    verify_jira_auth(server, user, token)
    issues = _search_issues(server, user, token, opts.jql, opts.limit)

    selected = []
    skipped = 0
    processed_skipped = 0
    failed_checks = 0
    attachment_skipped = 0
    workload = _current_workload()
    if workload is None and issues:
        workload = _auto_select_workload(issues[0])
    # skip_policy (ADR 0166): a bound workload's policy is enforced, not
    # declarative — processed-label skips issues carrying the processed
    # label; child-epics runs the existing-epics check (the legacy flow's
    # --skip-if-has-epics remains the caller's opt-in). --reprocess
    # (guarded above) is the operator's override for both.
    enforce_processed = bool(workload) and not opts.reprocess and \
        workload.get("source", {}).get("skip_policy") == "processed-label"
    enforce_child_epics = bool(workload) and not opts.reprocess and \
        workload.get("source", {}).get("skip_policy") == "child-epics"
    for issue in issues:
        key = issue["key"]
        # The cheap skip runs before the door checks: an issue this run
        # would not process must not abort the batch on a label mismatch
        # (processed-label above). The child-epics check below skips on a
        # FAILED lookup — a broken Jira answer is treated as "might have
        # epics", erring away from re-decomposing a done strategy; the
        # run reports the skip and the operator re-runs (or --reprocess).
        if enforce_processed:
            plabel = workload["source"].get("processed_label")
            if plabel and plabel in (issue["fields"].get("labels") or []):
                print(f"Skipped {key}: already processed ({plabel})",
                      file=sys.stderr)
                processed_skipped += 1
                continue
        # Door checks (ADR 0166) run in the selection loop so a mismatch
        # fails the fetch before any strategy artifact or ID is published.
        _check_intake(issue, workload)
        # Attachment availability: under content mode attachment a
        # missing attachment SKIPS the ticket (ADR 0166: "a missing
        # attachment means skip"), exactly like the other policy skips —
        # one unhealthy ticket must not abort a batch of healthy ones.
        # The ADR-conformance audit caught this aborting the batch.
        if workload:
            mode = workload.get("source", {}).get("content", "combined")
            if mode == "attachment" and not _find_strategy_attachment(
                    issue["fields"].get("attachment"), key, workload):
                print(f"Skipped {key}: strategy attachment missing "
                      f"(content mode is attachment for workload "
                      f"{workload.get('id')})", file=sys.stderr)
                attachment_skipped += 1
                continue
        if opts.skip_if_has_epics or enforce_child_epics:
            try:
                has_epics = _has_existing_epics(issue, server, user, token)
            except (JiraReadError, ValueError, OSError, http.client.HTTPException) as e:
                print(f"WARNING: Skipped {key}: could not check existing epics: "
                      f"{safe_error_message(e)}", file=sys.stderr)
                failed_checks += 1
                continue
            if has_epics:
                print(f"Skipped {key}: already has linked epics", file=sys.stderr)
                skipped += 1
                continue
        selected.append(issue)

    if processed_skipped:
        print(f"Skipped {processed_skipped} already-processed strategies",
              file=sys.stderr)
    if skipped:
        print(f"Skipped {skipped} strategies with existing epics", file=sys.stderr)
    if failed_checks:
        print(f"Skipped {failed_checks} strategies because existing epics "
              "could not be checked", file=sys.stderr)
        if not selected:
            raise JiraReadError(
                "No strategies fetched and some existing-epic checks failed.")
    if attachment_skipped:
        print(f"Skipped {attachment_skipped} strategies with missing "
              "attachments", file=sys.stderr)

    # Skip accounting is data, not stderr chatter (jctanner E8): a batch
    # where every strategy skipped would otherwise look like a green
    # `total: 0` report forever. The run report picks this up; writing
    # only on skips (and clearing otherwise) keeps a stale file from an
    # earlier run leaking into the next report. Download failures are
    # their own category (AISDLC-991 WI-01, qodo review): a transport
    # failure is not a missing attachment, and the report must not send
    # an operator hunting a phantom missing file.
    download_failed = 0
    skips = {"processed_label": processed_skipped,
             "existing_epics": skipped,
             "uncheckable_epics": failed_checks,
             "missing_attachment": attachment_skipped,
             "download_failed": download_failed}
    os.makedirs("tmp", exist_ok=True)
    from state import FETCH_SKIPS_PATH
    skips_path = FETCH_SKIPS_PATH
    # Write the strategy files. A per-ticket content failure skips that
    # ONE ticket (jctanner round-3 F2): one unhealthy attachment must not
    # abort a batch of healthy ones before the IDs file is published.
    for issue in selected[:]:
        key = issue["key"]
        try:
            if workload is not None:
                _write_strategy(issue, server=server, user=user,
                                token=token, workload=workload)
            else:
                _write_strategy(issue, server=server, user=user, token=token)
        except AttachmentDownloadError as e:
            print(f"Skipped {key}: {e}", file=sys.stderr)
            selected.remove(issue)
            download_failed += 1
            skips["download_failed"] = download_failed
            continue
        except SourceContentError as e:
            print(f"Skipped {key}: {e}", file=sys.stderr)
            selected.remove(issue)
            attachment_skipped += 1
            skips["missing_attachment"] = attachment_skipped
            continue
        print(f"Fetched {key}: {issue['fields'].get('summary', '')[:60]}",
              file=sys.stderr)

    if download_failed:
        print(f"Skipped {download_failed} strategies with attachment "
              "download failures", file=sys.stderr)

    # The skip accounting is written AFTER the write loop so per-ticket
    # content failures land in it too (jctanner round-3 F2).
    if any(skips.values()):
        with open(skips_path, "w") as f:
            yaml.dump(skips, f, default_flow_style=False, sort_keys=True)
    elif os.path.exists(skips_path):
        os.remove(skips_path)

    ids_dir = os.path.dirname(opts.ids_file) or "."
    os.makedirs(ids_dir, exist_ok=True)
    ids_tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=ids_dir,
                                         prefix=".strategy-ids-", delete=False) as f:
            ids_tmp = f.name
            for issue in selected:
                f.write(f"{issue['key']}\n")
        os.replace(ids_tmp, opts.ids_file)
    finally:
        if ids_tmp is not None and os.path.exists(ids_tmp):
            os.unlink(ids_tmp)

    print(f"Fetched {len(selected)} strategies", file=sys.stderr)
    if not selected:
        print("No work to decompose.", file=sys.stderr)


def cmd_fetch_one(args):
    import argparse
    parser = argparse.ArgumentParser(prog="fetch_strategy.py fetch-one")
    parser.add_argument("key", help="source issue ID")
    parser.add_argument("--reprocess", action="store_true",
                        help="fetch even though the issue carries the "
                             "workload's processed label")
    # parse_known_args keeps the pre-ADR tolerance: callers (and the
    # dispatch harness) may append extra flags without this command
    # failing on a usage error it never made before. The no-arguments
    # case keeps the old exit contract too (usage on stderr, exit 1 —
    # argparse's bare-usage exit is 2).
    if not args:
        parser.print_usage(sys.stderr)
        raise SystemExit(1)
    opts, _extra = parser.parse_known_args(args)
    server, user, token = require_env()
    if not all([server, user, token]):
        raise JiraReadError("JIRA_SERVER, JIRA_USER, and JIRA_TOKEN must be set.")
    issue = _fetch_issue(server, user, token, opts.key)
    if not issue:
        raise JiraReadError(f"Jira did not return strategy {opts.key}.")
    # Every terminal fetch-one failure leaves a refusal marker
    # (jctanner E8): door checks, an unclaimed (project, issue_type)
    # pair, and download failures are as terminal as the skip-policy
    # refusals — without a marker the FETCH wave polls a strategy file
    # that will never appear. Transport failures fetching the issue
    # itself keep their retry semantics and are not marked.
    try:
        # skip_policy (ADR 0166) applies to explicit IDs too: an already
        # processed issue is not re-fetched unless the caller insists.
        workload = _current_workload()
        if workload is None:
            workload = _auto_select_workload(issue)
        # Content-mode attachment with a missing attachment is a terminal
        # skip (ADR 0166) — the refusal marker stops the wave instead of
        # leaving the dispatcher polling a file that will never exist.
        if workload and workload.get("source", {}).get("content",
                                                       "combined") == "attachment" \
                and not _find_strategy_attachment(
                    issue["fields"].get("attachment"), opts.key, workload):
            _write_fetch_refusal(
                opts.key,
                f"{opts.key}: strategy attachment missing (content mode is "
                f"attachment for workload {workload.get('id')}) — skip")
            raise SystemExit(
                f"{opts.key}: strategy attachment missing (content mode is "
                f"attachment for workload {workload.get('id')})")
        _guard_reprocess(opts.reprocess, key=opts.key)

        def _refuse(message):
            # A refusal is a TERMINAL outcome for the wave (qodo #3): the
            # dispatcher's file-based check reads the marker instead of
            # polling for a strategy file that will never appear.
            _write_fetch_refusal(opts.key, message)
            raise SystemExit(message)

        if workload and not opts.reprocess:
            src = workload.get("source", {})
            plabel = src.get("processed_label")
            if (src.get("skip_policy") == "processed-label" and plabel
                    and plabel in (issue["fields"].get("labels") or [])):
                _refuse(f"{opts.key}: already processed ({plabel}); pass "
                        "--reprocess to fetch it again")
            if src.get("skip_policy") == "child-epics":
                if _has_existing_epics(issue, server, user, token):
                    _refuse(f"{opts.key}: already has linked epics "
                            "(skip_policy: child-epics); pass --reprocess to "
                            "fetch it anyway")
        if workload is not None:
            path = _write_strategy(issue, server=server, user=user,
                                   token=token, workload=workload)
        else:
            path = _write_strategy(issue, server=server, user=user,
                                   token=token)
    except SystemExit as e:
        # Message-shaped exits (door checks, refusals, download
        # failures) get the marker; integer-code exits are not ticket
        # outcomes. Explicit refusal writes above are idempotent.
        if isinstance(e.code, str) and e.code:
            _write_fetch_refusal(opts.key, e.code)
        raise
    except ValueError as e:
        # An unclaimed (project, issue_type) pair or a registry that
        # cannot load — fail-closed and terminal for this ticket.
        _write_fetch_refusal(opts.key, str(e))
        raise
    except SourceContentError as e:
        # Per-ticket content failure: terminal for THIS ticket — the
        # marker stops the wave; the batch path skips instead (F2).
        _write_fetch_refusal(opts.key, str(e))
        raise SystemExit(str(e))
    _clear_fetch_refusal(opts.key)
    print(path)


COMMANDS = {
    "fetch": cmd_fetch,
    "fetch-one": cmd_fetch_one,
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(f"Commands: {', '.join(COMMANDS)}", file=sys.stderr)
        sys.exit(1)
    try:
        COMMANDS[sys.argv[1]](sys.argv[2:])
    except (JiraReadError, OSError, ValueError, http.client.HTTPException) as e:
        print(f"ERROR: Fetch failed: {safe_error_message(e)}", file=sys.stderr)
        if sys.argv[1] == "fetch":
            print("Fetch aborted; no IDs file published.", file=sys.stderr)
        print("Stop this run and report the failure. Check Jira access and the "
              "reported error, then retry the same command with its checks enabled.\n"
              "Do not continue with saved IDs or strategy artifacts.",
              file=sys.stderr)
        sys.exit(1)
