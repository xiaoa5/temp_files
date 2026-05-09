from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from beliefflow.core.schemas import (
    ActiveWaypoint,
    ActionPlannerInput,
    ActionPlannerOutput,
    ConflictCheckResult,
    ExpectedEvidence,
    ExecuteResult,
    MapUpdateResult,
    NavigationPlan,
    ParserOutput,
    PlannerOutput,
    RevisionOutput,
)
from beliefflow.core.state import AgentPose, DoorHypothesis, DoorInstance, GateCandidate, ObjectBelief, SharedState, StepRecord
from beliefflow.fsm.controller import FSMController


class _StubPlanner:
    def plan(self, input):
        return PlannerOutput(action="Observe()")


class _StubExecutor:
    def execute(self, action_string, state):
        return ExecuteResult(success=True, action_type="observe", feedback="", raw_observation=None)


class _StubParser:
    def parse(self, input):
        return ParserOutput()


class _StubUpdater:
    def update(self, parsed, state):
        return MapUpdateResult()


class _StubChecker:
    def check(self, update_result, state):
        return ConflictCheckResult()


class _StubReviser:
    def revise(self, input):
        return RevisionOutput()


def _make_controller() -> FSMController:
    return FSMController(
        planner=_StubPlanner(),
        executor=_StubExecutor(),
        parser=_StubParser(),
        updater=_StubUpdater(),
        checker=_StubChecker(),
        reviser=_StubReviser(),
        verbose=False,
    )


def test_room_state_starts_in_bootstrap_mode():
    controller = _make_controller()
    state = SharedState()

    controller._reset_episode_memory(state)
    controller._sync_navigation_state(state)

    assert state.room_state == "bootstrap_room"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.mode == "bootstrap_room"


def test_room_becomes_complete_room_after_local_structure_is_known():
    controller = _make_controller()
    state = SharedState()
    state.gate_candidates["gatecand_r1_red_door"] = GateCandidate(
        candidate_id="gatecand_r1_red_door",
        observed_from_room=1,
        position_estimate=[10, 10],
        heading_estimate="on front wall",
        label_posterior={"red door": 1.0},
        seen_count=1,
        last_seen_step=0,
    )
    state.gate_candidates_by_room = {1: ["gatecand_r1_red_door"]}

    controller._reset_episode_memory(state)
    state.gate_candidates["gatecand_r1_red_door"] = GateCandidate(
        candidate_id="gatecand_r1_red_door",
        observed_from_room=1,
        position_estimate=[10, 10],
        heading_estimate="on front wall",
        label_posterior={"red door": 1.0},
        seen_count=1,
        last_seen_step=0,
    )
    state.gate_candidates_by_room = {1: ["gatecand_r1_red_door"]}
    controller._rooms_step_counts = {1: 1}
    controller._sync_navigation_state(state)

    assert state.room_state == "complete_room"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.mode == "complete_room"


def test_entering_unbootstrapped_room_returns_to_bootstrap():
    controller = _make_controller()
    state = SharedState()
    state.agent.room_id = 2

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 2}
    controller._bootstrapped_rooms = {1}
    controller._rooms_step_counts = {2: 1}
    controller._sync_navigation_state(state)

    assert state.room_state == "bootstrap_room"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.current_room_id == 2


def test_hidden_frontier_navigation_returns_to_best_search_room():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.agent.room_id = 3
    state.objects["blue door"] = ObjectBelief(
        name="blue door",
        observed=True,
        room_id=3,
        is_gate=True,
        confidence=0.9,
    )
    state.last_visible_objects = ["blue door"]

    controller._reset_episode_memory(state)
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 3],
        room_a=1,
        room_b=3,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=3,
        canonical_label="blue door",
    )
    controller._visited_rooms = {1, 3}
    controller._bootstrapped_rooms = {1, 3}
    controller._rooms_step_counts = {1: 4, 3: 20}
    controller._gates_seen_per_room = {1: {"blue door"}, 3: {"blue door"}}
    controller._crossed_gate_names = {"blue door"}
    controller._crossed_door_ids = {"door_1"}
    controller._sync_navigation_state(state)

    assert state.room_state == "navigate_to_room"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.target_room_id == 1
    assert state.active_navigation_plan.preferred_exit_door_id == "door_1"
    assert state.active_navigation_plan.preferred_exit_label == "blue door"


