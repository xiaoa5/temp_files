"""
FSM Controller: orchestrates the exploration loop.

The controller does NOT contain any logic — it only:
  1. Tracks the current state
  2. Calls the appropriate handler for each state
  3. Transitions to the next state
  4. Logs every step

All real work is done by agents (LLM thin layer) and rules (deterministic thick layer).
"""

from __future__ import annotations
from typing import Protocol, Optional
import json

from collections import deque

from ..core.state import (
    DoorHypothesis,
    DoorInstance,
    DoorLabelObservation,
    GateCandidate,
    NavigationPlan,
    SharedState,
    StepRecord,
)
from ..core.schemas import (
    PlannerInput, PlannerOutput,
    WaypointPlannerInput, WaypointPlannerOutput,
    ActionPlannerInput, ActionPlannerOutput,
    ExpectedEvidence,
    ExecuteInput, ExecuteResult,
    ParserInput, ParserOutput,
    MapUpdateResult,
    ConflictCheckResult,
    RevisionInput, RevisionOutput,
    ObservedObjectSummary,
    FSMStepLog,
    PlanRecord,
    ActiveWaypoint,
)
from ..engine.belief_diff import belief_diff, BeliefDiffNarrative
# exploration_potential.py is now superseded by inline belief→potential
# derivation in _potential_map_fields(). Kept on disk for reference.
from ..logging.trace import EpisodeTrace
from .states import FSMState, TRANSITIONS, next_state_after_check

RECENT_TRAJECTORY_WINDOW = 8

# Trace logging
PLAN_RECORD_WINDOW = 5
GATE_COOLDOWN_STEPS = 3
WAYPOINT_COOLDOWN_STEPS = 3

# Waypoint stall/replan thresholds
WAYPOINT_STALL_THRESHOLD = 3       # consecutive steps w/o progress → force replan
WAYPOINT_AGE_MAX_NO_PROGRESS = 6   # age with zero progress → force replan
ROOM_COMPLETION_NOVELTY_WINDOW = 4
ROOM_COMPLETION_QUIET_STEPS = 3
ROOM_COMPLETION_MIN_VANTAGE_BINS = 3
ROOM_COMPLETION_MIN_VANTAGE_BINS_SUSPICIOUS = 6
ROOM_COMPLETION_ROAM_DISTANCE = 3
ROOM_COMPLETION_MIN_STEPS_AFTER_ENTRY = 5
RAW_CANDIDATE_COMMITMENT_STEPS = 5
FRESH_DISCOVERY_EXIT_WINDOW_STEPS = 5


# ── Handler Protocols ────────────────────────────────────────

class PlannerHandler(Protocol):
    def plan(self, input: PlannerInput) -> PlannerOutput: ...

class WaypointPlannerHandler(Protocol):
    def plan(self, input: WaypointPlannerInput) -> WaypointPlannerOutput: ...

class ActionPlannerHandler(Protocol):
    def plan(self, input: ActionPlannerInput) -> ActionPlannerOutput: ...

class ExecuteHandler(Protocol):
    def execute(self, action_string: str, state: SharedState) -> ExecuteResult: ...

class ParserHandler(Protocol):
    def parse(self, input: ParserInput) -> ParserOutput: ...

class MapUpdateHandler(Protocol):
    def update(self, parsed: ParserOutput, state: SharedState) -> MapUpdateResult: ...

class ConflictCheckHandler(Protocol):
    def check(self, update_result: MapUpdateResult, state: SharedState) -> ConflictCheckResult: ...

class RevisionHandler(Protocol):
    def revise(self, input: RevisionInput) -> RevisionOutput: ...


