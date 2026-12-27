"""Shared Jira API, ADF conversion, and content processing utilities.

Used by both submit.py (standard) and split_submit.py (split submissions).

Environment variables:
    JIRA_SERVER  Jira server URL (e.g. https://mysite.atlassian.net)
    JIRA_USER    Jira username/email
    JIRA_TOKEN   Jira API token
"""

import base64
import email.utils
import errno
import http.client
import json
import os
import random
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlparse


class JiraReadError(RuntimeError):
    """A Jira read could not safely establish whether work may proceed."""


class JiraConfigError(ValueError):
    """Invalid Jira configuration with a safe, actionable explanation."""


def safe_error_message(error):
    """Describe known failures without exposing URLs or raw exception payloads."""
    if isinstance(error, (JiraReadError, JiraConfigError)):
        return str(error)
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, urllib.error.URLError):
        reason = error.reason
        cause = type(reason).__name__ if isinstance(reason, Exception) else "unknown cause"
        return f"Network error ({cause})"
    if isinstance(error, json.JSONDecodeError):
        return "Invalid JSON response"
    if (isinstance(error, OSError) and isinstance(error.errno, int)
            and error.errno in errno.errorcode):
        return f"{os.strerror(error.errno)} ({errno.errorcode[error.errno]})"
    return type(error).__name__


# ─── HTTP Layer ───────────────────────────────────────────────────────────────

def make_request(url, user, token, body=None, method=None):
    """HTTP request with Basic Auth. Returns parsed JSON or None for 204."""
    credentials = base64.b64encode(f"{user}:{token}".encode()).decode()
    headers = {
        "Authorization": f"Basic {credentials}",
        "Accept": "application/json",
    }
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=60) as resp:
        if resp.status == 204:
            return None
        resp_body = resp.read()
        if not resp_body:
            return None
        return json.loads(resp_body)


def api_call(server, path, user, token, body=None, method=None):
    """Build full URL and call make_request."""
    url = f"{server.rstrip('/')}/rest/api/3{path}"
    return make_request(url, user, token, body, method)


_MAX_ATTEMPTS = 6
_MAX_RETRY_AFTER = 120
_TRANSIENT_HTTP = {429, 500, 502, 503, 504}


def _retry_delay(attempt, headers):
    """Use Jira's delay when supplied, otherwise 2, 4, 8, 16, 32s plus jitter."""
    value = headers.get("retry-after", "").strip()
    if value:
        try:
            if value.isascii() and value.isdigit():
                return max(1, int(value))
            when = email.utils.parsedate_to_datetime(value)
            if when.tzinfo is not None:
                return max(1, when.timestamp() - time.time())
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    base = 2 ** min(attempt, 5)
    return base + random.uniform(0, base * 0.2)


def _request_ids(headers):
    # Only log short identifier values, never arbitrary headers or error text.
    names = ("atl-traceid", "x-arequestid", "x-request-id")
    return "".join(
        f" {name}={headers[name]}" for name in names
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", headers.get(name, ""))
    )


def _with_retries(operation, request, *, max_attempts=_MAX_ATTEMPTS,
                  retry_ambiguous=True, reconcile=None):
    """Retry transient errors. Only a 429 unambiguously rejects a write."""
    if max_attempts < 1:
        raise ValueError("At least one Jira request attempt is required")
    for attempt in range(1, max_attempts + 1):
        try:
            return request()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            headers = {}
            ambiguous = True
            if isinstance(error, urllib.error.HTTPError):
                if error.code not in _TRANSIENT_HTTP:
                    raise
                ambiguous = error.code != 429
                headers = {k.lower(): v for k, v in (error.headers or {}).items()}
            context = (f"  Jira {operation} attempt {attempt}/{max_attempts}"
                       f"{_request_ids(headers)}: {safe_error_message(error)}")
            if ambiguous and not retry_ambiguous:
                print(f"{context}, outcome unknown, not retrying", file=sys.stderr)
                raise
            if attempt == max_attempts:
                print(f"{context}, attempts exhausted", file=sys.stderr)
                raise
            wait = _retry_delay(attempt, headers)
            # Never retry earlier than requested or block a CI job indefinitely.
            if wait > _MAX_RETRY_AFTER:
                print(f"{context}, Retry-After exceeds {_MAX_RETRY_AFTER}s limit",
                      file=sys.stderr)
                raise
            verify = ambiguous and reconcile is not None
            action = "verifying upload" if verify else "retrying"
            print(f"{context}, {action} in {wait:g}s", file=sys.stderr)
            if isinstance(error, urllib.error.HTTPError):
                error.close()
        time.sleep(wait)
        # A failed verification must never trigger another write.
        if verify:
            result = reconcile()
            if result is not None:
                print(f"  Jira {operation} already saved", file=sys.stderr)
                return result
            print(f"  Jira {operation} absent, retrying", file=sys.stderr)


