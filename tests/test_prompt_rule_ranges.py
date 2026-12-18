"""The review policy cites the decompose policy's DAG construction rules by number range.

ADR 0166 moved the numbered rules from the prompts into the workload policy:
workloads/policies/rhai/v1/decompose.md numbers its rules under group headings (Epic Boundary Rules,
Investigation Edges, ...); review.md tells the reviewer to "verify each edge against the DAG construction
rules (boundary rules 1-2, investigation edges 3-4, ...)" and to flag a "missing rule-mandated AC (rules
23-25)". When a rule is added or merged in the decompose policy, those ranges must follow; otherwise the
reviewer checks the wrong rules (with stale ranges, rule 23, the rollback / feature-flag AC, was never in
the reviewer's AC range). The review policy also cites single rules by number ("(rule 10)", "Rule 25 ...");
those must still name the rule they mean.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
POLICIES = REPO / "workloads" / "policies" / "rhai" / "v1"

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

# Every rule review-agent.md cites by its own number -> terms that rule's text in decompose-agent.md contains.
# A renumbering in decompose-agent.md breaks the match; a new single-rule citation must be added here.
# Rules 3 and 4 are cited by Criterion 4's gated_by guidance (PR #77); rule 6 by Criterion 2's onboarding-edge
# check, rules 19 and 22 by Criterion 4's rule-mandated Investigations.
CITED_RULES = {
    3: ("Investigation", "affected Implementations"),
    4: ("informational",),
    6: ("repo-onboarding", "general implementation", "serial"),
    7: ("license-validation", "repo-onboarding", "parallel"),
    8: ("license-validation", "konflux-onboarding", "parallel"),
    10: ("konflux-onboarding", "general implementation", "parallel"),
    11: ("docs-authoring",),
    13: ("configuration references",),
    19: ("Safety-critical", "fail-mode Investigation", "security Investigation"),
    22: ("validation Investigation",),
    25: ("build pipeline green",),
}


def decompose_rules():
    """{group heading: {rule number: rule text}} for the numbered rules under the GROUPS headings."""
    text = (POLICIES / "decompose.md").read_text()
    groups, current = {}, None
    for line in text.splitlines():
        h = re.match(r"^#{1,6}\s+(.*\S)\s*$", line)   # any heading ends the current rule group
        if h:
            current = h.group(1)
            continue
        n = re.match(r"^(\d+)\.\s", line)
        if n and current in GROUPS.values():
            groups.setdefault(current, {})[int(n.group(1))] = line
    missing = set(GROUPS.values()) - set(groups)
    assert not missing, f"decompose.md has no numbered rules under {sorted(missing)} (heading renamed?)"
    return groups


def decompose_ranges():
    return {g: (min(rules), max(rules)) for g, rules in decompose_rules().items()}


def test_review_dag_rule_ranges_match_decompose_numbering():
    review = (POLICIES / "review.md").read_text()
    m = re.search(r"DAG construction rules \(([^)]*)\)", review)
    assert m, "review.md no longer cites the DAG construction rule ranges"
    cited = dict(re.findall(r"([A-Za-z][A-Za-z ]*?) (\d+-\d+)", m.group(1)))
    actual = decompose_ranges()
    assert set(cited) == set(GROUPS), f"unexpected groups cited: {sorted(cited)}"
    for name, heading in GROUPS.items():
        lo, hi = actual[heading]
        assert cited[name] == f"{lo}-{hi}", f"{name}: review cites {cited[name]}, decompose numbers {lo}-{hi}"


def test_review_mandated_ac_range_matches_decompose_numbering():
    review = (POLICIES / "review.md").read_text()
    m = re.search(r"missing rule-mandated AC \(rules (\d+-\d+)\)", review)
    assert m, "review.md no longer cites the mandated-AC rule range"
    lo, hi = decompose_ranges()["Acceptance Criteria Rules"]
    assert m.group(1) == f"{lo}-{hi}"


def test_review_single_rule_citations_name_the_cited_rule():
    review = (POLICIES / "review.md").read_text()
    cited = {int(n) for group in re.findall(r"\b[Rr]ules? (\d+(?:, \d+)*)(?![\d-])", review)
             for n in group.split(", ")}
    assert cited, "review.md no longer cites single rules by number"
    unchecked = cited - set(CITED_RULES)
    assert not unchecked, f"review.md cites rules {sorted(unchecked)}; add them to CITED_RULES"
    rules = {n: text for group in decompose_rules().values() for n, text in group.items()}
    for n, terms in CITED_RULES.items():
        assert n in rules, f"decompose.md has no rule {n}"
        text = rules[n].replace("`", "")
        for term in terms:
            assert term.lower() in text.lower(), f"rule {n} no longer mentions {term!r}: {rules[n][:120]}"
