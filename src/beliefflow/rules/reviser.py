"""
Rule-based reviser: simple conflict resolution.

Strategy:
  - For position conflicts: trust the newer observation (overwrite)
  - For facing conflicts: trust the newer observation (overwrite)
  - Low severity: reduce confidence instead of overwriting
"""

from __future__ import annotations
from ..core.schemas import RevisionInput, RevisionOutput, RevisionDecision


class RuleReviser:
    """Simple rule-based conflict resolver."""

    def revise(self, input: RevisionInput) -> RevisionOutput:
        decisions = []

        for conflict in input.conflicts:
            if conflict.severity == "high":
                decisions.append(RevisionDecision(
                    object_name=conflict.object_name,
                    decision="overwrite",
                    reasoning=f"high severity {conflict.conflict_type} conflict, trust new observation",
                ))
            elif conflict.severity == "medium":
                decisions.append(RevisionDecision(
                    object_name=conflict.object_name,
                    decision="overwrite",
                    reasoning=f"medium {conflict.conflict_type} conflict: {conflict.old_value} → {conflict.new_value}",
                ))
            else:
                decisions.append(RevisionDecision(
                    object_name=conflict.object_name,
                    decision="reduce_confidence",
                    reasoning=f"low severity {conflict.conflict_type}, reducing confidence",
                ))

        return RevisionOutput(decisions=decisions)
