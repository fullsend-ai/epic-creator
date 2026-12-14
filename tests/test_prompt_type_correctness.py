"""Criterion 4 (Type Correctness) of the review prompt and its handler in the revise prompt agree.

An epic that lists an Investigation it is unaffected by is flagged under Criterion 4 with a
remove-together remedy (edge, gated_by/gate_failure_impact, DAG arrow). The issue must be recorded
once so the same edge cannot zero Criterion 2 as well, the revise prompt must carry a handler for
that remedy (removing only the edge leaves gated_by outside dependencies), and the
informational-Investigation misclassification must name its severity label (issue #135).
"""

import re
from pathlib import Path

PROMPTS = Path(__file__).resolve().parent.parent / "skills" / "epic-decompose" / "prompts"


def _section(text, heading):
    m = re.search(rf"^#+\s+{re.escape(heading)}.*?$(.*?)(?=^#+\s)", text, re.M | re.S)
    assert m, f"no section {heading!r}"
    return m.group(1)


def test_review_criterion4_records_stale_edge_once():
    crit4 = _section((PROMPTS / "review-agent.md").read_text(), "Criterion 4: Type Correctness")
    assert "Flag that dependency (major issue) and record it once, under this criterion" in crit4


def test_review_criterion4_informational_investigation_is_critical():
    review = (PROMPTS / "review-agent.md").read_text()
    crit4 = _section(review, "Criterion 4: Type Correctness")
    assert "informational (Rule 4): that is a misclassification (critical, per Step 2)" in crit4
    # Step 2 is what makes "critical" the consistent label.
    assert re.search(r"^- \*\*Critical\*\*:.*epic type fundamentally wrong", review, re.M)


def test_revise_type_correctness_handles_remove_together_remedy():
    section = _section((PROMPTS / "revise-agent.md").read_text(), "Type Correctness issues")
    bullet = next((line for line in section.splitlines()
                   if line.startswith("- **Unaffected epic lists an Investigation**")), None)
    assert bullet, "revise-agent.md Type Correctness has no handler for an unaffected epic"
    for term in ("dependencies", "gated_by", "gate_failure_impact", "Dependency DAG"):
        assert term in bullet, f"handler does not mention {term!r}"


def test_revise_handler_preserves_gate_on_a_different_investigation():
    section = _section((PROMPTS / "revise-agent.md").read_text(), "Type Correctness issues")
    bullet = next(line for line in section.splitlines()
                  if line.startswith("- **Unaffected epic lists an Investigation**"))
    # Clearing is conditional on gated_by naming the removed Investigation ...
    assert "only when `gated_by` names that removed Investigation" in bullet
    # ... and a valid gate on another Investigation is kept.
    assert "preserve `gated_by` and `gate_failure_impact`" in bullet
