"""
Local surrogate waypoint planner for split mode.

This is not a true LLM. It is a deterministic stand-in used when the live
endpoint is unavailable but we still want a stronger controller-facing policy
than the baseline rule planner.
"""

from __future__ import annotations

from ..core.schemas import WaypointPlannerInput, WaypointPlannerOutput


class SurrogateWaypointPlanner:
    """Low-frequency surrogate policy aligned with the current harness design."""

    def plan(self, input: WaypointPlannerInput) -> WaypointPlannerOutput:
        cooldown = set(input.waypoints_on_cooldown)
        current_room_unresolved = input.room_unresolved_candidate_counts.get(
            input.agent_room_id,
            0,
        )

        if (
            input.active_waypoint_type is not None
            and input.active_waypoint_target is not None
            and not input.waypoint_replan_reason
            and not input.navigation_invalid_reason
        ):
            return WaypointPlannerOutput(
                decision="keep",
                reasoning="current waypoint still valid under the current room-state boundary",
            )

        if (
            input.room_state == "navigate_to_room"
            and input.navigation_invalid_reason
            and current_room_unresolved > 0
        ):
            return WaypointPlannerOutput(
                decision="replace",
                waypoint_type="scan",
                waypoint_target="current_room",
                reasoning=(
                    "navigation toward the current room waypoint is invalid, and the current room still "
                    "has unresolved gate candidates, so resume local scan/probe here first"
                ),
            )

        if input.room_state in {"bootstrap_room", "complete_room", "search_hidden_frontier"}:
            return WaypointPlannerOutput(
                decision="replace",
                waypoint_type="scan",
                waypoint_target="current_room",
                reasoning=f"{input.room_state} should keep local room completion active",
            )

        if input.room_state == "navigate_to_room":
            if input.active_waypoint_type in {"door", "room"} and input.active_waypoint_target:
                return WaypointPlannerOutput(
                    decision="keep",
                    reasoning="navigation boundary already has an explicit waypoint target",
                )

            door_candidates = [
                door_id for door_id in input.known_uncrossed_doors
                if f"door:{door_id}" not in cooldown
            ]
            if door_candidates:
                best_door = max(
                    door_candidates,
                    key=lambda door_id: input.door_potentials.get(door_id, 0.0),
                )
                return WaypointPlannerOutput(
                    decision="replace",
                    waypoint_type="door",
                    waypoint_target=best_door,
                    reasoning="resolved uncrossed door dominates the remaining frontier",
                )

            gate_candidates = [
                gate_name for gate_name in input.known_uncrossed_gates
                if f"gate:{gate_name}" not in cooldown
            ]
            if gate_candidates:
                best_gate = max(
                    gate_candidates,
                    key=lambda gate_name: input.gate_potentials.get(gate_name, 0.0),
                )
                return WaypointPlannerOutput(
                    decision="replace",
                    waypoint_type="door",
                    waypoint_target=best_gate,
                    reasoning="visible uncrossed gate is the best bridge to unseen structure",
                )

            room_candidates = [
                rid for rid in input.visited_room_ids
                if rid != input.agent_room_id and f"room:{rid}" not in cooldown
            ]
            if room_candidates:
                best_room = max(
                    room_candidates,
                    key=lambda rid: (
                        input.room_unresolved_candidate_counts.get(rid, 0),
                        input.room_potentials.get(rid, 0.0),
                        -rid,
                    ),
                )
                return WaypointPlannerOutput(
                    decision="replace",
                    waypoint_type="room",
                    waypoint_target=str(best_room),
                    reasoning=(
                        "return to the visited room with the strongest unresolved-candidate/frontier signal "
                        "and resume search there"
                    ),
                )

        return WaypointPlannerOutput(
            decision="replace",
            waypoint_type="scan",
            waypoint_target="current_room",
            reasoning="fall back to local scan",
        )
