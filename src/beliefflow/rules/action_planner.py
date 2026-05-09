"""
Rule-based action planner for split planner mode.
"""

from __future__ import annotations

from ..core.schemas import (
    ActionPlannerInput,
    ActionPlannerOutput,
    PlannerInput,
)
from .planner import RulePlanner


class RuleActionPlanner:
    """High-frequency deterministic action policy."""

    def __init__(self):
        self._delegate = RulePlanner()

    def plan(self, input: ActionPlannerInput) -> ActionPlannerOutput:
        nav = input.navigation_plan
        preferred_anchor = None
        if nav is not None:
            preferred_anchor = nav.preferred_exit_label or nav.target_door_label
        if preferred_anchor is not None and preferred_anchor in input.available_jump_targets:
            return ActionPlannerOutput(
                action=f"JumpTo({preferred_anchor})",
                expected={
                    "room_change": nav.mode == "navigate_to_room",
                    "new_objects": True,
                },
                reasoning="follow harness preferred exit",
            )

        legacy_input = PlannerInput(
            task_goal=input.task_goal,
            agent_position=input.agent_position,
            agent_facing=input.agent_facing,
            agent_room_id=input.agent_room_id,
            step=input.step,
            remaining_steps=input.remaining_steps,
            observed_objects=input.observed_objects,
            node_coverage=0.0,
            available_jump_targets=input.available_jump_targets,
            known_uncrossed_gates=input.known_uncrossed_gates,
            gates_on_cooldown=input.gates_on_cooldown,
            belief_diff_narrative=input.belief_diff_narrative,
            runtime_outputs=input.runtime_outputs,
            active_waypoint_summary=input.active_waypoint_summary,
            waypoints_on_cooldown=input.waypoints_on_cooldown,
            loop_detected=input.loop_detected,
            loop_summary=input.loop_summary,
        )
        out = self._delegate.plan(legacy_input)
        return ActionPlannerOutput(
            action=out.action,
            expected=out.expected,
            reasoning=out.reasoning,
        )
