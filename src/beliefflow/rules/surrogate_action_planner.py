"""
Local surrogate action planner for split mode.

This planner is intentionally simple. The controller still owns deterministic
navigation overrides; the surrogate mainly supplies a stronger local room-scan
policy than the baseline rule planner when no live LLM is available.
"""

from __future__ import annotations

from ..core.schemas import (
    ActionPlannerInput,
    ActionPlannerOutput,
    ExpectedEvidence,
)


class SurrogateActionPlanner:
    """High-frequency surrogate policy for local scanning and bridge following."""

    def plan(self, input: ActionPlannerInput) -> ActionPlannerOutput:
        observed_map = {obj.name: obj for obj in input.observed_objects}
        nav = input.navigation_plan

        preferred_anchor = None
        if nav is not None:
            preferred_anchor = nav.preferred_exit_label or nav.target_door_label
        if preferred_anchor is not None and preferred_anchor in input.available_jump_targets:
            return ActionPlannerOutput(
                action=f"JumpTo({preferred_anchor})",
                expected=ExpectedEvidence(
                    room_change=(nav.mode == "navigate_to_room"),
                    new_objects=True,
                ),
                reasoning="follow the harness-preferred doorway anchor",
            )

        if (
            nav is not None
            and nav.target_candidate_label is not None
            and nav.target_candidate_label in input.available_jump_targets
        ):
            return ActionPlannerOutput(
                action=f"JumpTo({nav.target_candidate_label})",
                expected=ExpectedEvidence(room_change=False, new_objects=True),
                reasoning="reacquire the unresolved gate candidate while it is visible",
            )

        visible_non_gates = [
            name for name in input.available_jump_targets
            if not observed_map.get(name, None) or not observed_map[name].is_gate
        ]
        if visible_non_gates:
            target = max(
                visible_non_gates,
                key=lambda name: (
                    self._distance(input.agent_position, observed_map.get(name).position),
                    name,
                ),
            )
            return ActionPlannerOutput(
                action=f"JumpTo({target})",
                expected=ExpectedEvidence(room_change=False, new_objects=True),
                reasoning="use the farthest visible non-gate anchor to expand local room coverage",
            )

        if input.loop_detected:
            return ActionPlannerOutput(
                action="MoveForward()",
                expected=ExpectedEvidence(room_change=False, new_objects=True),
                reasoning="break a local scan loop by changing vantage point",
            )

        return ActionPlannerOutput(
            action="Rotate(90)",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
            reasoning="no good local anchor is visible, so rotate to reveal new structure",
        )

    @staticmethod
    def _distance(agent_position: list[int], position: list[int] | None) -> int:
        if position is None:
            return -1
        return (
            abs(int(position[0]) - int(agent_position[0]))
            + abs(int(position[1]) - int(agent_position[1]))
        )