def test_action_planner_input_only_includes_current_fov_objects():
    controller = _make_controller()
    state = SharedState()
    state.room_state = "complete_room"
    state.objects["chair"] = ObjectBelief(
        name="chair",
        observed=True,
        position=[2, 2],
        room_id=1,
        confidence=0.9,
    )
    state.objects["lamp"] = ObjectBelief(
        name="lamp",
        observed=True,
        position=[4, 4],
        room_id=1,
        confidence=0.8,
    )
    state.last_visible_objects = ["lamp"]

    controller._reset_episode_memory(state)
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 2],
        room_a=1,
        room_b=2,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=2,
        canonical_label="blue door",
    )
    controller._last_runtime_outputs = "Previous raw feedback should stay out of action-planner prompts."
    pin = controller._build_action_planner_input(state)
    wpin = controller._build_waypoint_planner_input(state, waypoint_replan_reason="test")

    assert [obj.name for obj in pin.observed_objects] == ["lamp"]
    assert pin.available_jump_targets == ["lamp"]
    assert pin.runtime_outputs is None
    assert len(pin.door_catalog_lines) == 1
    assert pin.door_catalog_lines[0].startswith("door_1: labels=[blue door] rooms=[1,2] status=resolved")
    assert len(wpin.door_catalog_lines) == 1
    assert wpin.door_catalog_lines[0].startswith("door_1: labels=[blue door] rooms=[1,2] status=resolved")
    assert wpin.runtime_outputs == "Previous raw feedback should stay out of action-planner prompts."


def test_post_transition_guard_keeps_room_in_complete_room_until_local_evidence_is_built():
    controller = _make_controller()
    state = SharedState()
    state.agent.room_id = 2
    state.agent.position = [12, 12]

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 2}
    controller._bootstrapped_rooms = {1, 2}
    controller._rooms_step_counts = {1: 5, 2: 4}
    controller._reset_room_completion_tracking(state, 2, guarded=True)
    controller._sync_navigation_state(state)

    assert state.room_state == "complete_room"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.mode == "complete_room"
    assert "just entered through a transition" in (state.room_state_reason or "")


def test_completed_post_transition_guard_yields_back_to_hidden_frontier_navigation():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.agent.room_id = 3
    state.agent.position = [20, 16]

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 3}
    controller._bootstrapped_rooms = {1, 3}
    controller._rooms_step_counts = {1: 4, 3: 12}
    controller._gates_seen_per_room = {1: {"blue door"}, 3: {"blue door"}}
    controller._crossed_gate_names = {"blue door"}
    controller._crossed_door_ids = {"door_1"}
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 3],
        room_a=1,
        room_b=3,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=3,
        canonical_label="blue door",
    )
    controller._reset_room_completion_tracking(state, 3, guarded=True)
    state.step = 6
    state.room_entry_step_by_room[3] = 0
    state.room_vantage_bins_by_room[3] = ["anchor:east", "anchor:south", "roam:west"]
    state.room_recent_novelty_by_room[3] = [False, False, False]

    controller._sync_navigation_state(state)

    assert state.room_completion_guard_by_room[3] is False
    assert state.room_state == "navigate_to_room"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.target_room_id == 1


def test_topologically_suspicious_bridge_room_requires_extra_vantage_bins():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.node_coverage = 0.6
    state.agent.room_id = 2

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 2, 4}
    controller._bootstrapped_rooms = {1, 2, 4}
    controller._rooms_step_counts = {1: 5, 2: 5, 4: 5}
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 2],
        room_a=1,
        room_b=2,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=2,
        canonical_label="blue door",
    )
    state.door_hypotheses["door_2"] = DoorHypothesis(
        door_id="door_2",
        observed_labels=["red door"],
        seen_from_rooms=[2, 4],
        room_a=2,
        room_b=4,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_2"] = DoorInstance(
        door_id="door_2",
        room_a=2,
        room_b=4,
        canonical_label="red door",
    )
    controller._reset_room_completion_tracking(state, 2, guarded=True)
    state.step = 6
    state.room_entry_step_by_room[2] = 0
    state.room_vantage_bins_by_room[2] = [
        "anchor:west",
        "anchor:north",
        "roam:north",
        "roam:east",
        "roam:south",
    ]
    state.room_recent_novelty_by_room[2] = [False, False, False]

    controller._sync_navigation_state(state)

    assert controller._room_is_topologically_suspicious(state, 2) is True
    assert state.room_state == "complete_room"
    assert "topologically suspicious bridge room" in (state.room_state_reason or "")


def test_topologically_suspicious_bridge_room_can_release_after_six_bins():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.node_coverage = 0.6
    state.agent.room_id = 2

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 2, 4}
    controller._bootstrapped_rooms = {1, 2, 4}
    controller._rooms_step_counts = {1: 5, 2: 5, 4: 5}
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 2],
        room_a=1,
        room_b=2,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=2,
        canonical_label="blue door",
    )
    state.door_hypotheses["door_2"] = DoorHypothesis(
        door_id="door_2",
        observed_labels=["red door"],
        seen_from_rooms=[2, 4],
        room_a=2,
        room_b=4,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_2"] = DoorInstance(
        door_id="door_2",
        room_a=2,
        room_b=4,
        canonical_label="red door",
    )
    controller._reset_room_completion_tracking(state, 2, guarded=True)
    state.step = 6
    state.room_entry_step_by_room[2] = 0
    state.room_vantage_bins_by_room[2] = [
        "anchor:west",
        "anchor:north",
        "roam:north",
        "roam:east",
        "roam:south",
        "roam:west",
    ]
    state.room_recent_novelty_by_room[2] = [False, False, False]

    controller._sync_navigation_state(state)

    assert state.room_completion_guard_by_room[2] is False
    assert state.room_state != "complete_room"