def api_call_with_retry(server, path, user, token, body=None, method=None,
                        max_retries=_MAX_ATTEMPTS, retry_ambiguous=None):
    """max_retries counts total attempts, including the first request."""
    verb = method or ("POST" if body is not None else "GET")
    if retry_ambiguous is None:
        retry_ambiguous = verb in ("GET", "PUT", "DELETE")
    # Keep dynamic path segments and query strings (including JQL) out of logs.
    route = path.partition("?")[0].split("/")
    resources = {"myself", "issue", "issueLink", "attachment", "comment",
                 "search", "jql", "project", "components", "transitions", "createmeta"}
    operation = verb + " /" + "/".join(part for part in route if part in resources)
    return _with_retries(
        operation, lambda: api_call(server, path, user, token, body, method),
        max_attempts=max_retries, retry_ambiguous=retry_ambiguous)


def _validate_server_url(server):
    """Enforce HTTPS scheme to prevent credential leakage (CWE-319)."""
    message = "JIRA_SERVER must be a valid HTTPS URL."
    try:
        parsed = urlparse(server)
    except ValueError:
        raise JiraConfigError(message) from None
    if parsed.scheme != "https" or not parsed.netloc:
        raise JiraConfigError(message)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}"


def require_env():
    """Read and validate Jira env vars. Returns (server, user, token)."""
    server = os.environ.get("JIRA_SERVER")
    user = os.environ.get("JIRA_USER")
    token = os.environ.get("JIRA_TOKEN")
    if server:
        server = _validate_server_url(server)
    return server, user, token


# ─── Jira Operations ─────────────────────────────────────────────────────────

def _guarded_read(server, path, user, token, operation):
    """Read JSON without including credentials or response bodies in errors."""
    try:
        return api_call_with_retry(server, path, user, token)
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise JiraReadError(
            f"{operation} failed: {safe_error_message(e)}.") from None


def verify_jira_auth(server, user, token):
    """Require an active Jira identity; search itself permits anonymous access."""
    identity = _guarded_read(server, "/myself", user, token,
                             "Jira authentication check")
    if (not isinstance(identity, dict)
            or not isinstance(identity.get("accountId"), str)
            or not identity["accountId"].strip()
            or identity.get("active") is not True):
        raise JiraReadError(
            "Jira authentication check returned no active user identity.")
    return identity["accountId"]


def search_issues_page(server, user, token, jql, *, max_results=50,
                       fields="key", next_page_token=None):
    """Return validated issues and the next token, or fail on ambiguous data."""
    params = {"jql": jql, "maxResults": max_results, "fields": fields}
    if next_page_token is not None:
        params["nextPageToken"] = next_page_token
    data = _guarded_read(server, f"/search/jql?{urlencode(params)}", user,
                         token, "Jira search")
    if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
        raise JiraReadError("Jira search returned a malformed issues list.")
    issues = data["issues"]
    if any(not isinstance(issue, dict)
           or not isinstance(issue.get("key"), str)
           or not issue["key"].strip() for issue in issues):
        raise JiraReadError("Jira search returned an issue without a valid key.")
    is_last = data.get("isLast")
    next_token = data.get("nextPageToken")
    if (not isinstance(is_last, bool)
            or (is_last and next_token)
            or (not is_last and (not isinstance(next_token, str)
                                 or not next_token.strip()))):
        raise JiraReadError("Jira search returned inconclusive pagination.")
    return issues, None if is_last else next_token


