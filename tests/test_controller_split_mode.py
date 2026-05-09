from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from beliefflow.core.schemas import (
    ActionPlannerOutput,
    ConflictCheckResult,
    ExecuteResult,
    FSMStepLog,
    MapUpdateResult,
    ParserOutput,
    PlannerOutput,
    RevisionOutput,
    WaypointPlannerOutput,
)
from beliefflow.core.state import SharedState
from beliefflow.fsm.controller import FSMController


class _StubPlanner:
    def plan(self, input):
        return PlannerOutput(action="Observe()")


class _StubWaypointPlanner:
    def __init__(self):
        self.calls = 0

    def plan(self, input):
        self.calls += 1
        if self.calls == 1:
            return WaypointPlannerOutput(
                decision="replace",
                waypoint_type="scan",
                waypoint_target="current_room",
                reasoning="bootstrap current room",
            )
        return WaypointPlannerOutput(decision="keep", reasoning="keep")


class _StubActionPlanner:
    def __init__(self):
        self.calls = 0

    def plan(self, input):
        self.calls += 1
        return ActionPlannerOutput(action="Observe()", reasoning="observe for bootstrap")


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


def _make_controller(waypoint_planner, action_planner) -> FSMController:
    return FSMController(
        planner=_StubPlanner(),
        executor=_StubExecutor(),
        parser=_StubParser(),
        updater=_StubUpdater(),
        checker=_StubChecker(),
        reviser=_StubReviser(),
        waypoint_planner=waypoint_planner,
        action_planner=action_planner,
        verbose=False,
    )


def test_split_mode_replans_waypoint_once_then_reuses_it():
    waypoint_planner = _StubWaypointPlanner()
    action_planner = _StubActionPlanner()
    controller = _make_controller(waypoint_planner, action_planner)
    state = SharedState(planner_mode="split")

    controller._reset_episode_memory(state)
    controller._sync_navigation_state(state)

    first_log = FSMStepLog(step=state.step)
    first_out = controller._plan_step(state, first_log)

    assert first_log.waypoint_planner_input is not None
    assert first_log.waypoint_planner_output is not None
    assert first_log.action_planner_input is not None
    assert first_log.action_planner_output is not None
    assert first_out.action == "Observe()"
    assert controller._active_waypoint is not None
    assert controller._active_waypoint.waypoint_type == "scan"
    assert waypoint_planner.calls == 1
    assert action_planner.calls == 1

    second_log = FSMStepLog(step=state.step)
    second_out = controller._plan_step(state, second_log)

    assert second_log.waypoint_planner_input is None
    assert second_log.action_planner_input is not None
    assert second_out.waypoint_type == "scan"
    assert waypoint_planner.calls == 1
    assert action_planner.calls == 2