def test_invalid_navigation_plan_triggers_waypoint_replan_reason():
    controller = _make_controller()
    state = SharedState()
    state.agent.room_id = 3

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 3}
    controller._bootstrapped_rooms = {1, 3}
    controller._active_waypoint = ActiveWaypoint(waypoint_type="room", waypoint_target="1")
    state.active_navigation_plan = NavigationPlan(
        mode="navigate_to_room",
        current_room_id=3,
        target_room_id=1,
        status_summary="go back to room 1",
        invalid_reason="No resolved room path from room 3 to room 1 is known yet.",
    )

    reason = controller._split_waypoint_replan_reason(state)

    assert reason is not None
    assert "navigation invalid" in reason


def test_hidden_frontier_prefers_room_with_unresolved_gate_candidates():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.agent.room_id = 2
    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 2, 4}
    controller._bootstrapped_rooms = {1, 2, 4}
    controller._rooms_step_counts = {1: 8, 2: 8, 4: 8}
    state.gate_candidates["gatecand_r1_red_door"] = GateCandidate(
        candidate_id="gatecand_r1_red_door",
        observed_from_room=1,
        position_estimate=[10, 2],
        heading_estimate="on left wall",
        label_posterior={"red door": 1.0},
        seen_count=2,
        last_seen_step=5,
        status="pending_probe",
    )
    state.gate_candidates_by_room = {1: ["gatecand_r1_red_door"]}
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 2],
        room_a=1,
        room_b=2,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=2,
        canonical_label="blue door",
    )

    controller._sync_navigation_state(state)

    assert state.room_state == "navigate_to_room"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.target_room_id == 1


def test_hidden_frontier_navigation_targets_unresolved_gate_candidate_in_current_room():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.agent.room_id = 3

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 3}
    controller._bootstrapped_rooms = {1, 3}
    controller._rooms_step_counts = {1: 4, 3: 12}
    controller._gates_seen_per_room = {1: {"blue door"}, 3: {"blue door"}}
    controller._crossed_gate_names = {"blue door"}
    controller._crossed_door_ids = {"door_1"}
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 3],
        room_a=1,
        room_b=3,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=3,
        canonical_label="blue door",
    )
    state.gate_candidates["gatecand_r3_green_door"] = GateCandidate(
        candidate_id="gatecand_r3_green_door",
        observed_from_room=3,
        position_estimate=[9, 13],
        heading_estimate="on left wall",
        label_posterior={"green door": 1.0},
        seen_count=1,
        last_seen_step=7,
        status="raw",
    )
    state.gate_candidates_by_room = {3: ["gatecand_r3_green_door"]}

    controller._sync_navigation_state(state)

    assert state.room_state == "search_hidden_frontier"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.target_candidate_id == "gatecand_r3_green_door"
    assert state.active_navigation_plan.target_candidate_label == "green door"
    assert state.active_navigation_plan.target_candidate_position == [9, 13]


def test_fresh_raw_candidate_commitment_opens_in_topologically_suspicious_room():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.step = 12
    state.agent.room_id = 2
    state.last_visible_objects = ["red door"]

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 2, 4}
    controller._bootstrapped_rooms = {1, 2, 4}
    controller._rooms_step_counts = {1: 8, 2: 8, 4: 4}
    state.node_coverage = 0.78
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 2],
        room_a=1,
        room_b=2,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=2,
        canonical_label="blue door",
    )
    state.door_hypotheses["door_2"] = DoorHypothesis(
        door_id="door_2",
        observed_labels=["yellow door"],
        seen_from_rooms=[2, 4],
        room_a=2,
        room_b=4,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_2"] = DoorInstance(
        door_id="door_2",
        room_a=2,
        room_b=4,
        canonical_label="yellow door",
    )
    state.gate_candidates["gatecand_r2_red_door"] = GateCandidate(
        candidate_id="gatecand_r2_red_door",
        observed_from_room=2,
        position_estimate=[9, 2],
        heading_estimate="on left wall",
        label_posterior={"red door": 1.0},
        seen_count=1,
        last_seen_step=12,
        status="raw",
    )
    state.gate_candidates["gatecand_r2_green_door"] = GateCandidate(
        candidate_id="gatecand_r2_green_door",
        observed_from_room=2,
        position_estimate=[4, 2],
        heading_estimate="ahead",
        label_posterior={"green door": 1.0},
        seen_count=3,
        last_seen_step=10,
        status="pending_probe",
    )
    state.gate_candidates_by_room = {
        2: ["gatecand_r2_green_door", "gatecand_r2_red_door"],
    }

    controller._sync_navigation_state(state)

    assert state.active_candidate_commitment_id == "gatecand_r2_red_door"
    assert state.active_candidate_commitment_room_id == 2
    assert state.active_candidate_commitment_started_step == 12
    assert state.commitment_window_opened_count == 1
    assert state.room_state == "search_hidden_frontier"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.target_candidate_id == "gatecand_r2_red_door"
    assert "Fresh-candidate commitment" in (state.active_navigation_plan.status_summary or "")