class FSMController:
    """
    Main FSM loop controller.

    Usage:
        controller = FSMController(
            planner=..., executor=..., parser=...,
            updater=..., checker=..., reviser=...,
        )
        controller.run(state)
    """

    def __init__(
        self,
        planner: PlannerHandler,
        executor: ExecuteHandler,
        parser: ParserHandler,
        updater: MapUpdateHandler,
        checker: ConflictCheckHandler,
        reviser: RevisionHandler,
        waypoint_planner: Optional[WaypointPlannerHandler] = None,
        action_planner: Optional[ActionPlannerHandler] = None,
        verbose: bool = True,
        trace: EpisodeTrace | None = None,
    ):
        self.planner = planner
        self.waypoint_planner = waypoint_planner
        self.action_planner = action_planner
        self.executor = executor
        self.parser = parser
        self.updater = updater
        self.checker = checker
        self.reviser = reviser
        self.verbose = verbose
        self.trace = trace

        self.current_state = FSMState.INIT
        self.step_logs: list[FSMStepLog] = []

        # Phase 1.5: feedback channel from BeliefDiff -> next PlannerInput
        # (mirrors CaP-Agent0 'Env. Description' edge in Figure 7)
        self._last_belief_diff: BeliefDiffNarrative | None = None
        self._last_runtime_outputs: str | None = None
        # Phase 2.6: soft anti-oscillation memory (addresses seed=101 limit cycle
        # without hard-banning backtracking, which caused the room-trap regression).
        self._last_gate_crossed: str | None = None
        self._rooms_step_counts: dict[int, int] = {}
        # Minimal room-graph: which gates observed in each visited room,
        # and which gates we have successfully crossed. Used to surface
        # `known_uncrossed_gates` to the planner as backtrack targets.
        self._gates_seen_per_room: dict[int, set[str]] = {}
        self._crossed_gate_names: set[str] = set()
        self._pending_crossed_gate: str | None = None
        self._gate_cooldown: dict[str, int] = {}
        self._door_ids_seen_per_room: dict[int, set[str]] = {}
        self._crossed_door_ids: set[str] = set()
        self._pending_crossed_door_id: str | None = None
        self._pending_crossed_from_room: int | None = None
        self._door_cooldown: dict[str, int] = {}
        self._next_door_id = 1
        self._door_probe_sequences: dict[tuple[str, int], deque[str]] = {}

        # ── Bayesian belief stores (per-instance, [0,1]) ──
        # gate_belief[g]: "gate g is structurally exhausted, low value to retry"
        # Updated by: structure layer (actual outcome) + calibration layer (expected vs actual)
        self._gate_belief: dict[str, float] = {}
        self._door_belief: dict[str, float] = {}
        # room_belief[r]: "room r has low marginal info gain from staying"
        # Updated by: expected/actual new_objects comparison
        self._room_belief: dict[int, float] = {}

        # Trace logging only (not used for decision making)
        self._recent_plan_records: deque[PlanRecord] = deque(maxlen=PLAN_RECORD_WINDOW)
        self._visited_rooms: set[int] = set()

        # ── Waypoint tracking ──
        self._active_waypoint: ActiveWaypoint | None = None
        self._waypoint_cooldown: dict[str, int] = {}
        self._bootstrapped_rooms: set[int] = set()
        self._last_waypoint_room_id: int | None = None
        self._last_waypoint_room_state: str | None = None

    def run(self, state: SharedState) -> SharedState:
        """Run the full FSM loop until DONE."""
        self._reset_episode_memory(state)
        self._sync_navigation_state(state)
        self.current_state = FSMState.INIT
        self._log(f"FSM starting. Budget: {state.max_steps} steps")

        # INIT -> PLAN
        self.current_state = FSMState.PLAN
        self._log("INIT complete -> PLAN")

        while self.current_state != FSMState.DONE:
            state = self._step(state)

        self._log(f"FSM finished. {state.step} steps used.")
        return state

    def _step(self, state: SharedState) -> SharedState:
        """Execute one FSM cycle: PLAN -> EXECUTE -> PARSE -> UPDATE -> CHECK [-> REVISE]."""
        step_log = FSMStepLog(step=state.step)

        # Snapshot belief BEFORE this step (for BeliefDiff after UPDATE)
        before_state = state.model_copy(deep=True)
        # Plan-belief: snapshot of "rooms I had visited as of the start of
        # this step". Used by _score_plan to judge `backtrack` honestly —
        # without this snapshot a planner that says "backtrack" while
        # currently still in a fresh room would always score 1.0.
        visited_rooms_prev = set(self._visited_rooms)

        # ── PLAN ──
        self._log(f"\n{'='*50}")
        self._log(f"Step {state.step + 1}/{state.max_steps}")
        self._log(f"  Agent at ({state.agent.position[0]},{state.agent.position[1]}) facing {state.agent.facing_name}")

        planner_output = self._plan_step(state, step_log)
        self._log(f"  PLAN -> action: {planner_output.action}")
        if planner_output.reasoning:
            self._log(f"         reason: {planner_output.reasoning}")

        self.current_state = FSMState.EXECUTE

        # ── EXECUTE ──
        execute_result = self.executor.execute(planner_output.action, state)
        step_log.execute_result = execute_result
        state.step += 1

        if execute_result.new_position:
            state.agent.position = execute_result.new_position
        if execute_result.new_facing:
            state.agent.facing = execute_result.new_facing

        self._log(f"  EXECUTE -> {execute_result.action_type}: {'OK' if execute_result.success else 'FAIL'}")

        if execute_result.terminated:
            self.current_state = FSMState.DONE
            state.history.append(StepRecord(
                step=state.step, fsm_state="DONE",
                action=planner_output.action,
                agent_pose=state.agent.model_copy(),
            ))
            self.step_logs.append(step_log)
            return state

        # Notify planner of action result (for adaptive replanning)
        planner_for_notify = self.action_planner if state.planner_mode == "split" else self.planner
        if hasattr(planner_for_notify, 'notify_action_result'):
            planner_for_notify.notify_action_result(execute_result.success)

        # If action failed (e.g. JumpTo target not in FOV), still parse any fallback observation
        if not execute_result.success:
            self._log(f"         feedback: {execute_result.feedback[:80]}")

        self.current_state = FSMState.PARSE

        # ── PARSE ──
        if execute_result.raw_observation:
            parser_input = ParserInput(
                raw_observation=execute_result.raw_observation,
                agent_position=state.agent.position,
                agent_facing=state.agent.facing,
                agent_facing_name=state.agent.facing_name,
            )
            parser_output = self.parser.parse(parser_input)
            step_log.parser_input = parser_input
            step_log.parser_output = parser_output

            n_vis = len(parser_output.visible_objects)
            self._log(f"  PARSE -> {n_vis} objects extracted")
            for vo in parser_output.visible_objects:
                self._log(f"    {vo.name}: {vo.ego_dir}, {vo.dist}" + (f", {vo.facing}" if vo.facing else ""))

            # Update last_visible_objects in state (for planner's JumpTo decisions)
            state.last_visible_objects = [vo.name for vo in parser_output.visible_objects]
        else:
            parser_output = ParserOutput(no_objects_visible=True)
            step_log.parser_output = parser_output
            state.last_visible_objects = []
            self._log(f"  PARSE -> no observation to parse")

        self.current_state = FSMState.UPDATE

        # ── UPDATE ──
        update_result = self.updater.update(parser_output, state)
        step_log.map_update = update_result
        self._log(f"  UPDATE -> {len(update_result.updates)} updates, {len(update_result.new_objects_discovered)} new")

        # ── BeliefDiff (CaP-Agent0 VDM-equivalent) ──
        diff = belief_diff(before_state, state)
        self._last_belief_diff = diff
        self._last_runtime_outputs = execute_result.feedback
        self._record_candidate_reacquire_attempt(
            state,
            nav_before=before_state.active_navigation_plan,
            before_agent_position=before_state.agent.position,
            executed_action=planner_output.action,
            execute_success=execute_result.success,
            parser_output=parser_output,
        )
        if diff.room_changed is not None:
            if self._room_has_local_debt(before_state, before_state.agent.room_id):
                state.room_exit_with_local_debt_count += 1
            last_fresh_step = before_state.room_last_fresh_discovery_step_by_room.get(
                before_state.agent.room_id
            )
            if (
                last_fresh_step is not None
                and before_state.step - last_fresh_step <= FRESH_DISCOVERY_EXIT_WINDOW_STEPS
            ):
                state.room_exit_after_fresh_discovery_count += 1

        # Phase 2.6: soft memory — track room step budget + last gate crossed.
        # Anti-oscillation semantics: forbid re-crossing the same gate ONLY on
        # the IMMEDIATELY next planning cycle. TTL=1 means the flag is set
        # right after a crossing, visible to exactly one downstream plan() call,
        # then auto-cleared. This prevents the "Rotate forever" deadlock where
        # a persistent flag combined with "no new objects from rotating" kept
        # the planner locked out of backtracking (seed=101 v2 post-mortem).
        room_before_action = before_state.agent.room_id
        cur_room = state.agent.room_id
        self._rooms_step_counts[cur_room] = self._rooms_step_counts.get(cur_room, 0) + 1
        if diff.room_changed is not None:
            self._reset_room_completion_tracking(state, cur_room, guarded=True)
        else:
            self._ensure_room_completion_tracking(state, cur_room)

        # A gate is only frontier-consumed once the agent ACTUALLY changes
        # rooms through it. Successful JumpTo onto the shared gate cell is not
        # enough by itself.
        if diff.room_changed is not None and self._pending_crossed_gate is not None:
            self._crossed_gate_names.add(self._pending_crossed_gate)
            self._gate_cooldown.pop(self._pending_crossed_gate, None)
            if self._pending_crossed_from_room is not None:
                door_id = self._confirm_crossing_transition(
                    state,
                    self._pending_crossed_from_room,
                    cur_room,
                    self._pending_crossed_gate,
                    visible_in_fov=False,
                )
                self._crossed_door_ids.add(door_id)
                self._door_cooldown.pop(door_id, None)
                self._clear_door_probe_sequence(
                    self._pending_crossed_door_id or self._pending_crossed_gate,
                    self._pending_crossed_from_room,
                )
            self._pending_crossed_gate = None
            self._pending_crossed_door_id = None
            self._pending_crossed_from_room = None

        # Decrement TTL: any flag from the PREVIOUS crossing expires now.
        self._last_gate_crossed = None

        # ToS semantics: JumpTo(gate) succeeds onto the gate cell, which is
        # shared between two rooms — agent.room_id may NOT change until the
        # next move steps off the gate. We therefore mark the gate "crossed"
        # the moment a successful JumpTo lands on it, regardless of room_id.
        action_str = planner_output.action or ""
        if action_str.startswith("JumpTo(") and execute_result.success:
            target = action_str[len("JumpTo("):-1].strip()
            obj = state.objects.get(target)
            if obj is not None and obj.is_gate:
                self._last_gate_crossed = target
                if diff.room_changed is not None:
                    self._crossed_gate_names.add(target)
                    self._gate_cooldown.pop(target, None)
                    self._pending_crossed_gate = None
                    door_id = self._confirm_crossing_transition(
                        state,
                        room_before_action,
                        cur_room,
                        target,
                        visible_in_fov=True,
                    )
                    self._crossed_door_ids.add(door_id)
                    self._door_cooldown.pop(door_id, None)
                    self._pending_crossed_door_id = None
                    self._pending_crossed_from_room = None
                    self._clear_door_probe_sequence(door_id, room_before_action)
                else:
                    # Gate-cell delay / retry-suppression semantics:
                    # keep frontier truth intact, but temporarily discourage
                    # repeating the exact same gate after a no-progress retry.
                    self._gate_cooldown[target] = state.step + GATE_COOLDOWN_STEPS
                    self._pending_crossed_gate = target
                    self._pending_crossed_door_id = None
                    self._pending_crossed_from_room = room_before_action
        # (room discovery tracking now handled by _bayesian_update)

        # Stash on the step log so trace replay can show it
        if step_log.state_snapshot is None:
            step_log.state_snapshot = {}
        # Use a side-channel field name to avoid breaking existing schema
        step_log_extra = json.loads(diff.model_dump_json())
        if diff.is_meaningful:
            self._log(f"  DIFF -> {diff.narrative}")
        self._record_room_completion_evidence(state, diff)
        self._record_room_fresh_discovery_signal(state, diff)

        # ── BAYESIAN UPDATE ──
        # Compare LLM's structured prediction (2 bools) against actual
        # evidence. Update per-instance beliefs (room, gate). The potential
        # map is recomputed from beliefs at the start of each planning step.
        plan_record = self._bayesian_update(
            planner_output, before_state, state, diff, visited_rooms_prev
        )
        self._recent_plan_records.append(plan_record)
        self._visited_rooms.add(state.agent.room_id)
        step_log.plan_record = plan_record
        self._log(
            f"  BAYES -> expected(room_chg={planner_output.expected.room_change}, "
            f"new_obj={planner_output.expected.new_objects}) "
            f"actual(room_chg={diff.room_changed is not None}, "
            f"new_obj={len(diff.new_objects)>0})"
        )

        # ── WAYPOINT UPDATE ──
        self._update_waypoint(planner_output, before_state, after=state, diff=diff)
        self._sync_navigation_state(state)

        self.current_state = FSMState.CHECK

        # ── CHECK ──
        check_result = self.checker.check(update_result, state)
        step_log.conflict_check = check_result

        if check_result.should_terminate:
            self._log(f"  CHECK -> terminate: {check_result.termination_reason}")
        elif check_result.has_conflicts:
            self._log(f"  CHECK -> {len(check_result.conflicts)} conflicts detected")
        else:
            self._log(f"  CHECK -> no conflicts, continue")

        next_st = next_state_after_check(check_result.should_terminate, check_result.has_conflicts)

        # ── REVISE (if needed) ──
        if next_st == FSMState.REVISE:
            self.current_state = FSMState.REVISE

            from ..core.schemas import ObjectBeliefSummary, ConflictDetail
            current_beliefs = {
                name: ObjectBeliefSummary(
                    position=obj.position,
                    facing=obj.facing,
                    confidence=obj.confidence,
                    last_seen_step=obj.last_seen_step,
                )
                for name, obj in state.objects.items()
                if obj.observed
            }
            revision_input = RevisionInput(
                conflicts=check_result.conflicts,
                current_belief=current_beliefs,
                new_observation_summary=execute_result.feedback,
            )
            revision_output = self.reviser.revise(revision_input)
            step_log.revision_input = revision_input
            step_log.revision_output = revision_output

            for dec in revision_output.decisions:
                self._log(f"  REVISE -> {dec.object_name}: {dec.decision}")

            # Apply revision decisions to state. Pass the pre-update
            # snapshot so `keep` can roll back to the OLD belief values.
            self._apply_revisions(revision_output, state, update_result.pre_update_snapshot)

            self.current_state = FSMState.PLAN
        else:
            self.current_state = next_st

        # Record history
        state.history.append(StepRecord(
            step=state.step,
            fsm_state=self.current_state.value,
            action=planner_output.action,
            observation_summary=f"{len(parser_output.visible_objects)} objects" if parser_output.visible_objects else "none",
            agent_pose=state.agent.model_copy(),
            conflicts_detected=[c.object_name for c in check_result.conflicts],
        ))

        snapshot = json.loads(state.model_dump_json())
        snapshot["_belief_diff"] = step_log_extra
        step_log.state_snapshot = snapshot
        self.step_logs.append(step_log)
        if self.trace is not None:
            self.trace.write(step_log)

        return state

    def _plan_step(self, state: SharedState, step_log: FSMStepLog) -> PlannerOutput:
        if state.planner_mode != "split":
            planner_input = self._build_planner_input(state)
            planner_output = self.planner.plan(planner_input)
            step_log.planner_input = planner_input
            step_log.planner_output = planner_output
            return planner_output

        if self.waypoint_planner is None or self.action_planner is None:
            raise RuntimeError(
                "planner_mode=split requires both waypoint_planner and action_planner."
            )

        self._sync_navigation_state(state)
        waypoint_replan_reason = self._split_waypoint_replan_reason(state)
        if waypoint_replan_reason is not None:
            waypoint_input = self._build_waypoint_planner_input(state, waypoint_replan_reason)
            waypoint_output = self.waypoint_planner.plan(waypoint_input)
            step_log.waypoint_planner_input = waypoint_input
            step_log.waypoint_planner_output = waypoint_output
            self._apply_waypoint_decision(state, waypoint_output)
            self._sync_navigation_state(state)

        action_input = self._build_action_planner_input(state)
        action_output = self.action_planner.plan(action_input)
        action_output = self._guard_split_action_output(state, action_input, action_output)
        planner_output = self._planner_output_from_action_output(action_output)
        step_log.action_planner_input = action_input
        step_log.action_planner_output = action_output
        step_log.planner_output = planner_output
        return planner_output

    @staticmethod
    def _split_waypoint_type(waypoint_type: str | None) -> str | None:
        if waypoint_type == "gate":
            return "door"
        return waypoint_type

    @staticmethod
    def _legacy_waypoint_type(waypoint_type: str | None) -> str:
        if waypoint_type == "door":
            return "gate"
        return waypoint_type or "scan"

    @staticmethod
    def _is_door_id(value: str | None) -> bool:
        return bool(value) and value.startswith("door_")

    def _new_door_id(self) -> str:
        door_id = f"door_{self._next_door_id}"
        self._next_door_id += 1
        return door_id

    def _find_room_door_hypothesis(
        self,
        state: SharedState,
        room_id: int,
        observed_label: str,
    ) -> DoorHypothesis | None:
        for hyp in state.door_hypotheses.values():
            if observed_label in hyp.observed_labels and room_id in hyp.seen_from_rooms:
                return hyp
        return None

    def _door_id_for_label_in_room(
        self,
        state: SharedState,
        room_id: int,
        observed_label: str,
    ) -> str | None:
        hyp = self._find_room_door_hypothesis(state, room_id, observed_label)
        return hyp.door_id if hyp is not None else None

    def _record_door_label_observation(
        self,
        state: SharedState,
        room_id: int,
        observed_label: str,
        *,
        visible_in_fov: bool = True,
    ) -> None:
        existing_obs = next(
            (
                obs for obs in state.door_label_observations
                if obs.observed_label == observed_label
                and obs.observed_from_room == room_id
                and obs.step == state.step
            ),
            None,
        )
        if existing_obs is None:
            state.door_label_observations.append(
                DoorLabelObservation(
                    observed_label=observed_label,
                    observed_from_room=room_id,
                    step=state.step,
                    visible_in_fov=visible_in_fov,
                )
            )

    def _ensure_partial_door_hypothesis_for_transition(
        self,
        state: SharedState,
        source_room: int,
        observed_label: str,
    ) -> str:
        hyp = self._find_room_door_hypothesis(state, source_room, observed_label)
        if hyp is None:
            door_id = self._new_door_id()
            hyp = DoorHypothesis(
                door_id=door_id,
                observed_labels=[observed_label],
                seen_from_rooms=[source_room],
                room_a=source_room,
                confidence=0.3,
            )
            state.door_hypotheses[door_id] = hyp
        else:
            door_id = hyp.door_id
            if observed_label not in hyp.observed_labels:
                hyp.observed_labels.append(observed_label)
            if source_room not in hyp.seen_from_rooms:
                hyp.seen_from_rooms.append(source_room)
            hyp.confidence = max(hyp.confidence, 0.3)
        self._door_ids_seen_per_room.setdefault(source_room, set()).add(door_id)
        return door_id

    def _confirm_crossing_transition(
        self,
        state: SharedState,
        source_room: int,
        target_room: int,
        observed_label: str,
        *,
        visible_in_fov: bool,
    ) -> str:
        self._record_door_label_observation(
            state,
            source_room,
            observed_label,
            visible_in_fov=visible_in_fov,
        )
        self._record_gate_room_edge(source_room, observed_label)
        self._record_gate_room_edge(target_room, observed_label)
        door_id = self._ensure_partial_door_hypothesis_for_transition(
            state,
            source_room,
            observed_label,
        )
        self._merge_or_resolve_door_hypothesis(
            state,
            door_id,
            source_room,
            target_room,
            observed_label,
        )
        return door_id

    def _observe_door_label(
        self,
        state: SharedState,
        room_id: int,
        observed_label: str,
        *,
        visible_in_fov: bool = True,
    ) -> str:
        # Legacy helper kept for unit-test scaffolding. Runtime controller logic
        # must not call this on mere gate sighting; Slice A only allows
        # transition evidence to create structural door memory.
        self._record_door_label_observation(
            state,
            room_id,
            observed_label,
            visible_in_fov=visible_in_fov,
        )
        hyp = self._find_room_door_hypothesis(state, room_id, observed_label)
        if hyp is None:
            door_id = self._new_door_id()
            hyp = DoorHypothesis(
                door_id=door_id,
                observed_labels=[observed_label],
                seen_from_rooms=[room_id],
                room_a=room_id,
                confidence=0.3,
            )
            state.door_hypotheses[door_id] = hyp
        else:
            door_id = hyp.door_id
            if observed_label not in hyp.observed_labels:
                hyp.observed_labels.append(observed_label)
            if room_id not in hyp.seen_from_rooms:
                hyp.seen_from_rooms.append(room_id)
            hyp.confidence = max(hyp.confidence, 0.3)

        self._door_ids_seen_per_room.setdefault(room_id, set()).add(door_id)
        return door_id

    def _merge_or_resolve_door_hypothesis(
        self,
        state: SharedState,
        door_id: str,
        source_room: int,
        target_room: int,
        observed_label: str,
    ) -> None:
        hyp = state.door_hypotheses.get(door_id)
        if hyp is None:
            return

        if observed_label not in hyp.observed_labels:
            hyp.observed_labels.append(observed_label)
        if source_room not in hyp.seen_from_rooms:
            hyp.seen_from_rooms.append(source_room)

        if hyp.room_a != source_room and hyp.room_b != source_room:
            if hyp.room_b is None:
                hyp.room_b = source_room
            else:
                hyp.status = "ambiguous"
                return

        other = self._find_mergeable_target_door(
            state,
            door_id,
            source_room,
            target_room,
            observed_label,
        )
        if other is not None:
            self._merge_partial_door_hypotheses(
                state,
                primary_door_id=door_id,
                secondary_door_id=other.door_id,
            )
            hyp = state.door_hypotheses.get(door_id)
            if hyp is None:
                return

        if target_room not in hyp.seen_from_rooms:
            hyp.seen_from_rooms.append(target_room)

        endpoints = {room for room in (hyp.room_a, hyp.room_b) if room is not None}
        desired_endpoints = {source_room, target_room}
        if endpoints == {source_room}:
            hyp.room_b = target_room
        elif endpoints == {target_room}:
            if hyp.room_a == target_room and hyp.room_b is None:
                hyp.room_b = source_room
            else:
                hyp.status = "ambiguous"
                hyp.confidence = max(hyp.confidence, 0.6)
                return
        elif endpoints != desired_endpoints:
            hyp.status = "ambiguous"
            hyp.confidence = max(hyp.confidence, 0.6)
            return

        hyp.status = "resolved"
        hyp.confidence = max(hyp.confidence, 0.9)
        canonical_label = sorted(hyp.observed_labels)[0] if hyp.observed_labels else observed_label
        state.door_instances[door_id] = DoorInstance(
            door_id=door_id,
            room_a=hyp.room_a,
            room_b=hyp.room_b,  # type: ignore[arg-type]
            canonical_label=canonical_label,
        )
        self._door_ids_seen_per_room.setdefault(source_room, set()).add(door_id)
        self._door_ids_seen_per_room.setdefault(target_room, set()).add(door_id)

    def _find_mergeable_target_door(
        self,
        state: SharedState,
        door_id: str,
        source_room: int,
        target_room: int,
        observed_label: str,
    ) -> DoorHypothesis | None:
        """Find a conservative target-side partial anchor to merge via crossing evidence.

        A mere shared label is not enough. We only merge when the target room has
        exactly one partial same-label door hypothesis anchored there and that
        hypothesis has not already committed to a conflicting room-pair.
        """
        candidates: list[DoorHypothesis] = []
        for other in state.door_hypotheses.values():
            if other.door_id == door_id:
                continue
            if observed_label not in other.observed_labels:
                continue
            if target_room not in other.seen_from_rooms:
                continue
            if other.status != "partial":
                continue
            other_endpoints = {room for room in (other.room_a, other.room_b) if room is not None}
            if other_endpoints != {target_room}:
                continue
            if source_room in other_endpoints:
                continue
            candidates.append(other)
        if len(candidates) != 1:
            return None
        return candidates[0]

    def _merge_partial_door_hypotheses(
        self,
        state: SharedState,
        *,
        primary_door_id: str,
        secondary_door_id: str,
    ) -> None:
        primary = state.door_hypotheses.get(primary_door_id)
        secondary = state.door_hypotheses.get(secondary_door_id)
        if primary is None or secondary is None:
            return
        for label in secondary.observed_labels:
            if label not in primary.observed_labels:
                primary.observed_labels.append(label)
        for room in secondary.seen_from_rooms:
            if room not in primary.seen_from_rooms:
                primary.seen_from_rooms.append(room)
            self._door_ids_seen_per_room.setdefault(room, set()).discard(secondary_door_id)
            self._door_ids_seen_per_room.setdefault(room, set()).add(primary_door_id)
        if secondary.room_b is not None and primary.room_b is None:
            primary.room_b = secondary.room_b
        primary.confidence = max(primary.confidence, secondary.confidence)
        state.door_hypotheses.pop(secondary_door_id, None)
        state.door_instances.pop(secondary_door_id, None)

    def _resolve_visible_anchor_for_door(
        self,
        door_id: str | None,
        state: SharedState,
        *,
        room_id: int | None = None,
    ) -> str | None:
        if door_id is None:
            return None
        room_id = state.agent.room_id if room_id is None else room_id
        hyp = state.door_hypotheses.get(door_id)
        if hyp is None:
            return None
        for label in hyp.observed_labels:
            obj = state.objects.get(label)
            if (
                label in state.last_visible_objects
                and obj is not None
                and obj.is_gate
                and obj.observed
                and room_id == state.agent.room_id
            ):
                return label
        if hyp.observed_labels:
            return hyp.observed_labels[0]
        inst = state.door_instances.get(door_id)
        if inst is not None:
            return inst.canonical_label
        return None

    def _known_uncrossed_doors(self, state: SharedState) -> list[str]:
        all_doors = {
            door_id
            for room_doors in self._door_ids_seen_per_room.values()
            for door_id in room_doors
        }
        return sorted(all_doors - self._crossed_door_ids)

    def _door_catalog_lines(self, state: SharedState) -> list[str]:
        lines: list[str] = []
        for door_id, hyp in sorted(state.door_hypotheses.items()):
            labels = ",".join(sorted(hyp.observed_labels)) or "(none)"
            seen_rooms = ",".join(str(r) for r in sorted(hyp.seen_from_rooms))
            anchor = self._resolve_visible_anchor_for_door(door_id, state)
            extra = f" visible_anchor={anchor}" if anchor else ""
            lines.append(
                f"{door_id}: labels=[{labels}] rooms=[{seen_rooms}] status={hyp.status}{extra}"
            )
        return lines

    def _executor_env(self):
        env = getattr(self.executor, "env", None)
        if env is not None:
            return env
        if hasattr(self.executor, "room") and hasattr(self.executor, "mgr"):
            return self.executor
        return None

    def _room_id_from_mask_position(self, position: list[int] | None) -> int | None:
        if position is None:
            return None
        env = self._executor_env()
        room = getattr(env, "room", None)
        mask = getattr(room, "mask", None)
        if mask is None:
            return None
        x, y = int(position[0]), int(position[1])
        if x < 0 or y < 0 or x >= mask.shape[0] or y >= mask.shape[1]:
            return None
        cell = int(mask[x, y])
        if 0 < cell < 100:
            return cell
        if cell == 100:
            neighbors = {
                int(mask[nx, ny])
                for dx, dy in ((0, 1), (1, 0), (0, -1), (-1, 0))
                for nx, ny in [(x + dx, y + dy)]
                if 0 <= nx < mask.shape[0]
                and 0 <= ny < mask.shape[1]
                and 0 < int(mask[nx, ny]) < 100
            }
            if len(neighbors) == 1:
                return next(iter(neighbors))
        return None

    def _reassign_observed_room_ids_from_mask(
        self,
        update_result: MapUpdateResult,
        state: SharedState,
    ) -> None:
        """Disabled in non-oracle runtime: env mask/gates cannot be control truth."""
        return

    @staticmethod
    def _rotation_to_face(current_facing: list[int], desired_facing: tuple[int, int]) -> int | None:
        directions = [(0, 1), (1, 0), (0, -1), (-1, 0)]
        try:
            current_idx = directions.index(tuple(current_facing))
            desired_idx = directions.index(desired_facing)
        except ValueError:
            return None
        delta = (desired_idx - current_idx) % 4
        return {0: 0, 1: 90, 2: 180, 3: -90}[delta]

    @staticmethod
    def _direction_toward_position(
        agent_position: list[int],
        target_position: list[int],
    ) -> tuple[int, int] | None:
        dx = int(target_position[0] - agent_position[0])
        dy = int(target_position[1] - agent_position[1])
        if dx == 0 and dy == 0:
            return None
        if abs(dx) >= abs(dy) and dx != 0:
            return (1 if dx > 0 else -1, 0)
        if dy != 0:
            return (0, 1 if dy > 0 else -1)
        return None

    @staticmethod
    def _secondary_direction_toward_position(
        agent_position: list[int],
        target_position: list[int],
    ) -> tuple[int, int] | None:
        dx = int(target_position[0] - agent_position[0])
        dy = int(target_position[1] - agent_position[1])
        if dx == 0 or dy == 0:
            return None
        if abs(dx) >= abs(dy):
            return (0, 1 if dy > 0 else -1)
        return (1 if dx > 0 else -1, 0)

    @staticmethod
    def _is_position_close(
        agent_position: list[int] | None,
        target_position: list[int] | None,
        *,
        tolerance: int = 2,
    ) -> bool:
        if agent_position is None or target_position is None:
            return False
        return (
            abs(int(agent_position[0]) - int(target_position[0]))
            + abs(int(agent_position[1]) - int(target_position[1]))
        ) <= tolerance

    def _door_probe_key(
        self,
        state: SharedState,
        nav: NavigationPlan,
    ) -> tuple[str, int] | None:
        door_token = nav.preferred_exit_door_id or nav.target_door_id
        if door_token is None:
            door_token = nav.preferred_exit_label or nav.target_door_label
        if door_token is None:
            return None
        return (door_token, int(state.agent.room_id))

    def _next_door_probe_action(
        self,
        state: SharedState,
        nav: NavigationPlan,
    ) -> str | None:
        key = self._door_probe_key(state, nav)
        if key is None:
            return None
        if key not in self._door_probe_sequences:
            self._door_probe_sequences[key] = deque(
                [
                    "MoveForward()",
                    "Rotate(90)",
                    "MoveForward()",
                    "Rotate(90)",
                    "MoveForward()",
                    "Rotate(90)",
                    "MoveForward()",
                ]
            )
        sequence = self._door_probe_sequences[key]
        if not sequence:
            door_token = nav.preferred_exit_door_id or nav.target_door_id
            gate_label = nav.preferred_exit_label or nav.target_door_label
            if door_token is not None:
                self._door_cooldown[door_token] = max(
                    self._door_cooldown.get(door_token, 0),
                    state.step + GATE_COOLDOWN_STEPS,
                )
                self._waypoint_cooldown[f"door:{door_token}"] = max(
                    self._waypoint_cooldown.get(f"door:{door_token}", 0),
                    state.step + WAYPOINT_COOLDOWN_STEPS,
                )
            elif gate_label is not None:
                self._gate_cooldown[gate_label] = max(
                    self._gate_cooldown.get(gate_label, 0),
                    state.step + GATE_COOLDOWN_STEPS,
                )
                self._waypoint_cooldown[f"gate:{gate_label}"] = max(
                    self._waypoint_cooldown.get(f"gate:{gate_label}", 0),
                    state.step + WAYPOINT_COOLDOWN_STEPS,
                )
            if (
                self._pending_crossed_from_room == state.agent.room_id
                and (
                    (door_token is not None and self._pending_crossed_door_id == door_token)
                    or (door_token is None and gate_label is not None and self._pending_crossed_gate == gate_label)
                )
            ):
                self._pending_crossed_door_id = None
                self._pending_crossed_gate = None
                self._pending_crossed_from_room = None
            return None
        return sequence.popleft()

    def _clear_door_probe_sequence(
        self,
        door_token: str | None,
        room_id: int | None,
    ) -> None:
        if door_token is None or room_id is None:
            return
        self._door_probe_sequences.pop((door_token, int(room_id)), None)

    def _record_candidate_reacquire_attempt(
        self,
        state: SharedState,
        *,
        nav_before: NavigationPlan | None,
        before_agent_position: list[int] | None,
        executed_action: str | None,
        execute_success: bool,
        parser_output: ParserOutput,
    ) -> None:
        if (
            nav_before is None
            or nav_before.mode != "search_hidden_frontier"
            or nav_before.target_candidate_id is None
            or nav_before.target_candidate_label is None
            or nav_before.target_candidate_position is None
        ):
            return
        candidate: GateCandidate | None = state.gate_candidates.get(nav_before.target_candidate_id)
        if candidate is None:
            return
        if not self._candidate_is_unresolved_in_room(
            state,
            candidate.observed_from_room,
            candidate,
        ):
            return
        visible_names = {obj.name for obj in parser_output.visible_objects}
        if nav_before.target_candidate_label in visible_names:
            return
        target_jump = f"JumpTo({nav_before.target_candidate_label})"
        if executed_action == target_jump and execute_success:
            return
        if not (
            self._is_position_close(before_agent_position, nav_before.target_candidate_position)
            or self._is_position_close(state.agent.position, nav_before.target_candidate_position)
        ):
            return
        if candidate.last_approach_step == state.step:
            return
        candidate.approach_attempts += 1
        candidate.last_approach_step = state.step

    def _deterministic_navigation_override(
        self,
        state: SharedState,
        action_input: ActionPlannerInput,
        action_output: ActionPlannerOutput,
    ) -> ActionPlannerOutput | None:
        nav = action_input.navigation_plan
        if nav is None:
            return None

        if (
            nav.mode == "search_hidden_frontier"
            and nav.target_candidate_id is not None
            and nav.target_candidate_label is not None
        ):
            candidate_label = nav.target_candidate_label
            candidate_position = nav.target_candidate_position
            if candidate_label in action_input.available_jump_targets:
                forced_action = f"JumpTo({candidate_label})"
                if action_output.action == forced_action:
                    return None
                return ActionPlannerOutput(
                    action=forced_action,
                    expected=ExpectedEvidence(room_change=False, new_objects=True),
                    reasoning=(
                        f"Controller navigation override: {candidate_label} is visible, so reacquire the "
                        "unresolved gate candidate directly before resuming generic hidden-frontier scan."
                    ),
                )
            if (
                candidate_position is not None
                and list(state.agent.position) == list(candidate_position)
            ):
                forced_action = "Rotate(90)"
                if action_output.action == forced_action:
                    return None
                return ActionPlannerOutput(
                    action=forced_action,
                    expected=ExpectedEvidence(room_change=False, new_objects=True),
                    reasoning=(
                        f"Controller navigation override: the agent is already at the remembered anchor for "
                        f"{candidate_label}, so rotate to reacquire it in-view before probing elsewhere."
                    ),
                )
            if candidate_position is not None:
                secondary_facing = None
                if action_input.loop_detected:
                    secondary_facing = self._secondary_direction_toward_position(
                        state.agent.position,
                        candidate_position,
                    )
                    secondary_rotation = (
                        self._rotation_to_face(state.agent.facing, secondary_facing)
                        if secondary_facing is not None else None
                    )
                    if secondary_rotation not in (None, 0):
                        forced_action = f"Rotate({secondary_rotation})"
                        if action_output.action != forced_action:
                            return ActionPlannerOutput(
                                action=forced_action,
                                expected=ExpectedEvidence(room_change=False, new_objects=True),
                                reasoning=(
                                    f"Controller navigation override: the direct line toward {candidate_label} is "
                                    "looping, so shift onto the secondary axis before resuming candidate reacquire."
                                ),
                            )
                    if secondary_facing is not None and secondary_rotation == 0:
                        if action_output.action == "MoveForward()":
                            return None
                        return ActionPlannerOutput(
                            action="MoveForward()",
                            expected=ExpectedEvidence(room_change=False, new_objects=True),
                            reasoning=(
                                f"Controller navigation override: keep advancing along the secondary axis to escape "
                                f"the local loop while reacquiring {candidate_label}."
                            ),
                        )
                desired_facing = self._direction_toward_position(
                    state.agent.position,
                    candidate_position,
                )
                if desired_facing is not None:
                    rotation = self._rotation_to_face(state.agent.facing, desired_facing)
                    if rotation not in (None, 0):
                        forced_action = f"Rotate({rotation})"
                        if action_output.action == forced_action:
                            return None
                        return ActionPlannerOutput(
                            action=forced_action,
                            expected=ExpectedEvidence(room_change=False, new_objects=True),
                            reasoning=(
                                f"Controller navigation override: turn toward the remembered local position of "
                                f"{candidate_label} before continuing hidden-frontier search."
                            ),
                        )
                    if action_output.action == "MoveForward()":
                        return None
                    return ActionPlannerOutput(
                        action="MoveForward()",
                        expected=ExpectedEvidence(room_change=False, new_objects=True),
                        reasoning=(
                            f"Controller navigation override: advance toward the remembered local position of "
                            f"{candidate_label} to reacquire that unresolved gate candidate."
                        ),
                    )

        if nav.mode != "navigate_to_room":
            return None

        target_label = nav.preferred_exit_label or nav.target_door_label
        if not target_label:
            return None
        target_obj = state.objects.get(target_label)
        target_visible = (
            target_label in action_input.available_jump_targets
            or target_label in state.last_visible_objects
        )
        target_position = (
            target_obj.position
            if target_obj is not None
            and (
                target_visible
                or self._is_position_close(state.agent.position, target_obj.position)
                or (
                    self._pending_crossed_gate == target_label
                    and self._pending_crossed_from_room == state.agent.room_id
                )
            )
            else None
        )
        agent_near_target = self._is_position_close(state.agent.position, target_position)

        if (
            self._pending_crossed_from_room == state.agent.room_id
            and (
                (
                    self._pending_crossed_door_id is not None
                    and nav.preferred_exit_door_id == self._pending_crossed_door_id
                )
                or (
                    self._pending_crossed_door_id is None
                    and self._pending_crossed_gate is not None
                    and target_label == self._pending_crossed_gate
                )
            )
        ):
            next_probe_action = self._next_door_probe_action(state, nav)
            if next_probe_action is None:
                return None
            return ActionPlannerOutput(
                action=next_probe_action,
                expected=ExpectedEvidence(
                    room_change=(next_probe_action == "MoveForward()"),
                    new_objects=True,
                ),
                reasoning=(
                    f"Controller navigation override: doorway probe for {target_label} is still in progress, "
                    "so continue the local transition sequence even if the label is not currently in view."
                ),
            )

        if (
            target_position is not None
            and agent_near_target
        ):
            next_probe_action = self._next_door_probe_action(state, nav)
            if next_probe_action is None:
                return None
            return ActionPlannerOutput(
                action=next_probe_action,
                expected=ExpectedEvidence(
                    room_change=(next_probe_action == "MoveForward()"),
                    new_objects=True,
                ),
                reasoning=(
                    f"Controller navigation override: the agent is already on {target_label}, "
                    "so use the doorway probe sequence based on actual transition evidence rather "
                    "than hidden geometry."
                ),
            )

        if target_label in action_input.available_jump_targets:
            forced_action = f"JumpTo({target_label})"
            if action_output.action == forced_action:
                return None
            return ActionPlannerOutput(
                action=forced_action,
                expected=ExpectedEvidence(room_change=False, new_objects=True),
                reasoning=(
                    f"Controller navigation override: {target_label} is visible and is the current "
                    "navigation target, so jump directly to the doorway anchor."
                ),
            )

        if target_position is not None:
            desired_facing = self._direction_toward_position(
                state.agent.position,
                target_position,
            )
            if desired_facing is None:
                return None
            rotation = self._rotation_to_face(state.agent.facing, desired_facing)
            if rotation not in (None, 0):
                forced_action = f"Rotate({rotation})"
                if action_output.action == forced_action:
                    return None
                return ActionPlannerOutput(
                    action=forced_action,
                    expected=ExpectedEvidence(room_change=False, new_objects=True),
                    reasoning=(
                        f"Controller navigation override: rotate toward the known position of "
                        f"{target_label} before attempting the room transition."
                    ),
                )

        return None

    def _guard_split_action_output(
        self,
        state: SharedState,
        action_input: ActionPlannerInput,
        action_output: ActionPlannerOutput,
    ) -> ActionPlannerOutput:
        deterministic = self._deterministic_navigation_override(
            state,
            action_input,
            action_output,
        )
        if deterministic is not None:
            return deterministic
        nav = action_input.navigation_plan
        if (
            nav is not None
            and nav.mode == "search_hidden_frontier"
        ):
            committed = self._active_gate_candidate_commitment(
                state,
                room_id=state.agent.room_id,
            )
            if committed is not None and action_output.action.startswith("JumpTo("):
                _, candidate = committed
                committed_label = self._gate_candidate_top_label(candidate)
                chosen_label = action_output.action[len("JumpTo("):-1].strip()
                if committed_label is not None and chosen_label != committed_label:
                    if committed_label in action_input.available_jump_targets:
                        return ActionPlannerOutput(
                            action=f"JumpTo({committed_label})",
                            expected=ExpectedEvidence(room_change=False, new_objects=True),
                            reasoning=(
                                f"Controller guardrail: the short fresh-candidate commitment in room "
                                f"{state.agent.room_id} is still targeting {committed_label}, so do not "
                                f"switch to {chosen_label} yet."
                            ),
                        )
                    fallback = "MoveForward()" if action_input.loop_detected else "Rotate(90)"
                    return ActionPlannerOutput(
                        action=fallback,
                        expected=ExpectedEvidence(room_change=False, new_objects=True),
                        reasoning=(
                            f"Controller guardrail: the short fresh-candidate commitment in room "
                            f"{state.agent.room_id} is still active for {committed_label}, so keep probing "
                            "locally instead of jumping to a different doorway."
                        ),
                    )
            unresolved_labels = self._unresolved_gate_candidate_labels(
                state,
                state.agent.room_id,
            )
            if unresolved_labels and action_output.action.startswith("JumpTo("):
                target_label = action_output.action[len("JumpTo("):-1].strip()
                if target_label not in unresolved_labels:
                    visible_unresolved = [
                        label for label in unresolved_labels
                        if label in action_input.available_jump_targets
                    ]
                    if visible_unresolved:
                        chosen_label = visible_unresolved[0]
                        return ActionPlannerOutput(
                            action=f"JumpTo({chosen_label})",
                            expected=ExpectedEvidence(room_change=False, new_objects=True),
                            reasoning=(
                                f"Controller guardrail: room {state.agent.room_id} still has an unresolved gate "
                                f"candidate ({chosen_label}), so do not leave via resolved doorway {target_label} yet."
                            ),
                        )
                    fallback = "MoveForward()" if action_input.loop_detected else "Rotate(90)"
                    return ActionPlannerOutput(
                        action=fallback,
                        expected=ExpectedEvidence(room_change=False, new_objects=True),
                        reasoning=(
                            f"Controller guardrail: room {state.agent.room_id} still has unresolved gate "
                            "candidates, so keep probing locally instead of leaving through a resolved doorway."
                        ),
                    )
            if (
                action_input.loop_detected
                and not action_input.available_jump_targets
                and self._recent_noop_moveforward_streak(state)
            ):
                return ActionPlannerOutput(
                    action="Rotate(90)",
                    expected=ExpectedEvidence(room_change=False, new_objects=True),
                    reasoning=(
                        "Controller guardrail: hidden-frontier probing has repeated blocked forward moves "
                        "from the same pose, so rotate once to break the no-op deadlock before probing again."
                    ),
                )
            if (
                action_input.loop_detected
                and action_output.action in {"Rotate(90)", "Rotate(-90)", "Rotate(180)", "Observe()"}
            ):
                return ActionPlannerOutput(
                    action="MoveForward()",
                    expected=ExpectedEvidence(room_change=False, new_objects=True),
                    reasoning=(
                        "Controller guardrail: hidden-frontier search is spinning in place, "
                        "so probe a new vantage instead of repeating another stationary scan."
                    ),
                )
        if nav is None or nav.mode != "navigate_to_room":
            return action_output
        target_label = nav.preferred_exit_label or nav.target_door_label
        if target_label and target_label in action_input.available_jump_targets:
            return action_output
        if not action_input.loop_detected:
            return action_output
        if action_output.action not in {"Rotate(180)", "Observe()"}:
            return action_output
        return ActionPlannerOutput(
            action="MoveForward()",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
            reasoning=(
                "Controller guardrail: target door is not visible and the agent is stuck in a local loop, "
                "so probe deeper instead of repeating a stationary rotate."
            ),
        )

    def _known_uncrossed_gates(self) -> list[str]:
        return sorted(
            {g for room_gates in self._gates_seen_per_room.values() for g in room_gates}
            - self._crossed_gate_names
        )

    def _waypoints_on_cooldown(self, state: SharedState, *, split_labels: bool = False) -> list[str]:
        keys = []
        for key, expiry_step in self._waypoint_cooldown.items():
            if expiry_step <= state.step:
                continue
            if split_labels and key.startswith("gate:"):
                keys.append("door:" + key.split(":", 1)[1])
            else:
                keys.append(key)
        return sorted(keys)

    def _active_waypoint_summary(
        self,
        *,
        split_labels: bool = False,
    ) -> tuple[str | None, str | None]:
        aw = self._active_waypoint
        if aw is None:
            return None, None
        waypoint_type = self._split_waypoint_type(aw.waypoint_type) if split_labels else aw.waypoint_type
        return (
            f"Active waypoint: {waypoint_type}:{aw.waypoint_target} "
            f"(age={aw.age_steps}, progress={aw.progress_steps}, stalled={aw.stalled_steps})",
            self._waypoint_stall_summary(),
        )

    def _split_waypoint_replan_reason(self, state: SharedState) -> str | None:
        if self._active_waypoint is None:
            return "no active waypoint"
        stall_warning = self._waypoint_stall_summary()
        if stall_warning:
            return stall_warning
        nav = state.active_navigation_plan
        if nav is not None and nav.invalid_reason:
            return f"navigation invalid: {nav.invalid_reason}"
        if self._last_waypoint_room_id is not None and self._last_waypoint_room_id != state.agent.room_id:
            return (
                f"room transition moved the agent from room {self._last_waypoint_room_id} "
                f"to room {state.agent.room_id}"
            )
        if (
            self._last_waypoint_room_state is not None
            and self._last_waypoint_room_state != state.room_state
        ):
            return (
                f"room_state changed from {self._last_waypoint_room_state} "
                f"to {state.room_state}"
            )
        return None

    def _build_waypoint_planner_input(
        self,
        state: SharedState,
        waypoint_replan_reason: str,
    ) -> WaypointPlannerInput:
        wp_summary, _ = self._active_waypoint_summary(split_labels=True)
        potentials = self._potential_map_fields(state)
        legacy_graph = self._graph_fields()
        door_graph = self._door_graph_fields(state)
        room_unresolved_candidate_counts = {
            room_id: self._unresolved_gate_candidate_count(state, room_id)
            for room_id in sorted(self._visited_rooms)
        }
        return WaypointPlannerInput(
            task_goal=state.task.goal if state.task else None,
            step=state.step,
            remaining_steps=state.remaining_steps(),
            agent_position=state.agent.position,
            agent_facing=state.agent.facing_name,
            agent_room_id=state.agent.room_id,
            room_state=state.room_state,
            room_state_reason=state.room_state_reason,
            visited_room_ids=sorted(self._visited_rooms),
            total_rooms=state.total_rooms,
            room_gate_graph=legacy_graph["room_gate_graph"],
            gate_room_graph=legacy_graph["gate_room_graph"],
            known_uncrossed_gates=self._known_uncrossed_gates(),
            gates_on_cooldown=sorted(
                g for g, expiry_step in self._gate_cooldown.items() if expiry_step > state.step
            ),
            room_door_graph=door_graph["room_door_graph"],
            door_room_graph=door_graph["door_room_graph"],
            known_uncrossed_doors=self._known_uncrossed_doors(state),
            doors_on_cooldown=sorted(
                door_id for door_id, expiry_step in self._door_cooldown.items() if expiry_step > state.step
            ),
            waypoints_on_cooldown=self._waypoints_on_cooldown(state, split_labels=True),
            door_potentials=potentials.get("door_potentials", {}),
            door_catalog_lines=self._door_catalog_lines(state),
            room_potentials=potentials["room_potentials"],
            gate_potentials=potentials["gate_potentials"],
            room_unresolved_candidate_counts=room_unresolved_candidate_counts,
            frontier_hidden=potentials["frontier_hidden"],
            active_waypoint_type=self._split_waypoint_type(
                self._active_waypoint.waypoint_type if self._active_waypoint else None
            ),
            active_waypoint_target=self._active_waypoint.waypoint_target if self._active_waypoint else None,
            active_waypoint_summary=wp_summary,
            navigation_invalid_reason=(
                state.active_navigation_plan.invalid_reason
                if state.active_navigation_plan is not None else None
            ),
            waypoint_replan_reason=waypoint_replan_reason,
            belief_diff_narrative=(
                self._last_belief_diff.narrative if self._last_belief_diff else None
            ),
            runtime_outputs=self._last_runtime_outputs,
        )

    def _build_action_planner_input(self, state: SharedState) -> ActionPlannerInput:
        visible_names = set(state.last_visible_objects)
        observed = [
            ObservedObjectSummary(
                name=obj.name,
                position=obj.position,
                room_id=obj.room_id,
                is_gate=obj.is_gate,
                confidence=obj.confidence,
            )
            for obj in state.get_observed_objects()
            if obj.name in visible_names
        ]
        recent_actions, recent_positions = self._recent_trajectory(state)
        loop_detected, loop_summary = self._detect_recent_loop(
            state, recent_actions, recent_positions
        )
        wp_summary, _ = self._active_waypoint_summary(split_labels=True)
        active_waypoint_target = self._active_waypoint.waypoint_target if self._active_waypoint else None
        if active_waypoint_target is not None and not self._is_door_id(active_waypoint_target):
            active_waypoint_target = self._door_id_for_label_in_room(
                state,
                state.agent.room_id,
                active_waypoint_target,
            ) or active_waypoint_target
        return ActionPlannerInput(
            task_goal=state.task.goal if state.task else None,
            step=state.step,
            remaining_steps=state.remaining_steps(),
            agent_position=state.agent.position,
            agent_facing=state.agent.facing_name,
            agent_room_id=state.agent.room_id,
            room_state=state.room_state,
            observed_objects=observed,
            available_jump_targets=state.last_visible_objects,
            active_waypoint_type=self._split_waypoint_type(
                self._active_waypoint.waypoint_type if self._active_waypoint else None
            ),
            active_waypoint_target=active_waypoint_target,
            active_waypoint_summary=wp_summary,
            navigation_plan=state.active_navigation_plan,
            known_uncrossed_gates=self._known_uncrossed_gates(),
            gates_on_cooldown=sorted(
                g for g, expiry_step in self._gate_cooldown.items() if expiry_step > state.step
            ),
            known_uncrossed_doors=self._known_uncrossed_doors(state),
            doors_on_cooldown=sorted(
                door_id for door_id, expiry_step in self._door_cooldown.items() if expiry_step > state.step
            ),
            door_catalog_lines=self._door_catalog_lines(state),
            waypoints_on_cooldown=self._waypoints_on_cooldown(state, split_labels=True),
            belief_diff_narrative=(
                self._last_belief_diff.narrative if self._last_belief_diff else None
            ),
            # Action planning is a high-frequency local decision. Feeding both the
            # semantic diff and the raw previous runtime feedback overloaded the
            # prompt without clear benefit; keep runtime feedback for the
            # low-frequency waypoint planner, but omit it here.
            runtime_outputs=None,
            loop_detected=loop_detected,
            loop_summary=loop_summary,
        )

    def _apply_waypoint_decision(
        self,
        state: SharedState,
        waypoint_output: WaypointPlannerOutput,
    ) -> None:
        if waypoint_output.decision == "keep" and self._active_waypoint is None:
            waypoint_output = WaypointPlannerOutput(
                decision="replace",
                waypoint_type="scan",
                waypoint_target="current_room",
                reasoning=waypoint_output.reasoning or "no active waypoint to keep",
            )

        if waypoint_output.decision == "replace":
            waypoint_type = self._legacy_waypoint_type(waypoint_output.waypoint_type)
            waypoint_target = waypoint_output.waypoint_target or "current_room"
            if waypoint_type == "gate" and not self._is_door_id(waypoint_target):
                waypoint_target = self._door_id_for_label_in_room(
                    state,
                    state.agent.room_id,
                    waypoint_target,
                ) or waypoint_target
            split_cooldown = set(self._waypoints_on_cooldown(state, split_labels=True))
            wp_key = f"{self._split_waypoint_type(waypoint_type)}:{waypoint_target}"
            if wp_key in split_cooldown:
                potentials = self._potential_map_fields(state)
                alt_doors = [
                    door_id for door_id in self._known_uncrossed_doors(state)
                    if f"door:{door_id}" not in split_cooldown
                ]
                if alt_doors:
                    waypoint_type = "gate"
                    waypoint_target = max(
                        alt_doors,
                        key=lambda door_id: potentials.get("door_potentials", {}).get(door_id, 0.0),
                    )
                else:
                    waypoint_type = "scan"
                    waypoint_target = "current_room"
            if (
                self._active_waypoint is None
                or self._active_waypoint.waypoint_type != waypoint_type
                or self._active_waypoint.waypoint_target != waypoint_target
            ):
                self._active_waypoint = ActiveWaypoint(
                    waypoint_type=waypoint_type,
                    waypoint_target=waypoint_target,
                )
            self._log(
                f"  WAYPOINT-PLAN -> replace {waypoint_output.waypoint_type}:{waypoint_target}"
                + (f" ({waypoint_output.reasoning})" if waypoint_output.reasoning else "")
            )
        else:
            self._log(
                "  WAYPOINT-PLAN -> keep current waypoint"
                + (f" ({waypoint_output.reasoning})" if waypoint_output.reasoning else "")
            )

        self._last_waypoint_room_id = state.agent.room_id
        self._last_waypoint_room_state = state.room_state

    def _planner_output_from_action_output(
        self,
        action_output: ActionPlannerOutput,
    ) -> PlannerOutput:
        waypoint_type = self._active_waypoint.waypoint_type if self._active_waypoint else "scan"
        waypoint_target = self._active_waypoint.waypoint_target if self._active_waypoint else "current_room"
        return PlannerOutput(
            action=action_output.action,
            reasoning=action_output.reasoning,
            expected=action_output.expected,
            waypoint_type=waypoint_type,
            waypoint_target=waypoint_target,
        )

    def _build_planner_input(self, state: SharedState) -> PlannerInput:
        self._sync_navigation_state(state)
        observed = [
            ObservedObjectSummary(
                name=obj.name,
                position=obj.position,
                room_id=obj.room_id,
                is_gate=obj.is_gate,
                confidence=obj.confidence,
            )
            for obj in state.get_observed_objects()
        ]
        recent_actions, recent_positions = self._recent_trajectory(state)
        loop_detected, loop_summary = self._detect_recent_loop(
            state, recent_actions, recent_positions
        )
        # ── Waypoint state for planner ──
        wp_summary, wp_stall = self._active_waypoint_summary()

        graph_fields = self._graph_fields()
        potential_fields = self._potential_map_fields(state)
        recommendation = self._recommended_waypoint_fields(state, potential_fields)
        next_hop = self._recommended_next_hop_fields(
            state, graph_fields, potential_fields, recommendation
        )

        return PlannerInput(
            task_goal=state.task.goal if state.task else None,
            agent_position=state.agent.position,
            agent_facing=state.agent.facing_name,
            agent_room_id=state.agent.room_id,
            step=state.step,
            remaining_steps=state.remaining_steps(),
            observed_objects=observed,
            unobserved_count=len(state.get_unobserved_objects()),
            node_coverage=state.node_coverage,
            available_jump_targets=state.last_visible_objects,
            last_gate_crossed=self._last_gate_crossed,
            rooms_step_counts=dict(self._rooms_step_counts),
            visited_room_ids=sorted(self._visited_rooms),
            total_rooms=state.total_rooms,
            known_uncrossed_gates=self._known_uncrossed_gates(),
            gates_on_cooldown=sorted(
                g for g, expiry_step in self._gate_cooldown.items() if expiry_step > state.step
            ),
            gates_seen_per_room=graph_fields["room_gate_graph"],
            room_gate_graph=graph_fields["room_gate_graph"],
            gate_room_graph=graph_fields["gate_room_graph"],
            recent_actions=recent_actions,
            recent_positions=recent_positions,
            loop_detected=loop_detected,
            loop_summary=loop_summary,
            belief_diff_narrative=(
                self._last_belief_diff.narrative if self._last_belief_diff else None
            ),
            runtime_outputs=self._last_runtime_outputs,
            active_waypoint_summary=wp_summary,
            waypoint_stall_warning=wp_stall,
            waypoints_on_cooldown=self._waypoints_on_cooldown(state),
            recommended_waypoint_type=recommendation["recommended_waypoint_type"],
            recommended_waypoint_target=recommendation["recommended_waypoint_target"],
            recommended_waypoint_reason=recommendation["recommended_waypoint_reason"],
            recommended_next_hop_type=next_hop["recommended_next_hop_type"],
            recommended_next_hop_target=next_hop["recommended_next_hop_target"],
            recommended_next_hop_reason=next_hop["recommended_next_hop_reason"],
            **potential_fields,
        )

    def _record_gate_room_edge(self, room_id: int, gate_name: str) -> None:
        """Add one crossing-confirmed room<->gate edge to the minimal connectivity graph."""
        self._gates_seen_per_room.setdefault(room_id, set()).add(gate_name)

    def _record_visible_gates_for_room(self, room_id: int, state: SharedState) -> list[str]:
        """Return visible gate labels without turning perception into topology."""
        if room_id != state.agent.room_id:
            return []
        visible_gates: list[str] = []
        for name in state.last_visible_objects:
            obj = state.objects.get(name)
            if obj is None or not obj.is_gate:
                continue
            visible_gates.append(name)
        return visible_gates

    def _graph_fields(self) -> dict:
        """Build the v1 undirected bipartite room<->gate graph for planner input."""
        room_gate_graph = {
            room_id: sorted(gates)
            for room_id, gates in self._gates_seen_per_room.items()
            if gates
        }
        gate_room_graph: dict[str, list[int]] = {}
        for room_id, gates in room_gate_graph.items():
            for gate_name in gates:
                gate_room_graph.setdefault(gate_name, []).append(room_id)
        for gate_name, rooms in gate_room_graph.items():
            rooms.sort()
        return {
            "room_gate_graph": room_gate_graph,
            "gate_room_graph": gate_room_graph,
        }

    def _door_graph_fields(self, state: SharedState) -> dict:
        """Build the harness room<->door_id graph from door hypotheses/instances."""
        room_door_graph: dict[int, list[str]] = {}
        door_room_graph: dict[str, list[int]] = {}
        for door_id, hyp in state.door_hypotheses.items():
            rooms = sorted(set(hyp.seen_from_rooms))
            if not rooms:
                continue
            for room_id in rooms:
                room_door_graph.setdefault(room_id, []).append(door_id)
            door_room_graph[door_id] = rooms
        for room_id, door_ids in room_door_graph.items():
            room_door_graph[room_id] = sorted(set(door_ids))
        return {
            "room_door_graph": room_door_graph,
            "door_room_graph": door_room_graph,
        }

    def _room_has_bootstrap_structure(self, room_id: int, state: SharedState) -> bool:
        """Heuristic for when a room has enough local structure to leave bootstrap mode."""
        visible_gates = state.gate_candidates_by_room.get(room_id, [])
        observed_here = [
            obj for obj in state.get_observed_objects()
            if obj.room_id == room_id
        ]
        room_steps = self._rooms_step_counts.get(room_id, 0)
        return bool(visible_gates) or len(observed_here) >= 3 or room_steps >= 3

    def _mark_bootstrapped_rooms(self, state: SharedState) -> None:
        """Promote rooms out of fresh-room bootstrap once enough local structure is known."""
        for room_id in list(self._visited_rooms):
            if room_id in self._bootstrapped_rooms:
                continue
            if self._room_has_bootstrap_structure(room_id, state):
                self._bootstrapped_rooms.add(room_id)

    def _observed_object_count_in_room(self, room_id: int, state: SharedState) -> int:
        return sum(
            1
            for obj in state.get_observed_objects()
            if obj.room_id == room_id and not obj.is_gate
        )

    def _ensure_room_completion_tracking(self, state: SharedState, room_id: int) -> None:
        state.room_entry_step_by_room.setdefault(room_id, state.step)
        state.room_entry_position_by_room.setdefault(room_id, list(state.agent.position))
        state.room_completion_guard_by_room.setdefault(room_id, False)
        state.room_recent_novelty_by_room.setdefault(room_id, [])
        state.room_vantage_bins_by_room.setdefault(room_id, [])

    def _reset_room_completion_tracking(
        self,
        state: SharedState,
        room_id: int,
        *,
        guarded: bool,
    ) -> None:
        state.room_entry_step_by_room[room_id] = state.step
        state.room_entry_position_by_room[room_id] = list(state.agent.position)
        state.room_completion_guard_by_room[room_id] = guarded
        state.room_recent_novelty_by_room[room_id] = []
        state.room_vantage_bins_by_room[room_id] = []

    def _room_vantage_bin(self, state: SharedState, room_id: int) -> str:
        self._ensure_room_completion_tracking(state, room_id)
        entry_position = state.room_entry_position_by_room.get(room_id, state.agent.position)
        distance = (
            abs(int(state.agent.position[0]) - int(entry_position[0]))
            + abs(int(state.agent.position[1]) - int(entry_position[1]))
        )
        position_bin = "anchor" if distance < ROOM_COMPLETION_ROAM_DISTANCE else "roam"
        return f"{position_bin}:{state.agent.facing_name}"

    @staticmethod
    def _quiet_streak(window: list[bool]) -> int:
        streak = 0
        for had_novelty in reversed(window):
            if had_novelty:
                break
            streak += 1
        return streak

    def _record_room_completion_evidence(
        self,
        state: SharedState,
        diff: BeliefDiffNarrative,
    ) -> None:
        room_id = state.agent.room_id
        self._ensure_room_completion_tracking(state, room_id)

        vantage_bins = state.room_vantage_bins_by_room.setdefault(room_id, [])
        vantage_bin = self._room_vantage_bin(state, room_id)
        if vantage_bin not in vantage_bins:
            vantage_bins.append(vantage_bin)

        had_local_novelty = False
        for name in diff.new_objects:
            obj = state.objects.get(name)
            if obj is None:
                continue
            if obj.room_id == room_id or name in state.last_visible_objects:
                had_local_novelty = True
                break

        window = state.room_recent_novelty_by_room.setdefault(room_id, [])
        window.append(had_local_novelty)
        if len(window) > ROOM_COMPLETION_NOVELTY_WINDOW:
            del window[:-ROOM_COMPLETION_NOVELTY_WINDOW]

        if (
            state.room_completion_guard_by_room.get(room_id, False)
            and self._room_is_provisionally_complete(state, room_id)
        ):
            state.room_completion_guard_by_room[room_id] = False

    def _room_has_local_debt(self, state: SharedState, room_id: int) -> bool:
        return (
            state.room_completion_guard_by_room.get(room_id, False)
            or self._unresolved_gate_candidate_count(state, room_id) > 0
            or state.active_candidate_commitment_room_id == room_id
        )

    def _record_room_fresh_discovery_signal(
        self,
        state: SharedState,
        diff: BeliefDiffNarrative,
    ) -> None:
        room_id = state.agent.room_id
        fresh = False
        for name in diff.new_objects:
            obj = state.objects.get(name)
            if obj is None:
                continue
            if obj.room_id == room_id or name in state.last_visible_objects:
                fresh = True
                break
        if not fresh:
            for candidate_id in state.gate_candidates_by_room.get(room_id, []):
                candidate = state.gate_candidates.get(candidate_id)
                if candidate is None:
                    continue
                if candidate.seen_count == 1 and candidate.last_seen_step == state.step:
                    fresh = True
                    break
        if fresh:
            state.room_last_fresh_discovery_step_by_room[room_id] = state.step

    def _room_is_provisionally_complete(self, state: SharedState, room_id: int) -> bool:
        self._ensure_room_completion_tracking(state, room_id)
        vantage_count = len(state.room_vantage_bins_by_room.get(room_id, []))
        required_vantage_bins = self._required_room_vantage_bins(state, room_id)
        window = state.room_recent_novelty_by_room.get(room_id, [])
        quiet_streak = self._quiet_streak(window)
        steps_since_entry = max(0, state.step - state.room_entry_step_by_room.get(room_id, state.step))
        return (
            steps_since_entry >= ROOM_COMPLETION_MIN_STEPS_AFTER_ENTRY
            and
            vantage_count >= required_vantage_bins
            and quiet_streak >= ROOM_COMPLETION_QUIET_STEPS
        )

    def _room_completion_guard_reason(self, state: SharedState, room_id: int) -> str:
        self._ensure_room_completion_tracking(state, room_id)
        vantage_count = len(state.room_vantage_bins_by_room.get(room_id, []))
        required_vantage_bins = self._required_room_vantage_bins(state, room_id)
        quiet_streak = self._quiet_streak(state.room_recent_novelty_by_room.get(room_id, []))
        steps_since_entry = max(0, state.step - state.room_entry_step_by_room.get(room_id, state.step))
        if self._room_is_topologically_suspicious(state, room_id):
            return (
                f"Room {room_id} is a topologically suspicious bridge room, so keep local completion active "
                f"until at least {required_vantage_bins} vantage bins are covered and the recent novelty tail "
                f"stays quiet for {ROOM_COMPLETION_QUIET_STEPS} steps after at least "
                f"{ROOM_COMPLETION_MIN_STEPS_AFTER_ENTRY} local steps "
                f"(now: vantage={vantage_count}, quiet={quiet_streak}, steps={steps_since_entry})."
            )
        return (
            f"Room {room_id} was just entered through a transition, so keep local completion active "
            f"until at least {required_vantage_bins} vantage bins are covered and the "
            f"recent novelty tail stays quiet for {ROOM_COMPLETION_QUIET_STEPS} steps after at least "
            f"{ROOM_COMPLETION_MIN_STEPS_AFTER_ENTRY} local steps "
            f"(now: vantage={vantage_count}, quiet={quiet_streak}, steps={steps_since_entry})."
        )

    def _room_completion_guard_active(self, state: SharedState, room_id: int) -> bool:
        self._ensure_room_completion_tracking(state, room_id)
        return state.room_completion_guard_by_room.get(room_id, False)

    def _articulation_rooms(self, state: SharedState) -> set[int]:
        adjacency, _ = self._resolved_room_connectivity(state)
        rooms = sorted(r for r in adjacency.keys() if r in self._visited_rooms)
        if len(rooms) < 3:
            return set()

        articulation: set[int] = set()
        for blocked in rooms:
            remaining = [room for room in rooms if room != blocked]
            if len(remaining) < 2:
                continue
            seen = set()
            stack = [remaining[0]]
            while stack:
                room = stack.pop()
                if room in seen:
                    continue
                seen.add(room)
                for nxt in adjacency.get(room, set()):
                    if nxt == blocked or nxt not in remaining:
                        continue
                    if nxt not in seen:
                        stack.append(nxt)
            if len(seen) != len(remaining):
                articulation.add(blocked)
        return articulation

    def _room_is_topologically_suspicious(self, state: SharedState, room_id: int) -> bool:
        unseen_structure_remains = (
            state.node_coverage < 1.0
            or (
                state.total_rooms is not None
                and len(self._visited_rooms) < state.total_rooms
            )
        )
        if not unseen_structure_remains:
            return False
        return room_id in self._articulation_rooms(state)

    def _required_room_vantage_bins(self, state: SharedState, room_id: int) -> int:
        if self._room_is_topologically_suspicious(state, room_id):
            return ROOM_COMPLETION_MIN_VANTAGE_BINS_SUSPICIOUS
        return ROOM_COMPLETION_MIN_VANTAGE_BINS

    def _clear_gate_candidate_commitment(
        self,
        state: SharedState,
        *,
        reason: str | None = None,
    ) -> None:
        candidate_id = state.active_candidate_commitment_id
        if candidate_id is not None and reason is not None:
            state.gate_candidate_abandon_reason_by_candidate[candidate_id] = reason
        state.active_candidate_commitment_id = None
        state.active_candidate_commitment_room_id = None
        state.active_candidate_commitment_started_step = None

    def _candidate_is_unresolved_in_room(
        self,
        state: SharedState,
        room_id: int,
        candidate: GateCandidate,
    ) -> bool:
        label = self._gate_candidate_top_label(candidate)
        return (
            label is not None
            and self._find_room_door_hypothesis(state, room_id, label) is None
        )

    def _active_gate_candidate_commitment(
        self,
        state: SharedState,
        *,
        room_id: int | None = None,
    ) -> tuple[str, GateCandidate] | None:
        candidate_id = state.active_candidate_commitment_id
        committed_room = state.active_candidate_commitment_room_id
        started_step = state.active_candidate_commitment_started_step
        if candidate_id is None or committed_room is None or started_step is None:
            self._clear_gate_candidate_commitment(state)
            return None
        if room_id is not None and committed_room != room_id:
            return None
        if state.agent.room_id != committed_room:
            self._clear_gate_candidate_commitment(state, reason="room_changed")
            return None
        if state.step - started_step >= RAW_CANDIDATE_COMMITMENT_STEPS:
            self._clear_gate_candidate_commitment(state, reason="commitment_window_expired")
            return None
        candidate = state.gate_candidates.get(candidate_id)
        if candidate is None:
            self._clear_gate_candidate_commitment(state, reason="candidate_missing")
            return None
        if candidate.observed_from_room != committed_room:
            self._clear_gate_candidate_commitment(state, reason="candidate_room_mismatch")
            return None
        if candidate.status == "dead":
            self._clear_gate_candidate_commitment(state, reason="candidate_dead")
            return None
        if not self._candidate_is_unresolved_in_room(state, committed_room, candidate):
            self._clear_gate_candidate_commitment(state, reason="candidate_resolved_or_not_unresolved")
            return None
        return candidate_id, candidate

    def _refresh_gate_candidate_commitment(self, state: SharedState) -> None:
        current_room = state.agent.room_id
        active = self._active_gate_candidate_commitment(state, room_id=current_room)
        if not self._room_is_topologically_suspicious(state, current_room):
            if active is not None:
                self._clear_gate_candidate_commitment(state, reason="room_no_longer_suspicious")
            return

        best: tuple[int, int, int, int, str] | None = None
        best_candidate_id: str | None = None
        for candidate_id in state.gate_candidates_by_room.get(current_room, []):
            candidate = state.gate_candidates.get(candidate_id)
            if candidate is None or candidate.status != "raw":
                continue
            if candidate.last_seen_step != state.step or candidate.seen_count != 1:
                continue
            if not self._candidate_is_unresolved_in_room(state, current_room, candidate):
                continue
            label = self._gate_candidate_top_label(candidate)
            position = candidate.position_estimate
            score = (
                1 if label is not None and label in state.last_visible_objects else 0,
                1 if position is not None else 0,
                candidate.last_seen_step or -1,
                candidate.seen_count,
                candidate_id,
            )
            if best is None or score > best:
                best = score
                best_candidate_id = candidate_id

        if best_candidate_id is None:
            return
        best_candidate = state.gate_candidates.get(best_candidate_id)
        best_label = self._gate_candidate_top_label(best_candidate) if best_candidate is not None else None
        pending_anchor = self._pending_crossed_gate
        if pending_anchor is None and self._pending_crossed_door_id is not None:
            pending_anchor = self._resolve_visible_anchor_for_door(
                self._pending_crossed_door_id,
                state,
                room_id=current_room,
            )
        if (
            best_label is not None
            and self._pending_crossed_from_room == current_room
            and pending_anchor is not None
            and pending_anchor != best_label
        ):
            self._clear_door_probe_sequence(
                self._pending_crossed_door_id or self._pending_crossed_gate,
                current_room,
            )
            self._pending_crossed_door_id = None
            self._pending_crossed_gate = None
            self._pending_crossed_from_room = None
            state.commitment_window_cleared_probe_count += 1
        if state.active_candidate_commitment_id != best_candidate_id:
            state.commitment_window_opened_count += 1
        state.active_candidate_commitment_id = best_candidate_id
        state.active_candidate_commitment_room_id = current_room
        state.active_candidate_commitment_started_step = state.step

    def _resolved_room_connectivity(
        self,
        state: SharedState,
    ) -> tuple[dict[int, set[int]], dict[tuple[int, int], list[str]]]:
        adjacency: dict[int, set[int]] = {}
        doors_by_edge: dict[tuple[int, int], list[str]] = {}
        for door_id, inst in state.door_instances.items():
            a, b = int(inst.room_a), int(inst.room_b)
            adjacency.setdefault(a, set()).add(b)
            adjacency.setdefault(b, set()).add(a)
            doors_by_edge.setdefault((a, b), []).append(door_id)
            doors_by_edge.setdefault((b, a), []).append(door_id)
        return adjacency, doors_by_edge

    @staticmethod
    def _gate_candidate_top_label(candidate) -> str | None:
        if not candidate.label_posterior:
            return None
        return max(
            candidate.label_posterior.items(),
            key=lambda item: (item[1], item[0]),
        )[0]

    def _unresolved_gate_candidate_count(
        self,
        state: SharedState,
        room_id: int,
    ) -> int:
        count = 0
        for candidate_id in state.gate_candidates_by_room.get(room_id, []):
            candidate = state.gate_candidates.get(candidate_id)
            if candidate is None:
                continue
            label = self._gate_candidate_top_label(candidate)
            if label is None:
                continue
            if self._find_room_door_hypothesis(state, room_id, label) is None:
                count += 1
        return count

    def _unresolved_gate_candidate_labels(
        self,
        state: SharedState,
        room_id: int,
    ) -> list[str]:
        labels: list[str] = []
        for candidate_id in state.gate_candidates_by_room.get(room_id, []):
            candidate = state.gate_candidates.get(candidate_id)
            if candidate is None:
                continue
            label = self._gate_candidate_top_label(candidate)
            if label is None:
                continue
            if self._find_room_door_hypothesis(state, room_id, label) is None:
                labels.append(label)
        return sorted(set(labels))

    def _has_actionable_gate_candidate(
        self,
        state: SharedState,
        room_id: int,
    ) -> bool:
        for candidate_id in state.gate_candidates_by_room.get(room_id, []):
            candidate = state.gate_candidates.get(candidate_id)
            if candidate is None or candidate.status not in {"raw", "pending_probe"}:
                continue
            label = self._gate_candidate_top_label(candidate)
            if label is None:
                continue
            if self._find_room_door_hypothesis(state, room_id, label) is None:
                return True
        return False

    def _hidden_frontier_probe_candidate(
        self,
        state: SharedState,
        room_id: int,
    ) -> tuple[str, str, list[int] | None] | None:
        committed = self._active_gate_candidate_commitment(state, room_id=room_id)
        if committed is not None:
            candidate_id, candidate = committed
            label = self._gate_candidate_top_label(candidate)
            if label is not None:
                position = list(candidate.position_estimate) if candidate.position_estimate is not None else None
                return candidate_id, label, position
        best: tuple[int, int, int, int, int, str, str, list[int] | None] | None = None
        for candidate_id in state.gate_candidates_by_room.get(room_id, []):
            candidate = state.gate_candidates.get(candidate_id)
            if candidate is None or candidate.status == "dead":
                continue
            label = self._gate_candidate_top_label(candidate)
            if label is None:
                continue
            if self._find_room_door_hypothesis(state, room_id, label) is not None:
                continue
            position = list(candidate.position_estimate) if candidate.position_estimate is not None else None
            distance = (
                abs(int(position[0]) - int(state.agent.position[0]))
                + abs(int(position[1]) - int(state.agent.position[1]))
                if position is not None
                else 9999
            )
            status_rank = {
                "pending_probe": 2,
                "raw": 1,
                "stale": 0,
                "dead": -1,
            }.get(candidate.status, 0)
            score = (
                1 if label in state.last_visible_objects else 0,
                status_rank,
                1 if position is not None else 0,
                candidate.seen_count,
                candidate.last_seen_step or -1,
                -distance,
                candidate_id,
                label,
                position,
            )
            if best is None or score > best:
                best = score
        if best is None:
            return None
        _, _, _, _, _, _, candidate_id, label, position = best
        return candidate_id, label, position

    def _resolved_room_path(
        self,
        state: SharedState,
        start_room: int,
        target_room: int,
    ) -> list[int] | None:
        if start_room == target_room:
            return [start_room]
        adjacency, _ = self._resolved_room_connectivity(state)
        queue: deque[tuple[int, list[int]]] = deque([(start_room, [start_room])])
        seen = {start_room}
        while queue:
            room_id, path = queue.popleft()
            for neighbor in sorted(adjacency.get(room_id, set())):
                if neighbor in seen:
                    continue
                next_path = path + [neighbor]
                if neighbor == target_room:
                    return next_path
                seen.add(neighbor)
                queue.append((neighbor, next_path))
        return None

    def _door_for_room_transition(
        self,
        state: SharedState,
        from_room: int,
        to_room: int,
    ) -> str | None:
        _, doors_by_edge = self._resolved_room_connectivity(state)
        candidates = doors_by_edge.get((from_room, to_room), [])
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda door_id: (
                1 if self._resolve_visible_anchor_for_door(door_id, state, room_id=from_room) else 0,
                self._door_belief.get(door_id, 0.0),
                door_id,
            ),
        )

    def _choose_hidden_frontier_room(
        self,
        state: SharedState,
        potentials: dict,
    ) -> int | None:
        if not potentials.get("frontier_hidden"):
            return None
        room_potentials = potentials.get("room_potentials", {})
        current_room = state.agent.room_id
        candidates = sorted(self._visited_rooms)
        if not candidates:
            return None
        current_visible_unresolved = [
            label
            for label in self._unresolved_gate_candidate_labels(state, current_room)
            if label in state.last_visible_objects
        ]
        if current_visible_unresolved:
            return current_room
        if self._has_actionable_gate_candidate(state, current_room):
            return current_room

        def room_score(room_id: int) -> tuple[float, int, int, int, int, int]:
            path = self._resolved_room_path(state, current_room, room_id)
            reachable_bonus = 1 if room_id == current_room or path is not None else 0
            return (
                self._unresolved_gate_candidate_count(state, room_id),
                room_potentials.get(room_id, 0.0),
                reachable_bonus,
                -self._rooms_step_counts.get(room_id, 0),
                -len(state.gate_candidates_by_room.get(room_id, [])),
                -self._observed_object_count_in_room(room_id, state),
                1 if room_id != current_room else 0,
            )

        return max(candidates, key=room_score)

    def _build_room_navigation_plan(
        self,
        state: SharedState,
        target_room_id: int,
        status_summary: str,
    ) -> NavigationPlan:
        current_room = state.agent.room_id
        room_path = self._resolved_room_path(state, current_room, target_room_id)
        next_room_id = room_path[1] if room_path is not None and len(room_path) > 1 else None
        preferred_exit_door_id = None
        preferred_exit_label = None
        invalid_reason = None
        if next_room_id is not None:
            preferred_exit_door_id = self._door_for_room_transition(
                state,
                current_room,
                next_room_id,
            )
            preferred_exit_label = self._resolve_visible_anchor_for_door(
                preferred_exit_door_id,
                state,
                room_id=current_room,
            )
            if preferred_exit_door_id is None:
                invalid_reason = (
                    f"No resolved door is known yet between room {current_room} and room {next_room_id}."
                )
        elif current_room != target_room_id:
            invalid_reason = (
                f"No resolved room path from room {current_room} to room {target_room_id} is known yet."
            )

        if room_path is None:
            room_path = [current_room, target_room_id]

        return NavigationPlan(
            mode="navigate_to_room",
            current_room_id=current_room,
            target_room_id=target_room_id,
            target_door_id=preferred_exit_door_id,
            target_door_label=preferred_exit_label,
            room_path=room_path,
            next_room_id=next_room_id,
            preferred_exit_door_id=preferred_exit_door_id,
            preferred_exit_label=preferred_exit_label,
            status_summary=status_summary,
            invalid_reason=invalid_reason,
        )

    def _derive_room_state(self, state: SharedState, potentials: dict) -> tuple[str, str]:
        """Derive the harness-owned room navigation state."""
        current_room = state.agent.room_id
        self._mark_bootstrapped_rooms(state)

        if current_room not in self._bootstrapped_rooms:
            return (
                "bootstrap_room",
                "Fresh room bootstrap: gather local structure, gates, and anchors before resuming global navigation.",
            )

        if (
            (self._pending_crossed_door_id is not None or self._pending_crossed_gate is not None)
            and self._pending_crossed_from_room == current_room
        ):
            target_desc = self._pending_crossed_door_id or self._pending_crossed_gate or "pending doorway"
            anchor = self._pending_crossed_gate
            if anchor is None and self._pending_crossed_door_id is not None:
                anchor = self._resolve_visible_anchor_for_door(
                    self._pending_crossed_door_id,
                    state,
                )
            if anchor:
                target_desc = f"{target_desc} ({anchor})"
            return (
                "navigate_to_room",
                f"Pending doorway probe is still active for {target_desc}, so continue local transition probing before abandoning this door.",
            )

        committed = self._active_gate_candidate_commitment(state, room_id=current_room)
        if committed is not None:
            _, candidate = committed
            label = self._gate_candidate_top_label(candidate) or "unresolved gate candidate"
            return (
                "search_hidden_frontier",
                f"Fresh raw gate candidate {label} was just seen in topologically suspicious room {current_room}, so keep a short local follow-through commitment before resuming greedy room routing.",
            )

        if self._room_completion_guard_active(state, current_room):
            if not self._room_is_provisionally_complete(state, current_room):
                return (
                    "complete_room",
                    self._room_completion_guard_reason(state, current_room),
                )
            state.room_completion_guard_by_room[current_room] = False

        aw = self._active_waypoint
        if aw is not None:
            if aw.waypoint_type == "room":
                try:
                    target_room = int(aw.waypoint_target)
                except (TypeError, ValueError):
                    target_room = None
                if target_room is not None and target_room != current_room:
                    return (
                        "navigate_to_room",
                        f"Active waypoint targets room {target_room}, so the harness stays in room-to-room navigation mode.",
                    )
            if aw.waypoint_type == "gate":
                target_desc = aw.waypoint_target
                if self._is_door_id(target_desc):
                    anchor = self._resolve_visible_anchor_for_door(target_desc, state)
                    if anchor:
                        target_desc = f"{target_desc} ({anchor})"
                return (
                    "navigate_to_room",
                    f"Active waypoint targets gate {target_desc}, so navigation should pursue a room transition through that gate.",
                )

        if potentials.get("frontier_hidden"):
            target_room = self._choose_hidden_frontier_room(state, potentials)
            if target_room is not None and target_room != current_room:
                return (
                    "navigate_to_room",
                    f"Hidden frontier likely remains in room {target_room}, so return there before probing for a concealed gate.",
                )
            return (
                "search_hidden_frontier",
                f"Unseen rooms remain but no uncrossed gate is known, so probe room {current_room} for a concealed gate.",
            )

        current_room_potential = potentials.get("room_potentials", {}).get(current_room, 0.0)
        if current_room_potential > 0.15 or self._rooms_step_counts.get(current_room, 0) < 2:
            return (
                "complete_room",
                "Current room still has meaningful local information value, so continue local completion.",
            )

        return (
            "recover",
            "No strong local completion or navigation signal is active, so enter recovery mode and await a new waypoint boundary.",
        )

    def _build_navigation_plan(self, state: SharedState, room_state: str, room_state_reason: str) -> NavigationPlan:
        """Build a harness-owned navigation plan from room-state and active waypoint."""
        current_room = state.agent.room_id
        aw = self._active_waypoint
        potentials = self._potential_map_fields(state)
        hidden_frontier_room = self._choose_hidden_frontier_room(state, potentials)

        if room_state == "bootstrap_room":
            return NavigationPlan(
                mode="bootstrap_room",
                current_room_id=current_room,
                status_summary=room_state_reason,
            )

        if room_state == "search_hidden_frontier":
            committed = self._active_gate_candidate_commitment(state, room_id=current_room)
            probe_candidate = self._hidden_frontier_probe_candidate(state, current_room)
            target_candidate_id = None
            target_candidate_label = None
            target_candidate_position = None
            status_summary = room_state_reason
            if probe_candidate is not None:
                target_candidate_id, target_candidate_label, target_candidate_position = probe_candidate
                if committed is not None and committed[0] == target_candidate_id:
                    status_summary = (
                        f"{room_state_reason} Fresh-candidate commitment keeps "
                        f"{target_candidate_label} as the local hidden-frontier target for a short window."
                    )
                else:
                    status_summary = (
                        f"{room_state_reason} Reacquire unresolved gate candidate "
                        f"{target_candidate_label} from its remembered local anchor before generic scan."
                    )
            return NavigationPlan(
                mode="search_hidden_frontier",
                current_room_id=current_room,
                target_room_id=hidden_frontier_room or current_room,
                target_candidate_id=target_candidate_id,
                target_candidate_label=target_candidate_label,
                target_candidate_position=target_candidate_position,
                status_summary=status_summary,
            )

        if (
            (self._pending_crossed_door_id is not None or self._pending_crossed_gate is not None)
            and self._pending_crossed_from_room == current_room
        ):
            target_door_label = self._pending_crossed_gate or self._resolve_visible_anchor_for_door(
                self._pending_crossed_door_id,
                state,
            )
            return NavigationPlan(
                mode="navigate_to_room",
                current_room_id=current_room,
                target_door_id=self._pending_crossed_door_id,
                target_door_label=target_door_label,
                preferred_exit_door_id=self._pending_crossed_door_id,
                preferred_exit_label=target_door_label,
                status_summary=room_state_reason,
            )

        if aw is not None and aw.waypoint_type == "room":
            try:
                target_room_id = int(aw.waypoint_target)
            except (TypeError, ValueError):
                target_room_id = None
            if target_room_id is not None and target_room_id != current_room:
                return self._build_room_navigation_plan(
                    state,
                    target_room_id,
                    room_state_reason,
                )

        if aw is not None and aw.waypoint_type == "gate":
            target_door_id = aw.waypoint_target
            target_door_label = (
                self._resolve_visible_anchor_for_door(target_door_id, state)
                if self._is_door_id(target_door_id)
                else target_door_id
            )
            return NavigationPlan(
                mode="navigate_to_room",
                current_room_id=current_room,
                target_door_id=target_door_id,
                target_door_label=target_door_label,
                preferred_exit_door_id=target_door_id,
                preferred_exit_label=target_door_label,
                status_summary=room_state_reason,
            )

        if (
            room_state == "navigate_to_room"
            and hidden_frontier_room is not None
            and hidden_frontier_room != current_room
        ):
            return self._build_room_navigation_plan(
                state,
                hidden_frontier_room,
                room_state_reason,
            )

        if room_state == "complete_room":
            return NavigationPlan(
                mode="complete_room",
                current_room_id=current_room,
                status_summary=room_state_reason,
            )

        return NavigationPlan(
            mode="recover",
            current_room_id=current_room,
            status_summary=room_state_reason,
        )

    def _sync_navigation_state(self, state: SharedState) -> None:
        """Synchronize harness-owned room-state and navigation plan into SharedState."""
        self._refresh_gate_candidate_commitment(state)
        potentials = self._potential_map_fields(state)
        room_state, reason = self._derive_room_state(state, potentials)
        old_room_state = getattr(state, "room_state", None)
        state.room_state = room_state
        state.room_state_reason = reason
        state.active_navigation_plan = self._build_navigation_plan(state, room_state, reason)
        if old_room_state != room_state:
            self._log(f"  ROOM-STATE -> {room_state}: {reason}")

    def _potential_map_fields(self, state: SharedState) -> dict:
        """Derive potentials directly from beliefs: potential = 1 - belief.

        Enforces invariant: if unseen rooms exist, at least one uncrossed
        gate retains potential >= _MIN_GATE_POTENTIAL_WHEN_UNSEEN.
        """
        # Detect: unseen rooms exist but no uncrossed gates known.
        # This means the gate to the unseen room hasn't been FOUND yet —
        # it's hidden somewhere in a visited room. Room potentials must
        # stay high to motivate room-interior exploration.
        unseen_rooms_exist = False
        frontier_hidden = False
        if state.total_rooms is not None:
            unseen = max(0, state.total_rooms - len(self._visited_rooms))
            unseen_rooms_exist = unseen > 0

        uncrossed_gates = {
            g for room_gates in self._gates_seen_per_room.values()
            for g in room_gates
        } - self._crossed_gate_names
        uncrossed_doors = set(self._known_uncrossed_doors(state))

        if unseen_rooms_exist and not uncrossed_doors and not uncrossed_gates:
            frontier_hidden = True

        # Room potentials
        room_potentials: dict[int, float] = {}
        for room_id in self._visited_rooms:
            belief = self._room_belief.get(room_id, 0.0)
            if frontier_hidden:
                # Hidden frontier: one of these rooms contains an
                # undiscovered gate. Cap belief at 0.5 so potential >= 0.5
                # to keep the planner actively exploring rooms.
                belief = min(belief, 0.5)
            room_potentials[room_id] = round(1.0 - belief, 2)

        if unseen_rooms_exist:
            room_potentials[-1] = 1.0  # sentinel

        # Gate potentials
        gate_potentials: dict[str, float] = {}
        for name, obj in state.objects.items():
            if obj.is_gate and obj.observed:
                belief = self._gate_belief.get(name, 0.0)
                gate_potentials[name] = round(1.0 - belief, 2)

        door_potentials: dict[str, float] = {}
        for door_id in state.door_hypotheses:
            belief = self._door_belief.get(door_id, 0.0)
            door_potentials[door_id] = round(1.0 - belief, 2)

        # INVARIANT 1: unseen rooms + uncrossed gates exist →
        # at least one uncrossed gate has actionable potential
        if unseen_rooms_exist and uncrossed_gates:
            best = max(uncrossed_gates, key=lambda g: gate_potentials.get(g, 1.0))
            if gate_potentials.get(best, 1.0) < self._MIN_GATE_POTENTIAL_WHEN_UNSEEN:
                gate_potentials[best] = self._MIN_GATE_POTENTIAL_WHEN_UNSEEN
        if unseen_rooms_exist and uncrossed_doors:
            best = max(uncrossed_doors, key=lambda d: door_potentials.get(d, 1.0))
            if door_potentials.get(best, 1.0) < self._MIN_GATE_POTENTIAL_WHEN_UNSEEN:
                door_potentials[best] = self._MIN_GATE_POTENTIAL_WHEN_UNSEEN

        return {
            "room_potentials": room_potentials,
            "gate_potentials": gate_potentials,
            "door_potentials": door_potentials,
            "frontier_hidden": frontier_hidden,
        }

    def _recommended_waypoint_fields(self, state: SharedState, potentials: dict) -> dict:
        """Deterministic waypoint recommendation from harness state.

        This is intentionally narrow: only surface a recommendation when the
        harness has a clear bridge that the LLM is likely to miss in a long
        context.
        """
        cooldown = {
            k for k, expiry_step in self._waypoint_cooldown.items()
            if expiry_step > state.step
        }
        known_uncrossed = sorted(
            {g for room_gates in self._gates_seen_per_room.values() for g in room_gates}
            - self._crossed_gate_names
        )
        unseen_rooms_exist = (
            state.total_rooms is not None and len(self._visited_rooms) < state.total_rooms
        )

        if unseen_rooms_exist and known_uncrossed:
            gate_potentials = potentials.get("gate_potentials", {})
            gate_candidates = [
                g for g in known_uncrossed
                if f"gate:{g}" not in cooldown
            ]
            if gate_candidates:
                best_gate = max(gate_candidates, key=lambda g: gate_potentials.get(g, 0.0))
                return {
                    "recommended_waypoint_type": "gate",
                    "recommended_waypoint_target": best_gate,
                    "recommended_waypoint_reason": (
                        "Unvisited rooms remain, so a bridge gate waypoint should dominate "
                        "local completion."
                    ),
                }

        if potentials.get("frontier_hidden"):
            room_potentials = potentials.get("room_potentials", {})
            room_candidates = [
                rid for rid in self._visited_rooms
                if rid != state.agent.room_id and f"room:{rid}" not in cooldown
            ]
            if room_candidates:
                best_room = max(
                    room_candidates,
                    key=lambda rid: (
                        room_potentials.get(rid, 0.0),
                        -self._rooms_step_counts.get(rid, 0),
                    ),
                )
                return {
                    "recommended_waypoint_type": "room",
                    "recommended_waypoint_target": str(best_room),
                    "recommended_waypoint_reason": (
                        "Hidden frontier detected: unseen rooms remain but no uncrossed gate is "
                        "known, so return to the highest-value visited room and search for a hidden gate."
                    ),
                }

        return {
            "recommended_waypoint_type": None,
            "recommended_waypoint_target": None,
            "recommended_waypoint_reason": None,
        }

    def _recommended_next_hop_fields(
        self,
        state: SharedState,
        graph_fields: dict,
        potentials: dict,
        recommendation: dict,
    ) -> dict:
        """Derive an immediate bridge hint from the coarse room<->gate graph."""
        rec_type = recommendation.get("recommended_waypoint_type")
        rec_target = recommendation.get("recommended_waypoint_target")
        if rec_type is None or rec_target is None:
            return {
                "recommended_next_hop_type": None,
                "recommended_next_hop_target": None,
                "recommended_next_hop_reason": None,
            }

        current_room = state.agent.room_id
        room_gate_graph: dict[int, list[str]] = graph_fields.get("room_gate_graph", {})
        gate_room_graph: dict[str, list[int]] = graph_fields.get("gate_room_graph", {})
        gate_potentials: dict[str, float] = potentials.get("gate_potentials", {})
        room_potentials: dict[int, float] = potentials.get("room_potentials", {})
        current_room_gates = set(room_gate_graph.get(current_room, []))

        def gate_score(gate_name: str) -> tuple[float, int, str]:
            # Visible gates are more actionable than invisible ones.
            visible_bonus = 1 if gate_name in state.last_visible_objects else 0
            return (
                gate_potentials.get(gate_name, 0.0),
                visible_bonus,
                gate_name,
            )

        def choose_best_gate(candidates: set[str]) -> str | None:
            if not candidates:
                return None
            return max(candidates, key=gate_score)

        if rec_type == "gate":
            target_gate = str(rec_target)
            if target_gate in current_room_gates:
                return {
                    "recommended_next_hop_type": "gate",
                    "recommended_next_hop_target": target_gate,
                    "recommended_next_hop_reason": (
                        "The target gate is already connected to the current room, so the "
                        "next hop is to pursue that gate directly."
                    ),
                }

            bridge_rooms = gate_room_graph.get(target_gate, [])
            best_bridge_room = None
            if bridge_rooms:
                best_bridge_room = max(
                    bridge_rooms,
                    key=lambda rid: (room_potentials.get(rid, 0.0), -self._rooms_step_counts.get(rid, 0)),
                )
            if best_bridge_room is not None:
                bridge_gates = current_room_gates & set(room_gate_graph.get(best_bridge_room, []))
                best_gate = choose_best_gate(bridge_gates)
                if best_gate is not None:
                    return {
                        "recommended_next_hop_type": "gate",
                        "recommended_next_hop_target": best_gate,
                        "recommended_next_hop_reason": (
                            f"To reach gate {target_gate}, first backtrack through a gate that connects "
                            f"the current room to room {best_bridge_room}."
                        ),
                    }

        if rec_type == "room":
            try:
                target_room = int(rec_target)
            except (TypeError, ValueError):
                target_room = None
            if target_room is not None and target_room != current_room:
                direct_gates = current_room_gates & set(room_gate_graph.get(target_room, []))
                best_gate = choose_best_gate(direct_gates)
                if best_gate is not None:
                    return {
                        "recommended_next_hop_type": "gate",
                        "recommended_next_hop_target": best_gate,
                        "recommended_next_hop_reason": (
                            f"Gate {best_gate} is the strongest known bridge from room {current_room} "
                            f"toward target room {target_room}."
                        ),
                    }

        return {
            "recommended_next_hop_type": None,
            "recommended_next_hop_target": None,
            "recommended_next_hop_reason": None,
        }

    def _recent_trajectory(self, state: SharedState) -> tuple[list[str], list[list[int]]]:
        records = state.history[-RECENT_TRAJECTORY_WINDOW:]
        recent_actions = [r.action for r in records if r.action]
        recent_positions = [
            list(r.agent_pose.position)
            for r in records
            if r.agent_pose is not None
        ]
        return recent_actions, recent_positions

    def _recent_noop_moveforward_streak(self, state: SharedState, tail: int = 4) -> bool:
        records = state.history[-tail:]
        if len(records) < tail:
            return False
        actions = [record.action for record in records]
        if any(action != "MoveForward()" for action in actions):
            return False
        positions = [
            tuple(record.agent_pose.position)
            for record in records
            if record.agent_pose is not None
        ]
        return len(positions) == tail and len(set(positions)) == 1

    def _reset_episode_memory(self, state: SharedState) -> None:
        """Clear controller-private episode memory before a fresh run()."""
        self.step_logs = []
        self._last_belief_diff = None
        self._last_runtime_outputs = None
        self._last_gate_crossed = None
        self._rooms_step_counts = {}
        self._gates_seen_per_room = {}
        self._crossed_gate_names = set()
        self._pending_crossed_gate = None
        self._gate_cooldown = {}
        self._door_ids_seen_per_room = {}
        self._crossed_door_ids = set()
        self._pending_crossed_door_id = None
        self._pending_crossed_from_room = None
        self._door_cooldown = {}
        self._next_door_id = 1
        self._door_probe_sequences = {}
        self._gate_belief = {}
        self._door_belief = {}
        self._room_belief = {}
        self._recent_plan_records.clear()
        self._visited_rooms = {state.agent.room_id}
        self._active_waypoint = None
        self._waypoint_cooldown = {}
        self._bootstrapped_rooms = set()
        self._last_waypoint_room_id = None
        self._last_waypoint_room_state = None
        state.gate_candidates = {}
        state.gate_candidates_by_room = {}
        self._clear_gate_candidate_commitment(state)
        state.door_label_observations = []
        state.door_hypotheses = {}
        state.door_instances = {}
        state.room_entry_step_by_room = {}
        state.room_entry_position_by_room = {}
        state.room_completion_guard_by_room = {}
        state.room_recent_novelty_by_room = {}
        state.room_vantage_bins_by_room = {}
        state.room_last_fresh_discovery_step_by_room = {}
        state.room_exit_with_local_debt_count = 0
        state.room_exit_after_fresh_discovery_count = 0
        state.commitment_window_opened_count = 0
        state.commitment_window_cleared_probe_count = 0
        state.gate_candidate_abandon_reason_by_candidate = {}
        self._reset_room_completion_tracking(state, state.agent.room_id, guarded=False)

    def _detect_recent_loop(
        self,
        state: SharedState,
        recent_actions: list[str],
        recent_positions: list[list[int]],
    ) -> tuple[bool, str | None]:
        if len(recent_positions) < 6:
            return False, None

        tail = [tuple(p) for p in recent_positions[-6:]]
        unique_positions = sorted(set(tail))
        if len(unique_positions) > 2:
            return False, None

        dominant_room = max(
            self._rooms_step_counts.items(),
            key=lambda kv: kv[1],
            default=(state.agent.room_id, 0),
        )
        if dominant_room[1] < 6:
            return False, None

        pos_summary = " <-> ".join(f"({x},{y})" for x, y in unique_positions)
        action_tail = ", ".join(recent_actions[-6:]) if recent_actions else "(none)"
        summary = (
            f"Recent trajectory stayed within {len(unique_positions)} position(s): {pos_summary}. "
            f"Recent actions: {action_tail}. "
            f"Room {dominant_room[0]} has consumed {dominant_room[1]} steps so far."
        )
        return True, summary

    # ── Bayesian belief update ─────────────────────────────────
    #
    # Two-layer design per the semantic table:
    #   Layer 1 (structure): updates from action + actual outcome only
    #   Layer 2 (calibration): additional update from expected vs actual
    #
    # gate_belief[g]: "gate g is structurally exhausted"
    #   JumpTo(g) + actual room change       → = 1.0          (structure)
    #   JumpTo(g) + no room change           → += 0.1         (structure)
    #   above + expect_room_change=T         → += 0.1 extra   (calibration)
    #   CAP: uncrossed gates max 0.7 (potential floor 0.3)
    #         only crossed gates reach 1.0
    #
    # room_belief[r]: "room r has low marginal info gain"
    #   expect_new=T + found new objects     → += 0.05
    #   expect_new=T + found nothing         → += 0.15
    #   expect_new=F + found nothing         → += 0.10
    #   expect_new=F + found new objects     → -= 0.10
    #   CAP: max 0.85 (potential floor 0.15)
    #
    # INVARIANT: if unseen rooms exist, at least one uncrossed gate
    #            must retain potential >= 0.3 (enforced in _potential_map_fields)

    _GATE_BELIEF_CAP_UNCROSSED = 0.7   # potential floor 0.3
    _ROOM_BELIEF_CAP = 0.85             # potential floor 0.15
    _MIN_GATE_POTENTIAL_WHEN_UNSEEN = 0.3

    def _bayesian_update(
        self,
        planner_output: PlannerOutput,
        before: SharedState,
        after: SharedState,
        diff,  # BeliefDiffNarrative
        visited_rooms_prev: set[int],
    ) -> PlanRecord:
        """Two-layer belief update: structure facts + prediction calibration."""
        expected = planner_output.expected
        room_before = before.agent.room_id
        room_after = after.agent.room_id
        new_objs = list(diff.new_objects)
        actual_room_change = diff.room_changed is not None
        actual_new_objects = len(new_objs) > 0

        # ── Layer 1+2: gate_belief ──
        action = planner_output.action or ""
        if action.startswith("JumpTo("):
            target = action[len("JumpTo("):-1].strip()
            obj = after.objects.get(target)
            if obj is not None and obj.is_gate:
                old_gb = self._gate_belief.get(target, 0.0)
                door_id = self._door_id_for_label_in_room(after, room_before, target)
                old_db = self._door_belief.get(door_id, 0.0) if door_id is not None else 0.0
                if actual_room_change:
                    # Structure: gate crossed → fully resolved (only path to 1.0)
                    new_gb = 1.0
                    new_db = 1.0
                else:
                    # Structure: attempted but no room change → += 0.1
                    new_gb = old_gb + 0.1
                    new_db = old_db + 0.1
                    # Calibration: LLM expected room change but didn't happen → += 0.1 extra
                    if expected.room_change:
                        new_gb += 0.1
                        new_db += 0.1
                    # CAP: uncrossed gates never reach 1.0 — always leave room
                    # for the possibility that a different approach works
                    new_gb = min(new_gb, self._GATE_BELIEF_CAP_UNCROSSED)
                    new_db = min(new_db, self._GATE_BELIEF_CAP_UNCROSSED)
                self._gate_belief[target] = max(0.0, new_gb)
                if door_id is not None:
                    self._door_belief[door_id] = max(0.0, new_db)

        # ── Layer 1+2: room_belief ──
        cur_room = after.agent.room_id
        old_rb = self._room_belief.get(cur_room, 0.0)
        if expected.new_objects and actual_new_objects:
            # Expected new, found new → small increase (room has content, might have more)
            delta = 0.05
        elif expected.new_objects and not actual_new_objects:
            # Expected new, found nothing → larger increase (room emptier than thought)
            delta = 0.15
        elif not expected.new_objects and not actual_new_objects:
            # Expected nothing, found nothing → medium increase (confirmed: room explored)
            delta = 0.10
        else:
            # Expected nothing, found something → surprise! belief retreats
            delta = -0.10
        # CAP: always leave some potential — room might have blind spots
        self._room_belief[cur_room] = min(self._ROOM_BELIEF_CAP, max(0.0, old_rb + delta))

        # ── Derive expected_tag for backward-compat traces ──
        if expected.room_change:
            tag = "new_room"
        elif expected.new_objects:
            tag = "new_object"
        else:
            tag = "rotate_scan"

        # Simple realization score for trace logging (not used for decisions)
        correct_room = (expected.room_change == actual_room_change)
        correct_objects = (expected.new_objects == actual_new_objects)
        score = (0.5 * correct_room + 0.5 * correct_objects)

        return PlanRecord(
            step=after.step,
            action=planner_output.action,
            expected_tag=tag,
            realization_score=score,
            room_before=room_before,
            room_after=room_after,
            new_objects_count=len(new_objs),
            was_backtrack=(room_after in visited_rooms_prev and room_after != room_before),
            reasoning=planner_output.reasoning,
        )

    # ── Waypoint tracking ─────────────────────────────────────
    #
    # The planner declares a waypoint each step. The harness:
    #   1. Adopts the planner's waypoint (or keeps the old one if unchanged)
    #   2. Measures deterministic progress toward it
    #   3. Detects stall → surfaces it in next PlannerInput
    #   4. Forces waypoint refresh when stall exceeds threshold

    def _update_waypoint(
        self,
        planner_output: PlannerOutput,
        before: SharedState,
        after: SharedState,
        diff,
    ) -> None:
        """Update the active waypoint from planner output and measure progress."""
        wp_type = planner_output.waypoint_type
        wp_target = planner_output.waypoint_target

        # If planner changed waypoint, adopt the new one
        if (
            self._active_waypoint is None
            or self._active_waypoint.waypoint_type != wp_type
            or self._active_waypoint.waypoint_target != wp_target
        ):
            self._active_waypoint = ActiveWaypoint(
                waypoint_type=wp_type,
                waypoint_target=wp_target,
            )

        aw = self._active_waypoint
        aw.age_steps += 1

        # Measure progress based on waypoint type
        made_progress = self._measure_waypoint_progress(
            aw, planner_output, before, after, diff
        )

        if made_progress:
            aw.progress_steps += 1
            aw.stalled_steps = 0
        else:
            aw.stalled_steps += 1

        # Log waypoint state
        self._log(
            f"  WAYPOINT -> type={aw.waypoint_type} target={aw.waypoint_target} "
            f"age={aw.age_steps} progress={aw.progress_steps} stalled={aw.stalled_steps}"
        )

        # Check if waypoint is completed
        if self._is_waypoint_completed(aw, after, diff):
            self._log(f"  WAYPOINT -> COMPLETED ({aw.waypoint_type}:{aw.waypoint_target})")
            self._active_waypoint = None
            return

        if self._waypoint_needs_replan():
            wp_key = f"{aw.waypoint_type}:{aw.waypoint_target}"
            self._waypoint_cooldown[wp_key] = after.step + WAYPOINT_COOLDOWN_STEPS
            self._log(
                f"  WAYPOINT -> COOLDOWN {wp_key} until step {after.step + WAYPOINT_COOLDOWN_STEPS}"
            )
            self._active_waypoint = None

    def _measure_waypoint_progress(
        self,
        aw: ActiveWaypoint,
        planner_output: PlannerOutput,
        before: SharedState,
        after: SharedState,
        diff,
    ) -> bool:
        """Deterministic progress check for each waypoint type."""
        action = planner_output.action or ""
        actual_room_change = diff.room_changed is not None
        actual_new_objects = len(diff.new_objects) > 0
        new_gates = [
            name for name in diff.new_objects
            if (obj := after.objects.get(name)) is not None and obj.is_gate
        ]

        if aw.waypoint_type == "gate":
            # Strict semantics:
            # - merely touching a gate does NOT count
            # - gate waypoint progresses only if that gate is actually crossed,
            #   or the attempt yielded new evidence (new objects / a newly
            #   discovered gate) from that gate vantage.
            target_gate = aw.waypoint_target
            crossed = (
                target_gate in self._crossed_door_ids
                if self._is_door_id(target_gate)
                else target_gate in self._crossed_gate_names
            )
            if actual_room_change and crossed:
                return True
            if action.startswith("JumpTo("):
                jump_target = action[len("JumpTo("):-1].strip()
                jump_matches_target = (
                    jump_target == target_gate
                    or (
                        self._is_door_id(target_gate)
                        and self._door_id_for_label_in_room(after, before.agent.room_id, jump_target) == target_gate
                    )
                )
                if jump_matches_target and (actual_new_objects or new_gates):
                    return True
            return False

        elif aw.waypoint_type == "room":
            # Strict semantics:
            # - a room waypoint is about entering THAT room
            # - arbitrary room changes or arbitrary gate jumps do not count
            try:
                target_room = int(aw.waypoint_target)
            except (ValueError, TypeError):
                return False
            if after.agent.room_id == target_room:
                return True
            return False

        elif aw.waypoint_type == "object":
            # Object waypoint is a vantage-anchor subgoal: reaching the object
            # only matters if it changes local information state.
            target_obj = aw.waypoint_target
            if action.startswith("JumpTo("):
                jump_target = action[len("JumpTo("):-1].strip()
                if jump_target == target_obj and actual_new_objects:
                    return True
            if actual_new_objects:
                return True  # new info gained near target
            return False

        elif aw.waypoint_type == "scan":
            # Scan only progresses if the local search produced genuinely new evidence.
            if actual_new_objects:
                return True
            return False

        return False

    def _is_waypoint_completed(
        self,
        aw: ActiveWaypoint,
        after: SharedState,
        diff,
    ) -> bool:
        """Check if waypoint has been achieved."""
        if aw.waypoint_type == "gate":
            # Completed only when the named gate is actually crossed.
            target_gate = aw.waypoint_target
            crossed = (
                target_gate in self._crossed_door_ids
                if self._is_door_id(target_gate)
                else target_gate in self._crossed_gate_names
            )
            if diff.room_changed is not None and crossed:
                return True
            return False

        elif aw.waypoint_type == "room":
            try:
                target_room = int(aw.waypoint_target)
            except (ValueError, TypeError):
                return False
            return after.agent.room_id == target_room

        elif aw.waypoint_type == "object":
            # Completed: reached the object and gained local info
            target_obj = aw.waypoint_target
            obj = after.objects.get(target_obj)
            if obj is not None and obj.observed and aw.progress_steps > 0:
                return True
            return False

        elif aw.waypoint_type == "scan":
            # Scan completes when planner picks a new waypoint (handled
            # by the type/target change check in _update_waypoint)
            return False

        return False

    def _waypoint_needs_replan(self) -> bool:
        """Check if current waypoint has stalled beyond threshold."""
        aw = self._active_waypoint
        if aw is None:
            return False
        if aw.stalled_steps >= WAYPOINT_STALL_THRESHOLD:
            return True
        if aw.age_steps >= WAYPOINT_AGE_MAX_NO_PROGRESS and aw.progress_steps == 0:
            return True
        return False

    def _waypoint_stall_summary(self) -> str | None:
        """Summary string for the planner when waypoint is stalled."""
        aw = self._active_waypoint
        if aw is None:
            return None
        if aw.stalled_steps >= WAYPOINT_STALL_THRESHOLD:
            wp_key = f"{aw.waypoint_type}:{aw.waypoint_target}"
            return (
                f"WAYPOINT STALLED: your waypoint {aw.waypoint_type}:{aw.waypoint_target} "
                f"has made no progress for {aw.stalled_steps} consecutive steps "
                f"(age={aw.age_steps}, total_progress={aw.progress_steps}). "
                f"Touching the wrong gate, changing to the wrong room, or rotating "
                f"without new evidence does NOT count as progress. This waypoint "
                f"is entering cooldown as {wp_key}. You MUST choose a different "
                f"waypoint or a different approach."
            )
        if aw.age_steps >= WAYPOINT_AGE_MAX_NO_PROGRESS and aw.progress_steps == 0:
            wp_key = f"{aw.waypoint_type}:{aw.waypoint_target}"
            return (
                f"WAYPOINT UNPRODUCTIVE: your waypoint {aw.waypoint_type}:{aw.waypoint_target} "
                f"has been active for {aw.age_steps} steps with ZERO progress. "
                f"This waypoint is entering cooldown as {wp_key}. You MUST choose "
                f"a different waypoint."
            )
        return None

    def _recent_plan_record_lines(self) -> list[str]:
        """Compact per-step plan record strings for trace logging."""
        lines = []
        for r in self._recent_plan_records:
            line = (
                f"step={r.step} {r.action} tag={r.expected_tag} "
                f"score={r.realization_score:.1f}"
            )
            if r.reasoning:
                # Truncate to keep prompt compact
                reason = r.reasoning[:120]
                line += f' | "{reason}"'
            lines.append(line)
        return lines

    # ── Revision (existing) ───────────────────────────────────

    def _apply_revisions(self, revision: RevisionOutput, state: SharedState,
                         snapshot: dict):
        """Apply revision decisions to state.

        At this point MapUpdater has ALREADY written the new observation
        into state.objects, and ConflictChecker has compared old-vs-new via
        `snapshot`. The three decisions mean:

        - overwrite       : trust the NEW observation. state already holds
                            the new values; we just commit them (no-op on
                            position/facing, confidence stays as assigned
                            by MapUpdater — do NOT discount it).
        - keep            : trust the OLD observation. Roll back
                            position/facing/confidence to the snapshot.
        - reduce_confidence : unsure which is right. Keep new values but
                              halve confidence so the planner treats this
                              object as stale and is more likely to
                              re-observe.
        """
        for dec in revision.decisions:
            name = dec.object_name
            if name not in state.objects:
                continue
            obj = state.objects[name]
            old = snapshot.get(name)

            if dec.decision == "overwrite":
                # New values already in state — nothing to do.
                pass
            elif dec.decision == "keep":
                if old is not None and old.was_observed:
                    # Roll back to the pre-update belief.
                    if old.position is not None:
                        obj.position = list(old.position)
                    if old.facing is not None:
                        obj.facing = old.facing
                    obj.confidence = old.confidence
                    if old.last_seen_step is not None:
                        obj.last_seen_step = old.last_seen_step
                # else: nothing to roll back to; treat as overwrite
            elif dec.decision == "reduce_confidence":
                obj.confidence *= 0.5

        # Clear resolved conflicts
        state.conflicts = []

    def _log(self, msg: str):
        if self.verbose:
            print(msg)
