"""The review prompt cites the decompose prompt's DAG construction rules by number range.

decompose-agent.md numbers its rules under group headings (Epic Boundary Rules, Investigation Edges, ...);
review-agent.md tells the reviewer to "verify each edge against the DAG construction rules (boundary rules 1-2,
investigation edges 3-4, ...)" and to flag a "missing rule-mandated AC (rules 23-25)". When a rule is added or
merged in decompose-agent.md, those ranges must follow; otherwise the reviewer checks the wrong rules (with stale
ranges, rule 23, the rollback / feature-flag AC, was never in the reviewer's AC range).
"""

import re
from pathlib import Path

PROMPTS = Path(__file__).resolve().parent.parent / "skills" / "epic-decompose" / "prompts"

# review-agent.md wording -> decompose-agent.md group heading
GROUPS = {
    "boundary rules": "Epic Boundary Rules",
    "investigation edges": "Investigation Edges",
    "implementation type ordering": "Implementation Type Ordering",
    "implementation edges": "Implementation → Implementation Edges",
    "external dependency edges": "External Dependency Edges",
    "generation rules": "Epic Generation Rules",
    "AC rules": "Acceptance Criteria Rules",
}


def decompose_ranges():
    text = (PROMPTS / "decompose-agent.md").read_text()
    ranges, current = {}, None
    for line in text.splitlines():
        h = re.match(r"^#{1,6}\s+(.*\S)\s*$", line)   # any heading ends the current rule group
        if h:
            current = h.group(1)
            continue
        n = re.match(r"^(\d+)\.\s", line)
        if n and current in GROUPS.values():
            lo, hi = ranges.get(current, (int(n.group(1)), int(n.group(1))))
            ranges[current] = (min(lo, int(n.group(1))), max(hi, int(n.group(1))))
    return ranges


def test_review_dag_rule_ranges_match_decompose_numbering():
    review = (PROMPTS / "review-agent.md").read_text()
    m = re.search(r"DAG construction rules \(([^)]*)\)", review)
    assert m, "review-agent.md no longer cites the DAG construction rule ranges"
    cited = dict(re.findall(r"([A-Za-z][A-Za-z ]*?) (\d+-\d+)", m.group(1)))
    actual = decompose_ranges()
    assert set(cited) == set(GROUPS), f"unexpected groups cited: {sorted(cited)}"
    for name, heading in GROUPS.items():
        lo, hi = actual[heading]
        assert cited[name] == f"{lo}-{hi}", f"{name}: review cites {cited[name]}, decompose numbers {lo}-{hi}"


def test_review_mandated_ac_range_matches_decompose_numbering():
    review = (PROMPTS / "review-agent.md").read_text()
    m = re.search(r"missing rule-mandated AC \(rules (\d+-\d+)\)", review)
    assert m, "review-agent.md no longer cites the mandated-AC rule range"
    lo, hi = decompose_ranges()["Acceptance Criteria Rules"]
    assert m.group(1) == f"{lo}-{hi}"