def test_fresh_raw_candidate_commitment_clears_mismatched_pending_doorway_probe():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.step = 12
    state.agent.room_id = 2
    state.last_visible_objects = ["green door"]

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 2, 4}
    controller._bootstrapped_rooms = {1, 2, 4}
    controller._rooms_step_counts = {1: 8, 2: 8, 4: 4}
    state.node_coverage = 0.78
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 2],
        room_a=1,
        room_b=2,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=2,
        canonical_label="blue door",
    )
    state.door_hypotheses["door_2"] = DoorHypothesis(
        door_id="door_2",
        observed_labels=["yellow door"],
        seen_from_rooms=[2, 4],
        room_a=2,
        room_b=4,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_2"] = DoorInstance(
        door_id="door_2",
        room_a=2,
        room_b=4,
        canonical_label="yellow door",
    )
    state.gate_candidates["gatecand_r2_green_door"] = GateCandidate(
        candidate_id="gatecand_r2_green_door",
        observed_from_room=2,
        position_estimate=[7, 25],
        heading_estimate="on front wall",
        label_posterior={"green door": 1.0},
        seen_count=1,
        last_seen_step=12,
        status="raw",
    )
    state.gate_candidates_by_room = {2: ["gatecand_r2_green_door"]}
    controller._pending_crossed_door_id = "door_1"
    controller._pending_crossed_gate = "blue door"
    controller._pending_crossed_from_room = 2

    controller._sync_navigation_state(state)

    assert controller._pending_crossed_door_id is None
    assert controller._pending_crossed_gate is None
    assert controller._pending_crossed_from_room is None
    assert state.active_candidate_commitment_id == "gatecand_r2_green_door"
    assert state.commitment_window_opened_count == 1
    assert state.commitment_window_cleared_probe_count == 1


def test_fresh_raw_candidate_commitment_persists_briefly_over_pending_probe_ranking():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.step = 14
    state.agent.room_id = 2

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 2, 4}
    controller._bootstrapped_rooms = {1, 2, 4}
    controller._rooms_step_counts = {1: 8, 2: 9, 4: 4}
    state.node_coverage = 0.8
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 2],
        room_a=1,
        room_b=2,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=2,
        canonical_label="blue door",
    )
    state.door_hypotheses["door_2"] = DoorHypothesis(
        door_id="door_2",
        observed_labels=["yellow door"],
        seen_from_rooms=[2, 4],
        room_a=2,
        room_b=4,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_2"] = DoorInstance(
        door_id="door_2",
        room_a=2,
        room_b=4,
        canonical_label="yellow door",
    )
    state.gate_candidates["gatecand_r2_red_door"] = GateCandidate(
        candidate_id="gatecand_r2_red_door",
        observed_from_room=2,
        position_estimate=[9, 2],
        heading_estimate="on left wall",
        label_posterior={"red door": 1.0},
        seen_count=1,
        last_seen_step=12,
        status="raw",
    )
    state.gate_candidates["gatecand_r2_green_door"] = GateCandidate(
        candidate_id="gatecand_r2_green_door",
        observed_from_room=2,
        position_estimate=[4, 2],
        heading_estimate="ahead",
        label_posterior={"green door": 1.0},
        seen_count=3,
        last_seen_step=14,
        status="pending_probe",
    )
    state.gate_candidates_by_room = {
        2: ["gatecand_r2_green_door", "gatecand_r2_red_door"],
    }
    state.active_candidate_commitment_id = "gatecand_r2_red_door"
    state.active_candidate_commitment_room_id = 2
    state.active_candidate_commitment_started_step = 12

    controller._sync_navigation_state(state)

    assert state.room_state == "search_hidden_frontier"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.target_candidate_id == "gatecand_r2_red_door"


def test_fresh_raw_candidate_commitment_expires_and_releases_back_to_default_candidate_ranking():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.step = 18
    state.agent.room_id = 2

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 2, 4}
    controller._bootstrapped_rooms = {1, 2, 4}
    controller._rooms_step_counts = {1: 8, 2: 9, 4: 4}
    state.node_coverage = 0.8
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 2],
        room_a=1,
        room_b=2,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=2,
        canonical_label="blue door",
    )
    state.door_hypotheses["door_2"] = DoorHypothesis(
        door_id="door_2",
        observed_labels=["yellow door"],
        seen_from_rooms=[2, 4],
        room_a=2,
        room_b=4,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_2"] = DoorInstance(
        door_id="door_2",
        room_a=2,
        room_b=4,
        canonical_label="yellow door",
    )
    state.gate_candidates["gatecand_r2_red_door"] = GateCandidate(
        candidate_id="gatecand_r2_red_door",
        observed_from_room=2,
        position_estimate=[9, 2],
        heading_estimate="on left wall",
        label_posterior={"red door": 1.0},
        seen_count=1,
        last_seen_step=12,
        status="raw",
    )
    state.gate_candidates["gatecand_r2_green_door"] = GateCandidate(
        candidate_id="gatecand_r2_green_door",
        observed_from_room=2,
        position_estimate=[4, 2],
        heading_estimate="ahead",
        label_posterior={"green door": 1.0},
        seen_count=3,
        last_seen_step=18,
        status="pending_probe",
    )
    state.gate_candidates_by_room = {
        2: ["gatecand_r2_green_door", "gatecand_r2_red_door"],
    }
    state.active_candidate_commitment_id = "gatecand_r2_red_door"
    state.active_candidate_commitment_room_id = 2
    state.active_candidate_commitment_started_step = 12

    controller._sync_navigation_state(state)

    assert state.active_candidate_commitment_id is None
    assert state.gate_candidate_abandon_reason_by_candidate["gatecand_r2_red_door"] == "commitment_window_expired"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.target_candidate_id == "gatecand_r2_green_door"


