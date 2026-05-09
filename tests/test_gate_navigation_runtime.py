from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from beliefflow.core.schemas import (
    ActiveWaypoint,
    ActionPlannerOutput,
    ConflictCheckResult,
    ExecuteResult,
    MapUpdateResult,
    ObjectUpdate,
    ParserOutput,
    PlannerOutput,
    RevisionOutput,
)
from beliefflow.core.state import DoorHypothesis, ObjectBelief, SharedState
from beliefflow.env.adapter import TextWorldEnv
from beliefflow.fsm.controller import FSMController


class _StubPlanner:
    def plan(self, input):
        return PlannerOutput(action="Observe()")


class _EnvExecutor:
    def __init__(self, env: TextWorldEnv):
        self.env = env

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


def _make_controller(env: TextWorldEnv) -> FSMController:
    return FSMController(
        planner=_StubPlanner(),
        executor=_EnvExecutor(env),
        parser=_StubParser(),
        updater=_StubUpdater(),
        checker=_StubChecker(),
        reviser=_StubReviser(),
        verbose=False,
    )


def _apply(env: TextWorldEnv, state: SharedState, action: str) -> ExecuteResult:
    result = env.execute(action, state)
    if result.new_position:
        state.agent.position = result.new_position
    if result.new_facing:
        state.agent.facing = result.new_facing
    return result


def test_jump_to_gate_preserves_current_room_context_until_crossing():
    env = TextWorldEnv(n_rooms=3, n_objects=6, room_size=10, seed=7, max_steps=30)
    state = env.reset()

    for action in [
        "Rotate(90)",
        "Rotate(90)",
        "Rotate(90)",
        "Rotate(90)",
        "Rotate(90)",
        "JumpTo(blue door)",
    ]:
        _apply(env, state, action)

    assert state.agent.position == [22, 6]
    assert state.agent.room_id == 1

    _apply(env, state, "MoveForward()")

    assert state.agent.room_id == 3


def test_guard_does_not_chase_hidden_target_door_via_stale_gate_memory():
    env = TextWorldEnv(n_rooms=3, n_objects=6, room_size=10, seed=7, max_steps=30)
    env.reset()
    controller = _make_controller(env)
    state = SharedState(planner_mode="split")
    state.agent.position = [22, 6]
    state.agent.facing = [0, -1]
    state.agent.room_id = 1
    state.objects["blue door"] = ObjectBelief(
        name="blue door",
        position=[22, 6],
        room_id=1,
        is_gate=True,
        observed=True,
        confidence=0.9,
    )
    state.objects["red door"] = ObjectBelief(
        name="red door",
        position=[11, 10],
        room_id=1,
        is_gate=True,
        observed=True,
        confidence=0.6,
    )

    controller._reset_episode_memory(state)
    controller._bootstrapped_rooms = {1}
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
        observed_labels=["red door"],
        seen_from_rooms=[1],
        room_a=1,
        room_b=None,
        status="partial",
        confidence=0.3,
    )
    controller._door_ids_seen_per_room = {1: {"door_1", "door_2"}}
    controller._active_waypoint = ActiveWaypoint(
        waypoint_type="gate",
        waypoint_target="door_2",
    )
    controller._sync_navigation_state(state)

    action_input = controller._build_action_planner_input(state)
    guarded = controller._guard_split_action_output(
        state,
        action_input,
        ActionPlannerOutput(action="MoveForward()"),
    )

    assert guarded.action == "MoveForward()"


def test_guard_moves_through_targeted_gate_when_aligned():
    env = TextWorldEnv(n_rooms=3, n_objects=6, room_size=10, seed=7, max_steps=30)
    env.reset()
    controller = _make_controller(env)
    state = SharedState(planner_mode="split")
    state.agent.position = [22, 6]
    state.agent.facing = [1, 0]
    state.agent.room_id = 1
    state.objects["blue door"] = ObjectBelief(
        name="blue door",
        position=[22, 6],
        room_id=1,
        is_gate=True,
        observed=True,
        confidence=0.9,
    )

    controller._reset_episode_memory(state)
    controller._bootstrapped_rooms = {1}
    state.door_hypotheses["door_1"] = DoorHypothesis(
        door_id="door_1",
        observed_labels=["blue door"],
        seen_from_rooms=[1],
        room_a=1,
        room_b=None,
        status="partial",
        confidence=0.3,
    )
    controller._door_ids_seen_per_room = {1: {"door_1"}}
    controller._active_waypoint = ActiveWaypoint(
        waypoint_type="gate",
        waypoint_target="door_1",
    )
    controller._sync_navigation_state(state)

    action_input = controller._build_action_planner_input(state)
    guarded = controller._guard_split_action_output(
        state,
        action_input,
        ActionPlannerOutput(action="Observe()"),
    )

    assert guarded.action == "MoveForward()"
    assert guarded.expected.room_change is True


def test_mask_room_reassignment_does_not_oracle_reassign_gate_objects():
    env = TextWorldEnv(n_rooms=4, n_objects=5, room_size=12, seed=42, max_steps=50)
    env.reset()
    controller = _make_controller(env)
    state = SharedState(planner_mode="split")
    state.agent.position = [4, 13]
    state.agent.room_id = 2
    state.objects["green door"] = ObjectBelief(
        name="green door",
        position=[7, 25],
        room_id=2,
        is_gate=True,
        observed=True,
        confidence=0.6,
    )
    update_result = MapUpdateResult(
        updates=[
            ObjectUpdate(
                name="green door",
                position_estimate=[7, 25],
                facing_estimate="on front wall",
                confidence=0.6,
                room_id=2,
                is_gate=True,
            )
        ]
    )

    controller._reassign_observed_room_ids_from_mask(update_result, state)

    assert update_result.updates[0].room_id == 2
    assert state.objects["green door"].room_id == 2
