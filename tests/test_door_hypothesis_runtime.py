from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from beliefflow.core.schemas import (
    ConflictCheckResult,
    ExecuteResult,
    MapUpdateResult,
    ParserOutput,
    PlannerOutput,
    RevisionOutput,
    VisibleObject,
)
from beliefflow.core.state import ObjectBelief, SharedState
from beliefflow.fsm.controller import FSMController
from beliefflow.rules.map_updater import RuleMapUpdater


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


def test_gate_sighting_creates_candidate_but_not_structural_door():
    updater = RuleMapUpdater()
    state = SharedState()

    parsed = ParserOutput(
        visible_objects=[
            VisibleObject(
                name="blue door",
                ego_dir="front",
                dist="near",
                facing="on front wall",
                is_gate=True,
            )
        ]
    )

    updater.update(parsed, state)

    assert "gatecand_r1_blue_door" in state.gate_candidates
    candidate = state.gate_candidates["gatecand_r1_blue_door"]
    assert candidate.observed_from_room == 1
    assert candidate.label_posterior == {"blue door": 1.0}
    assert state.gate_candidates_by_room == {1: ["gatecand_r1_blue_door"]}
    assert state.door_hypotheses == {}
    assert state.door_instances == {}


def test_gate_object_room_id_is_not_used_as_topology_truth():
    controller = _make_controller()
    state = SharedState()
    state.agent.room_id = 1
    state.last_visible_objects = ["blue door"]
    state.objects["blue door"] = ObjectBelief(
        name="blue door",
        observed=True,
        room_id=99,
        is_gate=True,
        confidence=0.9,
    )

    visible = controller._record_visible_gates_for_room(1, state)

    assert visible == ["blue door"]
    assert controller._gates_seen_per_room == {}
    assert state.door_hypotheses == {}
    assert state.door_instances == {}


def test_successful_room_change_is_required_for_confirmed_edge():
    controller = _make_controller()
    state = SharedState()

    controller._reset_episode_memory(state)
    controller._record_door_label_observation(
        state,
        1,
        "blue door",
        visible_in_fov=True,
    )

    assert state.door_hypotheses == {}
    assert state.door_instances == {}
    assert controller._gates_seen_per_room == {}

    door_id = controller._confirm_crossing_transition(
        state,
        1,
        2,
        "blue door",
        visible_in_fov=True,
    )

    assert door_id in state.door_hypotheses
    assert door_id in state.door_instances
    assert controller._gates_seen_per_room == {1: {"blue door"}, 2: {"blue door"}}
    assert {state.door_instances[door_id].room_a, state.door_instances[door_id].room_b} == {1, 2}