def test_hidden_frontier_keeps_current_room_when_unresolved_candidate_is_visible():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.agent.room_id = 1
    state.last_visible_objects = ["green door"]

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 3}
    controller._bootstrapped_rooms = {1, 3}
    controller._rooms_step_counts = {1: 8, 3: 12}
    controller._gates_seen_per_room = {1: {"blue door"}, 3: {"blue door"}}
    controller._crossed_gate_names = {"blue door"}
    controller._crossed_door_ids = {"door_1"}
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 3],
        room_a=1,
        room_b=3,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=3,
        canonical_label="blue door",
    )
    state.gate_candidates["gatecand_r3_green_door"] = GateCandidate(
        candidate_id="gatecand_r3_green_door",
        observed_from_room=3,
        position_estimate=[9, 13],
        heading_estimate="on left wall",
        label_posterior={"green door": 1.0},
        seen_count=1,
        last_seen_step=7,
        status="raw",
    )
    state.gate_candidates["gatecand_r1_green_door"] = GateCandidate(
        candidate_id="gatecand_r1_green_door",
        observed_from_room=1,
        position_estimate=[6, 13],
        heading_estimate="on left wall",
        label_posterior={"green door": 1.0},
        seen_count=2,
        last_seen_step=9,
        status="pending_probe",
    )
    state.gate_candidates_by_room = {
        1: ["gatecand_r1_green_door"],
        3: ["gatecand_r3_green_door"],
    }

    controller._sync_navigation_state(state)

    assert state.room_state == "search_hidden_frontier"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.target_room_id == 1
    assert state.active_navigation_plan.target_candidate_id == "gatecand_r1_green_door"


def test_hidden_frontier_keeps_current_room_when_actionable_candidate_is_remembered_but_not_visible():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.agent.room_id = 3
    state.last_visible_objects = []

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 3}
    controller._bootstrapped_rooms = {1, 3}
    controller._rooms_step_counts = {1: 8, 3: 12}
    controller._gates_seen_per_room = {1: {"blue door"}, 3: {"blue door"}}
    controller._crossed_gate_names = {"blue door"}
    controller._crossed_door_ids = {"door_1"}
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 3],
        room_a=1,
        room_b=3,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=3,
        canonical_label="blue door",
    )
    state.gate_candidates["gatecand_r1_red_door"] = GateCandidate(
        candidate_id="gatecand_r1_red_door",
        observed_from_room=1,
        position_estimate=[5, 2],
        heading_estimate="on left wall",
        label_posterior={"red door": 1.0},
        seen_count=2,
        last_seen_step=9,
        status="pending_probe",
    )
    state.gate_candidates["gatecand_r3_green_door"] = GateCandidate(
        candidate_id="gatecand_r3_green_door",
        observed_from_room=3,
        position_estimate=[9, 13],
        heading_estimate="on left wall",
        label_posterior={"green door": 1.0},
        seen_count=1,
        last_seen_step=7,
        status="raw",
    )
    state.gate_candidates_by_room = {
        1: ["gatecand_r1_red_door"],
        3: ["gatecand_r3_green_door"],
    }

    controller._sync_navigation_state(state)

    assert state.room_state == "search_hidden_frontier"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.target_room_id == 3
    assert state.active_navigation_plan.target_candidate_id == "gatecand_r3_green_door"


def test_hidden_frontier_candidate_reacquire_moves_toward_remembered_position():
    controller = _make_controller()
    state = SharedState()
    state.agent.position = [10, 13]
    state.agent.facing = [-1, 0]
    state.agent.room_id = 3

    action_input = ActionPlannerInput(
        step=12,
        remaining_steps=18,
        agent_position=[10, 13],
        agent_facing="west",
        agent_room_id=3,
        room_state="search_hidden_frontier",
        navigation_plan=NavigationPlan(
            mode="search_hidden_frontier",
            current_room_id=3,
            target_room_id=3,
            target_candidate_id="gatecand_r3_green_door",
            target_candidate_label="green door",
            target_candidate_position=[9, 13],
            status_summary="Reacquire unresolved gate candidate green door before generic scan.",
        ),
    )

    guarded = controller._guard_split_action_output(
        state,
        action_input,
        ActionPlannerOutput(
            action="Observe()",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
        ),
    )

    assert guarded.action == "MoveForward()"


