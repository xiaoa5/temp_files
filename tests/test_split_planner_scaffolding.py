from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from beliefflow.core.schemas import (
    ActionPlannerInput,
    ActionPlannerOutput,
    ExpectedEvidence,
    NavigationPlan,
    ObservedObjectSummary,
    WaypointPlannerInput,
    WaypointPlannerOutput,
)
from beliefflow.core.state import SharedState


def test_shared_state_has_split_scaffolding_defaults():
    state = SharedState()
    assert state.planner_mode == "legacy"
    assert state.room_state == "bootstrap_room"
    assert state.door_label_observations == []
    assert state.door_hypotheses == {}
    assert state.door_instances == {}
    assert state.active_navigation_plan is None


def test_waypoint_and_action_split_schemas_round_trip():
    waypoint_input = WaypointPlannerInput(
        task_goal="Reach full coverage",
        step=4,
        remaining_steps=16,
        agent_position=[3, 5],
        agent_facing="east",
        agent_room_id=1,
        room_state="navigate_to_room",
        room_state_reason="Room 2 is the current target.",
        visited_room_ids=[1],
        total_rooms=3,
        room_gate_graph={1: ["red door"]},
        gate_room_graph={"red door": [1, 2]},
        known_uncrossed_gates=["red door"],
        gate_potentials={"red door": 0.9},
        active_waypoint_type="room",
        active_waypoint_target="2",
        waypoint_replan_reason="Entered a new room boundary.",
    )
    assert waypoint_input.room_state == "navigate_to_room"

    waypoint_output = WaypointPlannerOutput(
        decision="replace",
        waypoint_type="door",
        waypoint_target="door:d17",
        reasoning="Use the bridge door toward room 2.",
    )
    assert waypoint_output.decision == "replace"

    nav = NavigationPlan(
        mode="navigate_to_room",
        current_room_id=1,
        target_room_id=2,
        target_door_id="door:d17",
        room_path=[1, 2],
        next_room_id=2,
        preferred_exit_door_id="door:d17",
        status_summary="Take the known bridge to room 2.",
    )

    action_input = ActionPlannerInput(
        task_goal="Reach full coverage",
        step=4,
        remaining_steps=16,
        agent_position=[3, 5],
        agent_facing="east",
        agent_room_id=1,
        room_state="navigate_to_room",
        observed_objects=[
            ObservedObjectSummary(
                name="red door",
                position=[4, 5],
                room_id=1,
                is_gate=True,
                confidence=0.95,
            )
        ],
        available_jump_targets=["red door"],
        active_waypoint_type="door",
        active_waypoint_target="door:d17",
        navigation_plan=nav,
    )
    assert action_input.navigation_plan is not None
    assert action_input.navigation_plan.target_door_id == "door:d17"

    action_output = ActionPlannerOutput(
        action="JumpTo(red door)",
        expected=ExpectedEvidence(room_change=True, new_objects=False),
        reasoning="The visible red door is the current execution anchor.",
    )
    assert action_output.expected.room_change is True
