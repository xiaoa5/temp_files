from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from beliefflow.core.schemas import (
    ActionPlannerInput,
    ExpectedEvidence,
    NavigationPlan,
    ObservedObjectSummary,
    WaypointPlannerInput,
)
from beliefflow.rules.surrogate_action_planner import SurrogateActionPlanner
from beliefflow.rules.surrogate_waypoint_planner import SurrogateWaypointPlanner


def test_surrogate_waypoint_keeps_complete_room_local_scan():
    planner = SurrogateWaypointPlanner()
    out = planner.plan(
        WaypointPlannerInput(
            step=6,
            remaining_steps=24,
            agent_position=[4, 4],
            agent_facing="north",
            agent_room_id=2,
            room_state="complete_room",
            room_state_reason="stay local after transition",
            visited_room_ids=[1, 2],
            total_rooms=4,
        )
    )
    assert out.decision == "replace"
    assert out.waypoint_type == "scan"
    assert out.waypoint_target == "current_room"


def test_surrogate_waypoint_breaks_stale_room_navigation_when_current_room_has_unresolved_candidate():
    planner = SurrogateWaypointPlanner()
    out = planner.plan(
        WaypointPlannerInput(
            step=14,
            remaining_steps=16,
            agent_position=[8, 8],
            agent_facing="north",
            agent_room_id=3,
            room_state="navigate_to_room",
            room_state_reason="active waypoint targets room 1",
            visited_room_ids=[1, 3],
            total_rooms=4,
            active_waypoint_type="room",
            active_waypoint_target="1",
            waypoint_replan_reason="navigation invalid: no resolved room path",
            navigation_invalid_reason="No resolved room path from room 3 to room 1 is known yet.",
            room_unresolved_candidate_counts={1: 0, 3: 1},
        )
    )
    assert out.decision == "replace"
    assert out.waypoint_type == "scan"
    assert out.waypoint_target == "current_room"


def test_surrogate_waypoint_prefers_room_with_unresolved_candidate_when_replanning_navigation():
    planner = SurrogateWaypointPlanner()
    out = planner.plan(
        WaypointPlannerInput(
            step=9,
            remaining_steps=21,
            agent_position=[4, 4],
            agent_facing="west",
            agent_room_id=3,
            room_state="navigate_to_room",
            room_state_reason="hidden frontier likely remains elsewhere",
            visited_room_ids=[1, 2, 3],
            total_rooms=4,
            room_potentials={1: 0.9, 2: 0.4, 3: 0.2},
            room_unresolved_candidate_counts={1: 0, 2: 1, 3: 0},
            waypoint_replan_reason="navigation invalid: no resolved room path",
            navigation_invalid_reason="No resolved room path from room 3 to room 1 is known yet.",
        )
    )
    assert out.decision == "replace"
    assert out.waypoint_type == "room"
    assert out.waypoint_target == "2"


def test_surrogate_action_prefers_visible_bridge_anchor():
    planner = SurrogateActionPlanner()
    out = planner.plan(
        ActionPlannerInput(
            step=3,
            remaining_steps=27,
            agent_position=[4, 4],
            agent_facing="east",
            agent_room_id=1,
            room_state="navigate_to_room",
            observed_objects=[
                ObservedObjectSummary(
                    name="blue door",
                    position=[6, 4],
                    room_id=1,
                    is_gate=True,
                    confidence=0.9,
                )
            ],
            available_jump_targets=["blue door"],
            navigation_plan=NavigationPlan(
                mode="navigate_to_room",
                current_room_id=1,
                target_door_label="blue door",
                preferred_exit_label="blue door",
                status_summary="cross the blue door",
            ),
        )
    )
    assert out.action == "JumpTo(blue door)"
    assert out.expected == ExpectedEvidence(room_change=True, new_objects=True)


def test_surrogate_action_uses_farthest_visible_non_gate_for_local_scan():
    planner = SurrogateActionPlanner()
    out = planner.plan(
        ActionPlannerInput(
            step=8,
            remaining_steps=22,
            agent_position=[10, 10],
            agent_facing="north",
            agent_room_id=2,
            room_state="complete_room",
            observed_objects=[
                ObservedObjectSummary(
                    name="chair",
                    position=[11, 10],
                    room_id=2,
                    is_gate=False,
                    confidence=0.9,
                ),
                ObservedObjectSummary(
                    name="bookshelf",
                    position=[15, 10],
                    room_id=2,
                    is_gate=False,
                    confidence=0.9,
                ),
            ],
            available_jump_targets=["chair", "bookshelf"],
            navigation_plan=NavigationPlan(
                mode="complete_room",
                current_room_id=2,
                status_summary="finish local room coverage",
            ),
        )
    )
    assert out.action == "JumpTo(bookshelf)"
    assert out.expected.room_change is False
    assert out.expected.new_objects is True