def test_hidden_frontier_candidate_reacquire_sidesteps_on_looping_direct_line():
    controller = _make_controller()
    state = SharedState()
    state.agent.position = [15, 18]
    state.agent.facing = [-1, 0]
    state.agent.room_id = 3

    action_input = ActionPlannerInput(
        step=40,
        remaining_steps=10,
        agent_position=[15, 18],
        agent_facing="west",
        agent_room_id=3,
        room_state="search_hidden_frontier",
        navigation_plan=NavigationPlan(
            mode="search_hidden_frontier",
            current_room_id=3,
            target_room_id=3,
            target_candidate_id="gatecand_r3_green_door",
            target_candidate_label="green door",
            target_candidate_position=[9, 13],
            status_summary="Reacquire unresolved gate candidate green door before generic scan.",
        ),
        loop_detected=True,
        loop_summary="Repeated forward probes are no longer making progress.",
    )

    guarded = controller._guard_split_action_output(
        state,
        action_input,
        ActionPlannerOutput(
            action="MoveForward()",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
        ),
    )

    assert guarded.action == "Rotate(-90)"


def test_hidden_frontier_candidate_reacquire_keeps_advancing_along_secondary_axis_once_aligned():
    controller = _make_controller()
    state = SharedState()
    state.agent.position = [15, 18]
    state.agent.facing = [0, -1]
    state.agent.room_id = 3

    action_input = ActionPlannerInput(
        step=41,
        remaining_steps=9,
        agent_position=[15, 18],
        agent_facing="south",
        agent_room_id=3,
        room_state="search_hidden_frontier",
        navigation_plan=NavigationPlan(
            mode="search_hidden_frontier",
            current_room_id=3,
            target_room_id=3,
            target_candidate_id="gatecand_r3_green_door",
            target_candidate_label="green door",
            target_candidate_position=[9, 13],
            status_summary="Reacquire unresolved gate candidate green door before generic scan.",
        ),
        loop_detected=True,
        loop_summary="Repeated forward probes are no longer making progress.",
    )

    guarded = controller._guard_split_action_output(
        state,
        action_input,
        ActionPlannerOutput(
            action="Rotate(90)",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
        ),
    )

    assert guarded.action == "MoveForward()"


def test_candidate_reacquire_attempt_increments_when_near_anchor_but_not_reacquired():
    controller = _make_controller()
    state = SharedState()
    state.step = 12
    state.agent.position = [9, 13]
    state.agent.room_id = 3
    state.gate_candidates["gatecand_r3_green_door"] = GateCandidate(
        candidate_id="gatecand_r3_green_door",
        observed_from_room=3,
        position_estimate=[9, 13],
        heading_estimate="on left wall",
        label_posterior={"green door": 1.0},
        seen_count=1,
        last_seen_step=7,
        status="raw",
    )

    controller._record_candidate_reacquire_attempt(
        state,
        nav_before=NavigationPlan(
            mode="search_hidden_frontier",
            current_room_id=3,
            target_room_id=3,
            target_candidate_id="gatecand_r3_green_door",
            target_candidate_label="green door",
            target_candidate_position=[9, 13],
        ),
        before_agent_position=[9, 13],
        executed_action="Rotate(90)",
        execute_success=True,
        parser_output=ParserOutput(no_objects_visible=True),
    )

    candidate = state.gate_candidates["gatecand_r3_green_door"]
    assert candidate.approach_attempts == 1
    assert candidate.last_approach_step == 12


def test_candidate_reacquire_attempt_skips_successful_jump_to_target_candidate():
    controller = _make_controller()
    state = SharedState()
    state.step = 12
    state.agent.position = [9, 13]
    state.agent.room_id = 3
    state.gate_candidates["gatecand_r3_green_door"] = GateCandidate(
        candidate_id="gatecand_r3_green_door",
        observed_from_room=3,
        position_estimate=[9, 13],
        heading_estimate="on left wall",
        label_posterior={"green door": 1.0},
        seen_count=1,
        last_seen_step=7,
        status="raw",
    )

    controller._record_candidate_reacquire_attempt(
        state,
        nav_before=NavigationPlan(
            mode="search_hidden_frontier",
            current_room_id=3,
            target_room_id=3,
            target_candidate_id="gatecand_r3_green_door",
            target_candidate_label="green door",
            target_candidate_position=[9, 13],
        ),
        before_agent_position=[8, 13],
        executed_action="JumpTo(green door)",
        execute_success=True,
        parser_output=ParserOutput(no_objects_visible=True),
    )

    candidate = state.gate_candidates["gatecand_r3_green_door"]
    assert candidate.approach_attempts == 0
    assert candidate.last_approach_step is None


def test_hidden_frontier_loop_guard_forces_probe():
    controller = _make_controller()
    state = SharedState()
    action_input = ActionPlannerInput(
        step=12,
        remaining_steps=18,
        agent_position=[10, 10],
        agent_facing="north",
        agent_room_id=3,
        room_state="search_hidden_frontier",
        navigation_plan=NavigationPlan(
            mode="search_hidden_frontier",
            current_room_id=3,
            target_room_id=3,
            status_summary="Probe this room for a concealed gate.",
        ),
        loop_detected=True,
        loop_summary="Stayed at one position while repeatedly rotating.",
    )

    guarded = controller._guard_split_action_output(
        state,
        action_input,
        ActionPlannerOutput(
            action="Rotate(90)",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
        ),
    )

    assert guarded.action == "MoveForward()"


