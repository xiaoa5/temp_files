"""
Rule-based waypoint planner for split planner mode.
"""

from __future__ import annotations

from ..core.schemas import WaypointPlannerInput, WaypointPlannerOutput


class RuleWaypointPlanner:
    """Low-frequency deterministic waypoint policy."""

    def plan(self, input: WaypointPlannerInput) -> WaypointPlannerOutput:
        cooldown = set(input.waypoints_on_cooldown)
        if (
            input.active_waypoint_type is not None
            and input.active_waypoint_target is not None
            and not input.waypoint_replan_reason
        ):
            return WaypointPlannerOutput(
                decision="keep",
                reasoning="current waypoint still active",
            )

        if input.room_state in {"bootstrap_room", "search_hidden_frontier"}:
            return WaypointPlannerOutput(
                decision="replace",
                waypoint_type="scan",
                waypoint_target="current_room",
                reasoning=f"{input.room_state} requires local search",
            )

        if input.known_uncrossed_doors:
            door_candidates = [
                door_id for door_id in input.known_uncrossed_doors
                if f"door:{door_id}" not in cooldown
            ]
            if door_candidates:
                best_gate = max(
                    door_candidates,
                    key=lambda door_id: input.door_potentials.get(door_id, 0.0),
                )
                return WaypointPlannerOutput(
                    decision="replace",
                    waypoint_type="door",
                    waypoint_target=best_gate,
                    reasoning="uncrossed bridge door dominates remaining frontier",
                )

        if input.known_uncrossed_gates:
            best_gate = max(
                input.known_uncrossed_gates,
                key=lambda gate_name: input.gate_potentials.get(gate_name, 0.0),
            )
            return WaypointPlannerOutput(
                decision="replace",
                waypoint_type="door",
                waypoint_target=best_gate,
                reasoning="uncrossed bridge door dominates remaining frontier",
            )

        room_candidates = [
            rid for rid in input.visited_room_ids
            if rid != input.agent_room_id
        ]
        if room_candidates:
            best_room = max(
                room_candidates,
                key=lambda rid: input.room_potentials.get(rid, 0.0),
            )
            return WaypointPlannerOutput(
                decision="replace",
                waypoint_type="room",
                waypoint_target=str(best_room),
                reasoning="return to the highest-potential visited room",
            )

        return WaypointPlannerOutput(
            decision="replace",
            waypoint_type="scan",
            waypoint_target="current_room",
            reasoning="default local scan",
        )