def _issue_type_name(issue):
    """Return a confirmed type name from a linked issue or full response."""
    fields = issue.get("fields") if isinstance(issue, dict) else None
    issue_type = fields.get("issuetype") if isinstance(fields, dict) else None
    name = issue_type.get("name") if isinstance(issue_type, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else None


def has_existing_epics(issue, server, user, token):
    """Check linked work with a known strategy included in the same search.

    A successful but empty search can mean anonymous access, not no children.
    Only the strategy by itself in a complete result set establishes that no
    child epics are visible. This cannot prove visibility of every project or
    eliminate Jira search-index delays.
    """
    if not isinstance(issue, dict):
        raise JiraReadError("Cannot check existing epics without a strategy.")
    key = issue.get("key")
    if not isinstance(key, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*-\d+", key):
        raise JiraReadError("Cannot check existing epics without a valid strategy key.")
    fields = issue.get("fields")
    if not isinstance(fields, dict) or not isinstance(fields.get("issuelinks"), list):
        raise JiraReadError(f"Cannot check existing links for {key}.")
    # Legacy Incorporates links block only when their target is an actual Epic.
    for link in fields["issuelinks"]:
        if not isinstance(link, dict) or not isinstance(link.get("type"), dict):
            raise JiraReadError(f"Cannot check malformed existing links for {key}.")
        if link["type"].get("name") != "Incorporates" or "outwardIssue" not in link:
            continue
        linked_issue = link["outwardIssue"]
        linked_key = linked_issue.get("key") if isinstance(linked_issue, dict) else None
        if (not isinstance(linked_key, str)
                or not re.fullmatch(r"[A-Z][A-Z0-9_]*-\d+", linked_key)):
            raise JiraReadError(f"Cannot check malformed incorporated issue for {key}.")
        issue_type = _issue_type_name(linked_issue)
        if not issue_type:
            try:
                full_issue = get_issue(server, user, token, linked_key,
                                       fields=["issuetype"])
            except (OSError, ValueError, http.client.HTTPException) as e:
                raise JiraReadError(
                    f"Cannot determine issue type for {linked_key} incorporated by "
                    f"{key}: {safe_error_message(e)}.") from None
            issue_type = _issue_type_name(full_issue)
        if not issue_type:
            raise JiraReadError(
                f"Cannot determine issue type for {linked_key} incorporated by {key}.")
        if issue_type == "Epic":
            return True

    jql = f"key = {key} OR (parent = {key} AND issuetype = Epic)"
    issues, next_token = search_issues_page(
        server, user, token, jql, max_results=2)
    if any(item["key"] != key for item in issues):
        return True
    if len(issues) == 1 and next_token is None:
        return False
    raise JiraReadError(
        f"Existing-epic search for {key} was empty or incomplete; "
        "expected the known strategy alone in a complete result.")


def get_issue(server, user, token, key, fields=None):
    """GET /rest/api/3/issue/{key}"""
    path = f"/issue/{key}"
    if fields:
        path += f"?fields={','.join(fields)}"
    return api_call_with_retry(server, path, user, token)


def download_attachment(url, user, token, server=None, max_bytes=1_048_576):
    """Download attachment content by direct URL. Returns bytes.

    Raises ValueError if the URL doesn't match the Jira server origin or
    the response exceeds max_bytes (default 1 MB).
    """
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ValueError(f"Refused non-HTTPS URL scheme: {parsed.scheme!r}")
    if server:
        expected = urlparse(server).netloc.lower()
        if parsed.netloc.lower() != expected:
            raise ValueError(
                f"Attachment URL host {parsed.netloc!r} does not match "
                f"Jira server {expected!r}")
    credentials = base64.b64encode(f"{user}:{token}".encode()).decode()
    req = urllib.request.Request(url, headers={
        "Accept": "*/*",
        "X-Atlassian-Token": "no-check",
    })
    # Jira can redirect the download to a signed URL on another host.
    req.add_unredirected_header("Authorization", f"Basic {credentials}")

    def download():
        with urllib.request.urlopen(req, timeout=60) as resp:
            length = resp.headers.get("Content-Length")
            if length and int(length) > max_bytes:
                raise ValueError(
                    f"Attachment too large: {int(length)} bytes "
                    f"(limit {max_bytes})")
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError(
                    f"Attachment too large: >{max_bytes} bytes")
            return data

    return _with_retries("GET attachment", download)


def _check_upload(server, user, token, issue_key, filename, content):
    """After an ambiguous upload, repeat it only if Jira lists no such file."""
    issue = get_issue(server, user, token, issue_key, fields=["attachment"])
    try:
        attachments = issue["fields"]["attachment"]
        if not isinstance(attachments, list):
            raise JiraReadError("Cannot verify Jira attachments after upload.")
        matches = []
        for item in attachments:
            name = item["filename"]
            if not isinstance(name, str) or not name.strip():
                raise JiraReadError("Cannot verify Jira attachment filename.")
            if name == filename:
                matches.append(item)
        if not matches:
            return None
        if len(matches) == 1:
            url = matches[0]["content"]
            if not isinstance(url, str):
                raise JiraReadError("Cannot verify Jira attachment URL.")
            saved = download_attachment(url, user, token,
                                        server=server, max_bytes=len(content))
            if saved == content:
                return matches
    except (KeyError, TypeError, ValueError):
        raise JiraReadError("Cannot verify Jira attachments after upload.") from None
    raise JiraReadError("Conflicting Jira attachment after upload, refusing to retry.")


def add_attachment(server, user, token, issue_key, filename, content):
    """Attach a file to a Jira issue.

    Uses multipart/form-data upload (the Jira attachments API does not
    accept JSON).  content should be bytes or str (str is encoded to UTF-8).
    Returns the parsed JSON response from Jira.
    """
    if isinstance(content, str):
        content = content.encode("utf-8")
    url = f"{server.rstrip('/')}/rest/api/3/issue/{issue_key}/attachments"
    boundary = "----EpicCreatorBoundary"
    body = (
        f"--{boundary}\r\n"
        f"Content-Disposition: form-data; name=\"file\"; "
        f"filename=\"{filename}\"\r\n"
        f"Content-Type: application/x-yaml\r\n"
        f"\r\n"
    ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")

    credentials = base64.b64encode(f"{user}:{token}".encode()).decode()
    req = urllib.request.Request(url, data=body, headers={
        "Authorization": f"Basic {credentials}",
        "Accept": "application/json",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "X-Atlassian-Token": "no-check",
    })

    def upload():
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read())

    try:
        return _with_retries(
            "POST attachment", upload,
            reconcile=lambda: _check_upload(server, user, token, issue_key,
                                            filename, content))
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise JiraReadError(
            f"Attachment upload failed ({safe_error_message(error)})") from None


def get_comments(server, user, token, issue_key):
    """GET all comments for an issue, handling pagination."""
    comments = []
    start_at = 0
    while True:
        path = f"/issue/{issue_key}/comment?startAt={start_at}&maxResults=100"
        data = api_call_with_retry(server, path, user, token)
        batch = data.get("comments", [])
        comments.extend(batch)
        if start_at + len(batch) >= data.get("total", 0):
            break
        start_at += len(batch)
    return comments


def add_comment(server, user, token, issue_key, body_adf):
    """POST a comment with ADF body. Not retried on ambiguous failures
    (503 after the server persisted the comment would duplicate it) —
    the same reason create_issue passes retry_ambiguous=False."""
    path = f"/issue/{issue_key}/comment"
    return api_call_with_retry(server, path, user, token,
                               body={"body": body_adf},
                               retry_ambiguous=False)


def delete_comment(server, user, token, issue_key, comment_id):
    """DELETE a comment by id. A 404 — the comment was already deleted
    elsewhere — is a no-op: the goal state (comment gone) already holds.
    Every other failure propagates."""
    path = f"/issue/{issue_key}/comment/{comment_id}"
    try:
        api_call_with_retry(server, path, user, token, method="DELETE")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise


def delete_attachment(server, user, token, attachment_id):
    """DELETE an attachment by id, with the same semantics as
    delete_comment: retried on transient errors, 404 (already gone) is a
    no-op, every other failure propagates."""
    try:
        api_call_with_retry(server, f"/attachment/{attachment_id}",
                            user, token, method="DELETE")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise


def create_issue(server, user, token, project, issue_type, summary,
                 description_adf, priority, labels=None, components=None,
                 parent_key=None, assignee_id=None, retry_ambiguous=False,
                 extra_fields=None):
    """POST /rest/api/3/issue — returns the created issue key.

    extra_fields: optional {field_id: value} merged into the create body,
    e.g. a configured URL custom field.
    """
    body = {
        "fields": {
            "project": {"key": project},
            "issuetype": {"name": issue_type},
            "summary": summary,
            "description": description_adf,
            "priority": {"name": priority},
        }
    }
    if labels:
        body["fields"]["labels"] = labels
    if components:
        body["fields"]["components"] = [{"name": c} for c in components]
    if parent_key:
        body["fields"]["parent"] = {"key": parent_key}
    if assignee_id:
        body["fields"]["assignee"] = {"accountId": assignee_id}
    for field_id, value in (extra_fields or {}).items():
        body["fields"][field_id] = value
    result = api_call_with_retry(server, "/issue", user, token, body=body,
                                 retry_ambiguous=retry_ambiguous)
    return result["key"]


def update_issue(server, user, token, issue_key, summary, description_adf):
    """PUT to update an existing issue's summary and description."""
    body = {
        "fields": {
            "summary": summary,
            "description": description_adf,
        }
    }
    path = f"/issue/{issue_key}"
    api_call_with_retry(server, path, user, token, body=body, method="PUT")


def add_labels(server, user, token, issue_key, labels):
    """Add labels to an existing issue without removing existing ones."""
    body = {
        "update": {
            "labels": [{"add": label} for label in labels]
        }
    }
    path = f"/issue/{issue_key}"
    api_call_with_retry(server, path, user, token, body=body, method="PUT")


def remove_labels(server, user, token, issue_key, labels):
    """Remove labels from an existing issue without affecting other labels."""
    body = {
        "update": {
            "labels": [{"remove": label} for label in labels]
        }
    }
    path = f"/issue/{issue_key}"
    api_call_with_retry(server, path, user, token, body=body, method="PUT")


def create_issue_link(server, user, token, type_name, inward_key, outward_key):
    """POST /rest/api/3/issueLink"""
    body = {
        "type": {"name": type_name},
        "inwardIssue": {"key": inward_key},
        "outwardIssue": {"key": outward_key},
    }
    # Jira accepts duplicate links. This request carries no comment to duplicate.
    api_call_with_retry(server, "/issueLink", user, token, body=body,
                        retry_ambiguous=True)


def get_transitions(server, user, token, issue_key):
    """GET available transitions for an issue."""
    path = f"/issue/{issue_key}/transitions"
    data = api_call_with_retry(server, path, user, token)
    return data.get("transitions", [])


def do_transition(server, user, token, issue_key, transition_id, fields=None):
    """POST a transition, optionally setting fields (e.g. resolution)."""
    body = {"transition": {"id": transition_id}}
    if fields:
        body["fields"] = fields
    path = f"/issue/{issue_key}/transitions"
    api_call_with_retry(server, path, user, token, body=body)


def transition_issue(server, user, token, issue_key, target_status):
    """Transition an issue to the named target status. Returns True on success."""
    transitions = get_transitions(server, user, token, issue_key)
    match = None
    for t in transitions:
        if t["to"].get("name", "").lower() == target_status.lower():
            match = t
            break
    if not match:
        available = [t["name"] for t in transitions]
        print(f"  WARNING: No '{target_status}' transition found for "
              f"{issue_key}. Available: {available}", file=sys.stderr)
        return False
    do_transition(server, user, token, issue_key, match["id"])
    return True


# ─── ADF Helpers ──────────────────────────────────────────────────────────────

def _adf_doc(content):
    """Wrap content nodes in an ADF document."""
    return {"type": "doc", "version": 1, "content": content}


def _adf_paragraph(text_nodes):
    """Create an ADF paragraph from text nodes."""
    return {"type": "paragraph", "content": text_nodes}


def _adf_text(text, marks=None):
    """Create an ADF text node, optionally with marks."""
    node = {"type": "text", "text": text}
    if marks:
        node["marks"] = marks
    return node


def _adf_heading(level, text_nodes):
    """Create an ADF heading node."""
    return {"type": "heading", "attrs": {"level": level},
            "content": text_nodes}


def _adf_code_block(text, language=""):
    """Create an ADF codeBlock node."""
    node = {"type": "codeBlock", "content": [_adf_text(text)]}
    if language:
        node["attrs"] = {"language": language}
    return node


def _adf_bullet_list(items):
    """Create an ADF bulletList from a list of content node lists."""
    return {
        "type": "bulletList",
        "content": [
            {"type": "listItem", "content": [_adf_paragraph(nodes)]}
            for nodes in items
        ],
    }


def _adf_ordered_list(items):
    """Create an ADF orderedList from a list of content node lists."""
    return {
        "type": "orderedList",
        "content": [
            {"type": "listItem", "content": [_adf_paragraph(nodes)]}
            for nodes in items
        ],
    }


def _adf_rule():
    """Create an ADF horizontal rule."""
    return {"type": "rule"}


def _adf_table(rows, has_header=True):
    """Create an ADF table from rows of cell text lists.

    Each row is a list of cell strings. If has_header, the first row
    uses tableHeader cells; remaining rows use tableCell.
    """
    adf_rows = []
    for row_idx, cells in enumerate(rows):
        is_header = has_header and row_idx == 0
        cell_type = "tableHeader" if is_header else "tableCell"
        adf_cells = []
        for cell_text in cells:
            adf_cells.append({
                "type": cell_type,
                "content": [_adf_paragraph(_parse_inline(cell_text.strip()))],
            })
        adf_rows.append({"type": "tableRow", "content": adf_cells})
    return {"type": "table", "content": adf_rows}


def _parse_inline(text):
    """Parse inline markdown formatting into ADF text nodes with marks.

    Handles: **bold**, *italic*, ~~strike~~, `code`, [text](url)
    """
    nodes = []
    pattern = re.compile(
        r'(\*\*(?P<bold>.+?)\*\*)'
        r'|(\*(?P<italic>.+?)\*)'
        r'|(~~(?P<strike>.+?)~~)'
        r'|(`(?P<code>[^`]+)`)'
        r'|(\[(?P<link_text>[^\]]*)\]\((?P<link_url>[^)]+)\))'
    )
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            nodes.append(_adf_text(text[pos:m.start()]))

        if m.group("bold") is not None:
            nodes.append(_adf_text(m.group("bold"), [{"type": "strong"}]))
        elif m.group("italic") is not None:
            nodes.append(_adf_text(m.group("italic"), [{"type": "em"}]))
        elif m.group("strike") is not None:
            nodes.append(_adf_text(m.group("strike"), [{"type": "strike"}]))
        elif m.group("code") is not None:
            nodes.append(_adf_text(m.group("code"), [{"type": "code"}]))
        elif m.group("link_text") is not None:
            nodes.append(_adf_text(
                m.group("link_text"),
                [{"type": "link",
                  "attrs": {"href": m.group("link_url")}}]
            ))
        pos = m.end()

    if pos < len(text):
        nodes.append(_adf_text(text[pos:]))

    return nodes if nodes else [_adf_text(text)]


def markdown_to_adf(markdown):
    """Convert markdown to Atlassian Document Format.

    Handles: headings, paragraphs, bullet/ordered lists, bold, italic,
    strikethrough, code spans, code blocks, blockquotes, tables,
    horizontal rules, links, and checkboxes (as text).
    """
    lines = markdown.split("\n")
    content = []
    i = 0

    while i < len(lines):
        line = lines[i]

        # Code block
        if line.startswith("```"):
            lang = line[3:].strip()
            code_lines = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1  # skip closing ```
            content.append(_adf_code_block("\n".join(code_lines), lang))
            continue

        # Heading
        heading_match = re.match(r'^(#{1,6})\s+(.*)', line)
        if heading_match:
            level = len(heading_match.group(1))
            text = heading_match.group(2).strip()
            if text:
                content.append(_adf_heading(level, _parse_inline(text)))
            else:
                content.append(_adf_heading(level, [_adf_text("")]))
            i += 1
            continue

        # Horizontal rule
        if re.match(r'^---+\s*$', line):
            content.append(_adf_rule())
            i += 1
            continue

        # Bullet list
        if re.match(r'^[-*]\s', line) or re.match(r'^- \[[ x]\]\s', line):
            items = []
            while i < len(lines) and (re.match(r'^[-*]\s', lines[i]) or
                                       re.match(r'^- \[[ x]\]\s', lines[i])):
                item_text = re.sub(r'^[-*]\s+', '', lines[i])
                items.append(_parse_inline(item_text))
                i += 1
            content.append(_adf_bullet_list(items))
            continue

        # Ordered list
        if re.match(r'^\d+\.\s', line):
            items = []
            while i < len(lines) and re.match(r'^\d+\.\s', lines[i]):
                item_text = re.sub(r'^\d+\.\s+', '', lines[i])
                items.append(_parse_inline(item_text))
                i += 1
            content.append(_adf_ordered_list(items))
            continue

        # Blockquote
        if line.startswith("> ") or line == ">":
            quote_lines = []
            while i < len(lines) and (lines[i].startswith("> ") or
                                       lines[i] == ">"):
                quote_lines.append(re.sub(r'^>\s?', '', lines[i]))
                i += 1
            quote_md = "\n".join(quote_lines)
            inner = markdown_to_adf(quote_md)
            inner_content = inner.get("content", [])
            has_headings = any(n.get("type") == "heading"
                               for n in inner_content)
            if has_headings:
                # ADF blockquotes cannot contain headings, but panels
                # can. Quoted headings originate from Jira panels that
                # were converted to markdown blockquotes on fetch.
                content.append({
                    "type": "panel",
                    "attrs": {"panelType": "info"},
                    "content": inner_content,
                })
            else:
                content.append({
                    "type": "blockquote",
                    "content": inner_content,
                })
            continue

        # Table
        if re.match(r'^\|.+\|', line):
            table_rows = []
            while i < len(lines) and re.match(r'^\|.+\|', lines[i]):
                row_text = lines[i].strip()
                # Skip separator rows (| --- | --- |)
                if re.match(r'^\|[\s\-:|]+\|$', row_text):
                    i += 1
                    continue
                # Split cells, dropping empty first/last from leading/trailing |
                cells = row_text.split("|")
                cells = [c for c in cells[1:-1]]  # drop empty first/last
                table_rows.append(cells)
                i += 1
            if table_rows:
                content.append(_adf_table(table_rows, has_header=True))
            continue

        # Empty line — skip
        if not line.strip():
            i += 1
            continue

        # Paragraph — accumulate consecutive non-empty, non-special lines
        para_lines = []
        while i < len(lines) and lines[i].strip() and \
                not lines[i].startswith("#") and \
                not lines[i].startswith("```") and \
                not re.match(r'^[-*]\s', lines[i]) and \
                not re.match(r'^\d+\.\s', lines[i]) and \
                not re.match(r'^---+\s*$', lines[i]) and \
                not re.match(r'^\|.+\|', lines[i]):
            para_lines.append(lines[i])
            i += 1
        if para_lines:
            text = " ".join(para_lines)
            content.append(_adf_paragraph(_parse_inline(text)))
        else:
            # Safety net: no branch matched and i was not advanced.
            # Treat the line as a standalone paragraph to prevent
            # infinite loops on any unrecognized line format.
            content.append(_adf_paragraph(_parse_inline(line)))
            i += 1

    return _adf_doc(content) if content else \
        _adf_doc([_adf_paragraph([_adf_text("")])])


def text_to_adf_codeblock(text):
    """Wrap raw text in a single ADF codeBlock — for archival comments."""
    return _adf_doc([_adf_code_block(text)])


def text_to_adf_paragraph(text):
    """Wrap text in a simple ADF paragraph — for short status comments."""
    return _adf_doc([_adf_paragraph([_adf_text(text)])])


def archival_comment_adf(header, markdown_body):
    """Build ADF for an archival comment: header paragraph + codeBlock body."""
    return _adf_doc([
        _adf_paragraph(_parse_inline(header)),
        _adf_code_block(markdown_body),
    ])


# ─── ADF → Markdown ──────────────────────────────────────────────────────────

def adf_to_markdown(node, list_depth=0):
    """Convert Atlassian Document Format (ADF) JSON to markdown."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node

    if isinstance(node, list):
        return "".join(adf_to_markdown(item, list_depth) for item in node)

    if not isinstance(node, dict):
        return ""

    node_type = node.get("type", "")
    content = node.get("content", [])
    attrs = node.get("attrs", {})

    if node_type == "doc":
        return adf_to_markdown(content, list_depth)

    if node_type == "text":
        text = node.get("text", "")
        for mark in node.get("marks", []):
            mark_type = mark.get("type", "")
            if mark_type == "strong":
                text = f"**{text}**"
            elif mark_type == "em":
                text = f"*{text}*"
            elif mark_type == "code":
                text = f"`{text}`"
            elif mark_type == "strike":
                text = f"~~{text}~~"
            elif mark_type == "link":
                href = mark.get("attrs", {}).get("href", "")
                text = f"[{text}]({href})"
        return text

    if node_type == "paragraph":
        inner = adf_to_markdown(content, list_depth)
        return f"{inner}\n\n"

    if node_type == "heading":
        level = attrs.get("level", 1)
        inner = adf_to_markdown(content, list_depth)
        return f"{'#' * level} {inner}\n\n"

    if node_type == "bulletList":
        items = adf_to_markdown(content, list_depth)
        return f"{items}\n" if list_depth == 0 else items

    if node_type == "orderedList":
        result = []
        for idx, item in enumerate(content, 1):
            item_text = adf_to_markdown(
                item.get("content", []), list_depth + 1
            ).strip()
            indent = "  " * list_depth
            result.append(f"{indent}{idx}. {item_text}\n")
        return "".join(result) + ("\n" if list_depth == 0 else "")

    if node_type == "listItem":
        item_parts = []
        for child in content:
            child_type = child.get("type", "")
            if child_type in ("bulletList", "orderedList"):
                item_parts.append(adf_to_markdown(child, list_depth + 1))
            else:
                item_parts.append(
                    adf_to_markdown(child, list_depth).strip()
                )
        indent = "  " * list_depth
        first = item_parts[0] if item_parts else ""
        rest = "".join(item_parts[1:])
        return f"{indent}- {first}\n{rest}"

    if node_type == "codeBlock":
        lang = attrs.get("language", "")
        inner = adf_to_markdown(content, list_depth)
        return f"```{lang}\n{inner}\n```\n\n"

    if node_type == "blockquote":
        inner = adf_to_markdown(content, list_depth)
        lines = inner.strip().split("\n")
        quoted = "\n".join(f"> {line}" for line in lines)
        return f"{quoted}\n\n"

    if node_type == "rule":
        return "---\n\n"

    if node_type == "table":
        rows = []
        for row_node in content:
            if row_node.get("type") == "tableRow":
                cells = []
                for cell in row_node.get("content", []):
                    cell_text = adf_to_markdown(
                        cell.get("content", []), list_depth
                    ).strip()
                    cell_text = cell_text.replace("\n", " ")
                    cells.append(cell_text)
                rows.append(cells)
        if not rows:
            return ""
        col_count = max(len(r) for r in rows)
        lines = []
        for i, row in enumerate(rows):
            row += [""] * (col_count - len(row))
            lines.append("| " + " | ".join(row) + " |")
            if i == 0:
                lines.append("| " + " | ".join(["---"] * col_count) + " |")
        return "\n".join(lines) + "\n\n"

    if node_type in ("mediaSingle", "media"):
        return ""

    if node_type == "hardBreak":
        return "\n"

    if node_type == "inlineCard":
        url = attrs.get("url", "")
        return f"[{url}]({url})" if url else ""

    if node_type == "emoji":
        return attrs.get("text", attrs.get("shortName", ""))

    if node_type == "panel":
        inner = adf_to_markdown(content, list_depth)
        lines = inner.strip().split("\n")
        quoted = "\n".join(f"> {line}" for line in lines)
        return f"{quoted}\n\n"

    if node_type == "expand":
        title = attrs.get("title", "")
        inner = adf_to_markdown(content, list_depth)
        header = f"**{title}**\n\n" if title else ""
        return f"{header}{inner}"

    # Fallback: recurse into content
    return adf_to_markdown(content, list_depth)


# ─── Content Processing ──────────────────────────────────────────────────────

def strip_metadata(markdown):
    """Remove artifact metadata and revision notes from RFE markdown.

    Strips content that should not be pushed to Jira:
    - YAML frontmatter (--- delimited block at start of file)
    - Title headings (# RFE-NNN: / # RHAIRFE-NNN: / # STRAT-NNN: / # RHAISTRAT-NNN:)
      — title is in frontmatter and Jira's summary field
    - Legacy inline metadata lines (now in frontmatter):
      **Jira Key**, **Size**, **Split from**, **Priority**, **Source RFE**
    - Legacy revision notes (now in review files):
      ### Revision Notes sections, > *Review note: ...* blockquotes
    - ALL HTML comments (<!-- ... -->) — these are invisible in Jira's
      rendered view and should never be pushed
    """
    # Strip YAML frontmatter if present
    frontmatter_match = re.match(r'^---\s*\n.*?\n---\s*\n', markdown,
                                 re.DOTALL)
    if frontmatter_match:
        markdown = markdown[frontmatter_match.end():]

    # Strip all HTML comments (invisible in Jira rendered view)
    markdown = re.sub(r'<!--.*?-->', '', markdown, flags=re.DOTALL)

    lines = markdown.split("\n")
    result = []
    in_revision_notes = False

    for line in lines:
        # Skip title heading — duplicates Summary
        if re.match(r'^#\s+(RFE-\d+|RHAIRFE-\d+|STRAT-\d+|RHAISTRAT-\d+):',
                    line):
            continue

        # Skip metadata lines (legacy inline format, now in frontmatter)
        if re.match(r'^\*\*(Jira Key|Size|Split from|Priority|'
                    r'Source RFE)\*\*:', line):
            continue

        # Skip review note blockquotes
        if re.match(r'^>\s*\*Review note:', line):
            continue

        # Track revision notes section
        if re.match(r'^###\s+Revision Notes', line):
            in_revision_notes = True
            continue
        if in_revision_notes:
            if re.match(r'^##\s', line):
                in_revision_notes = False
            else:
                continue

        result.append(line)

    # Clean up multiple consecutive blank lines
    cleaned = "\n".join(result)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    return cleaned.strip()


def normalize_for_compare(text):
    """Normalize text to ignore ADF-to-markdown conversion artifacts.

    Handles: curly quotes, non-breaking spaces, carriage returns,
    dash/arrow variants, trailing whitespace, emoji, table alignment,
    and other Unicode normalization differences.
    """
    # Unicode normalize (NFC)
    text = unicodedata.normalize("NFC", text)
    # Carriage returns
    text = text.replace("\r", "")
    # Curly quotes -> straight
    text = text.replace("\u2018", "'").replace("\u2019", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    # Dashes: em dash -> —, en dash -> -  (normalize to ASCII)
    text = text.replace("\u2014", "---").replace("\u2013", "--")
    # Arrows: → -> ->
    text = text.replace("\u2192", "->")
    # Non-breaking space -> regular space
    text = text.replace("\xa0", " ")
    # Collapse multiple spaces to one (table alignment differences)
    text = re.sub(r"  +", " ", text)
    # Strip emoji (Unicode emoji blocks)
    text = re.sub(
        r"[\U0001F600-\U0001F64F\U0001F300-\U0001F5FF"
        r"\U0001F680-\U0001F6FF\U0001F900-\U0001F9FF"
        r"\U00002702-\U000027B0\U0000FE00-\U0000FE0F]", "", text)
    # Normalize table separator rows (varying dash counts)
    text = re.sub(r"-{2,}", "--", text)
    # Strip auto-linked URLs: [url](url) -> url
    text = re.sub(r"\[([^\]]+)\]\(\1/?\.?\)", r"\1", text)
    # Strip zero-width characters
    text = re.sub(r"[\u200b\u200c\u200d\u2060\ufeff]", "", text)
    # Strip trailing whitespace per line
    text = re.sub(r"[ \t]+$", "", text, flags=re.MULTILINE)
    # Collapse multiple blank lines to one
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