def test_hidden_frontier_noop_moveforward_loop_rotates_to_break_deadlock():
    controller = _make_controller()
    state = SharedState()
    state.agent.position = [26, 16]
    state.agent.room_id = 3
    state.history = [
        StepRecord(
            step=6 + idx,
            fsm_state="PLAN",
            action="MoveForward()",
            agent_pose=AgentPose(position=[26, 16], facing=[1, 0], room_id=3),
        )
        for idx in range(4)
    ]
    action_input = ActionPlannerInput(
        step=12,
        remaining_steps=18,
        agent_position=[26, 16],
        agent_facing="east",
        agent_room_id=3,
        room_state="search_hidden_frontier",
        navigation_plan=NavigationPlan(
            mode="search_hidden_frontier",
            current_room_id=3,
            target_room_id=3,
            status_summary="Probe this room for a concealed gate.",
        ),
        loop_detected=True,
        loop_summary="Stayed at one position while repeatedly moving forward.",
    )

    guarded = controller._guard_split_action_output(
        state,
        action_input,
        ActionPlannerOutput(
            action="Rotate(90)",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
        ),
    )

    assert guarded.action == "Rotate(90)"


def test_hidden_frontier_does_not_leave_via_resolved_door_while_unresolved_candidate_remains():
    controller = _make_controller()
    state = SharedState()
    state.agent.room_id = 1
    state.gate_candidates["gatecand_r1_red_door"] = GateCandidate(
        candidate_id="gatecand_r1_red_door",
        observed_from_room=1,
        position_estimate=[12, 2],
        heading_estimate="on left wall",
        label_posterior={"red door": 1.0},
        seen_count=2,
        last_seen_step=5,
        status="pending_probe",
    )
    state.gate_candidates_by_room = {1: ["gatecand_r1_red_door"]}
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 2],
        room_a=1,
        room_b=2,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=2,
        canonical_label="blue door",
    )

    action_input = ActionPlannerInput(
        step=12,
        remaining_steps=18,
        agent_position=[5, 8],
        agent_facing="north",
        agent_room_id=1,
        room_state="search_hidden_frontier",
        available_jump_targets=["blue door"],
        navigation_plan=NavigationPlan(
            mode="search_hidden_frontier",
            current_room_id=1,
            target_room_id=1,
            status_summary="Probe room 1 for a concealed gate.",
        ),
    )

    guarded = controller._guard_split_action_output(
        state,
        action_input,
        ActionPlannerOutput(
            action="JumpTo(blue door)",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
        ),
    )

    assert guarded.action == "Rotate(90)"


def test_same_label_conflict_does_not_force_door_merge():
    controller = _make_controller()
    state = SharedState()

    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1, 2],
        room_a=1,
        room_b=2,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=2,
        canonical_label="blue door",
    )
    state.door_hypotheses["door_2"] = DoorHypothesis(
        door_id="door_2",
        observed_labels=["blue door"],
        seen_from_rooms=[3],
        room_a=3,
        room_b=None,
        status="partial",
        confidence=0.3,
    )
    controller._door_ids_seen_per_room = {1: {"door_1"}, 2: {"door_1"}, 3: {"door_2"}}

    controller._merge_or_resolve_door_hypothesis(
        state,
        "door_2",
        source_room=3,
        target_room=1,
        observed_label="blue door",
    )

    assert state.door_hypotheses["door_1"].status == "resolved"
    assert {state.door_instances["door_1"].room_a, state.door_instances["door_1"].room_b} == {1, 2}
    assert state.door_hypotheses["door_2"].status == "resolved"
    assert {state.door_instances["door_2"].room_a, state.door_instances["door_2"].room_b} == {1, 3}


def test_crossing_can_merge_target_side_partial_anchor():
    controller = _make_controller()
    state = SharedState()

    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1],
        room_a=1,
        room_b=None,
        status="partial",
        confidence=0.3,
    )
    state.door_hypotheses["door_2"] = DoorHypothesis(
        door_id="door_2",
        observed_labels=["blue door"],
        seen_from_rooms=[3],
        room_a=3,
        room_b=None,
        status="partial",
        confidence=0.3,
    )
    controller._door_ids_seen_per_room = {1: {"door_1"}, 3: {"door_2"}}

    controller._merge_or_resolve_door_hypothesis(
        state,
        "door_2",
        source_room=3,
        target_room=1,
        observed_label="blue door",
    )

    assert "door_1" not in state.door_hypotheses
    assert state.door_hypotheses["door_2"].status == "resolved"
    assert {state.door_instances["door_2"].room_a, state.door_instances["door_2"].room_b} == {1, 3}


def test_doorway_probe_sequence_uses_actions_not_geometry():
    controller = _make_controller()
    state = SharedState()
    state.agent.position = [10, 10]
    state.agent.room_id = 1
    state.objects["red door"] = ObjectBelief(
        name="red door",
        position=[10, 10],
        observed=True,
        room_id=1,
        is_gate=True,
        confidence=0.9,
    )

    action_input = ActionPlannerInput(
        step=8,
        remaining_steps=12,
        agent_position=[10, 10],
        agent_facing="north",
        agent_room_id=1,
        room_state="navigate_to_room",
        available_jump_targets=["red door"],
        navigation_plan=NavigationPlan(
            mode="navigate_to_room",
            current_room_id=1,
            target_door_id="door_1",
            target_door_label="red door",
            preferred_exit_door_id="door_1",
            preferred_exit_label="red door",
            status_summary="Resolve this doorway via local probing.",
        ),
    )

    first = controller._guard_split_action_output(
        state,
        action_input,
        ActionPlannerOutput(
            action="Observe()",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
        ),
    )
    second = controller._guard_split_action_output(
        state,
        action_input,
        ActionPlannerOutput(
            action="Observe()",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
        ),
    )
    third = controller._guard_split_action_output(
        state,
        action_input,
        ActionPlannerOutput(
            action="Observe()",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
        ),
    )

    assert first.action == "MoveForward()"
    assert second.action == "Rotate(90)"
    assert third.action == "MoveForward()"


def test_pending_doorway_probe_keeps_navigation_active():
    controller = _make_controller()
    state = SharedState()
    state.agent.room_id = 1
    state.objects["red door"] = ObjectBelief(
        name="red door",
        observed=True,
        room_id=1,
        is_gate=True,
        confidence=0.9,
    )

    controller._reset_episode_memory(state)
    controller._bootstrapped_rooms = {1}
    controller._pending_crossed_gate = "red door"
    controller._pending_crossed_door_id = "door_1"
    controller._pending_crossed_from_room = 1
    controller._sync_navigation_state(state)

    assert state.room_state == "navigate_to_room"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.target_door_id == "door_1"
    assert state.active_navigation_plan.target_door_label == "red door"


def test_raw_gate_waypoint_takes_precedence_over_hidden_frontier_room_routing():
    controller = _make_controller()
    state = SharedState()
    state.total_rooms = 4
    state.agent.room_id = 1

    controller._reset_episode_memory(state)
    controller._visited_rooms = {1, 3}
    controller._bootstrapped_rooms = {1, 3}
    controller._rooms_step_counts = {1: 10, 3: 10}
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["red door"],
        seen_from_rooms=[1, 3],
        room_a=1,
        room_b=3,
        status="resolved",
        confidence=0.9,
    )
    state.door_instances["door_1"] = DoorInstance(
        door_id="door_1",
        room_a=1,
        room_b=3,
        canonical_label="red door",
    )
    controller._active_waypoint = ActiveWaypoint(
        waypoint_type="gate",
        waypoint_target="blue door",
    )

    controller._sync_navigation_state(state)

    assert state.room_state == "navigate_to_room"
    assert state.active_navigation_plan is not None
    assert state.active_navigation_plan.target_door_id == "blue door"
    assert state.active_navigation_plan.target_door_label == "blue door"


def test_record_visible_gates_does_not_create_structural_memory():
    controller = _make_controller()
    state = SharedState()
    state.objects["red door"] = ObjectBelief(
        name="red door",
        observed=True,
        room_id=1,
        is_gate=True,
        confidence=0.9,
    )
    state.objects["blue door"] = ObjectBelief(
        name="blue door",
        observed=True,
        room_id=1,
        is_gate=True,
        confidence=0.9,
    )
    state.last_visible_objects = ["red door"]

    visible = controller._record_visible_gates_for_room(1, state)

    assert visible == ["red door"]
    assert controller._gates_seen_per_room == {}
    assert state.door_hypotheses == {}
    assert state.door_instances == {}


def test_pending_doorway_probe_continues_even_when_label_not_visible():
    controller = _make_controller()
    state = SharedState()
    state.agent.position = [14, 2]
    state.agent.room_id = 1
    state.objects["red door"] = ObjectBelief(
        name="red door",
        position=[14, 1],
        observed=True,
        room_id=1,
        is_gate=True,
        confidence=0.9,
    )
    controller._pending_crossed_gate = "red door"
    controller._pending_crossed_door_id = "door_1"
    controller._pending_crossed_from_room = 1

    action_input = ActionPlannerInput(
        step=12,
        remaining_steps=18,
        agent_position=[14, 2],
        agent_facing="south",
        agent_room_id=1,
        room_state="navigate_to_room",
        navigation_plan=NavigationPlan(
            mode="navigate_to_room",
            current_room_id=1,
            target_door_id="door_1",
            target_door_label="red door",
            preferred_exit_door_id="door_1",
            preferred_exit_label="red door",
            status_summary="Continue probing the pending doorway.",
        ),
        available_jump_targets=[],
        loop_detected=True,
    )

    guarded = controller._guard_split_action_output(
        state,
        action_input,
        ActionPlannerOutput(
            action="Rotate(90)",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
        ),
    )

    assert guarded.action == "MoveForward()"
    assert "doorway probe" in (guarded.reasoning or "")
