"""
Agent Input/Output Schemas for each FSM state.

Each FSM state that involves an Agent call has:
  - An input schema (what the agent receives)
  - An output schema (what the agent must return)

LLM agents MUST return JSON matching the output schema.
Rule-based modules produce the same schema programmatically.
"""

from __future__ import annotations
from typing import Literal, Optional
from pydantic import BaseModel, Field

from .state import NavigationPlan, RoomState


# Plan-belief: the small set of expected outcomes a plan can target.
# Kept tight on purpose — see docs/internal/v5_plan_belief.md.
ExpectedTag = Literal["new_room", "new_object", "backtrack", "rotate_scan"]
EXPECTED_TAG_VALUES = ("new_room", "new_object", "backtrack", "rotate_scan")
StrategyMode = Literal["confident", "uncertain", "broken"]
WaypointType = Literal["gate", "room", "object", "scan"]
WAYPOINT_TYPES = ("gate", "room", "object", "scan")
NavigationWaypointType = Literal["door", "room", "object", "scan"]
NAVIGATION_WAYPOINT_TYPES = ("door", "room", "object", "scan")
WaypointDecision = Literal["keep", "replace"]
WAYPOINT_DECISIONS = ("keep", "replace")


class ExpectedEvidence(BaseModel):
    """Structured prediction from the planner. Two bools — that's all the LLM
    needs to fill. The harness uses these to do deterministic Bayesian updates.
    """
    room_change: bool = Field(
        False, description="Do you expect this action to move you into a DIFFERENT room?"
    )
    new_objects: bool = Field(
        False, description="Do you expect this action to reveal at least one previously UNSEEN object?"
    )


# ============================================================
# PARSE state: ParserAgent
# ============================================================

class VisibleObject(BaseModel):
    """A single object extracted from observation text."""
    name: str = Field(description="Object name, e.g. 'chair'")
    ego_dir: str = Field(description="Egocentric direction: front-left|front-slight-left|front|front-slight-right|front-right")
    dist: str = Field(description="Distance bin: same distance|near|mid distance|slightly far|far|very far")
    facing: Optional[str] = Field(None, description="Object facing: forward|backward|left|right|null. Gates use 'on X wall'.")
    is_gate: bool = Field(False, description="Whether this is a door/gate")


class ParserInput(BaseModel):
    """Input to ParserAgent."""
    raw_observation: str = Field(description="Raw observation text from environment")
    agent_position: list[int] = Field(description="Agent's current [x, y]")
    agent_facing: list[int] = Field(description="Agent's current orientation vector")
    agent_facing_name: str = Field(description="Agent's facing as readable name (north/east/south/west)")


class ParserOutput(BaseModel):
    """Output from ParserAgent. Must be returned as JSON."""
    visible_objects: list[VisibleObject] = Field(
        default_factory=list,
        description="List of objects extracted from observation"
    )
    no_objects_visible: bool = Field(False, description="True if observation says no objects in FOV")


# ============================================================
# UPDATE state: MapUpdater (rule-based, same schema)
# ============================================================

class ObjectUpdate(BaseModel):
    """Update instruction for a single object in SharedState."""
    name: str
    position_estimate: Optional[list[int]] = Field(None, description="Estimated [x, y] position")
    facing_estimate: Optional[str] = Field(None, description="Estimated facing direction")
    confidence: float = Field(0.0, description="Confidence in this update")
    room_id: Optional[int] = None
    is_gate: bool = False


class PreUpdateSnapshot(BaseModel):
    """Pre-update belief for a single object, captured BEFORE MapUpdater
    writes new values into state.objects. Used by RuleConflictChecker so
    it can compare old-vs-new instead of new-vs-new.
    """
    name: str
    position: Optional[list[int]] = None
    facing: Optional[str] = None
    confidence: float = 0.0
    last_seen_step: Optional[int] = None
    was_observed: bool = False


class MapUpdateResult(BaseModel):
    """Output from MapUpdater."""
    updates: list[ObjectUpdate] = Field(default_factory=list)
    new_objects_discovered: list[str] = Field(default_factory=list)
    objects_reconfirmed: list[str] = Field(default_factory=list)
    pre_update_snapshot: dict[str, PreUpdateSnapshot] = Field(
        default_factory=dict,
        description=(
            "Old belief captured BEFORE this update wrote into state.objects. "
            "Keyed by object name. RuleConflictChecker reads from this instead "
            "of state.objects (which already contains the new values)."
        ),
    )


# ============================================================
# CHECK state: ConflictDetector (rule-based)
# ============================================================

class ConflictCheckResult(BaseModel):
    """Output from conflict detection."""
    has_conflicts: bool = False
    conflicts: list[ConflictDetail] = Field(default_factory=list)
    should_terminate: bool = False
    termination_reason: Optional[str] = None


class ConflictDetail(BaseModel):
    """Detail of a single conflict."""
    object_name: str
    conflict_type: str = Field(description="'position' | 'facing' | 'disappeared'")
    old_value: str
    new_value: str
    severity: str = Field("low", description="'low' | 'medium' | 'high'")


# Fix forward reference
ConflictCheckResult.model_rebuild()


# ============================================================
# PLAN state: PlannerAgent
# ============================================================

class PlannerInput(BaseModel):
    """Input to PlannerAgent."""
    # Task context (CaP-Agent0 'Task Description')
    task_goal: Optional[str] = Field(None, description="Episode goal from TaskSpec")

    agent_position: list[int]
    agent_facing: str = Field(description="north/east/south/west")
    agent_room_id: int
    step: int
    remaining_steps: int
    observed_objects: list[ObservedObjectSummary] = Field(default_factory=list)
    unobserved_count: int = 0
    node_coverage: float = 0.0
    available_jump_targets: list[str] = Field(
        default_factory=list,
        description="Object names currently in FOV (can JumpTo these)"
    )
    last_gate_crossed: Optional[str] = Field(
        None,
        description=(
            "Name of the gate the agent crossed in the IMMEDIATELY PREVIOUS step, "
            "if any. Anti-oscillation: do not JumpTo this EXACT gate name this "
            "turn. Any OTHER gate is fair game."
        ),
    )
    rooms_step_counts: dict[int, int] = Field(
        default_factory=dict,
        description=(
            "How many steps the agent has spent in each room so far. "
            "Lower counts indicate under-explored rooms."
        ),
    )
    visited_room_ids: list[int] = Field(
        default_factory=list,
        description=(
            "Sorted room IDs the agent has already visited in this episode. "
            "Use this to distinguish truly unseen rooms from backtracks."
        ),
    )
    total_rooms: Optional[int] = Field(
        None,
        description=(
            "Total number of rooms in the episode, if known. If "
            "len(visited_room_ids) < total_rooms, at least one room remains unseen."
        ),
    )
    known_uncrossed_gates: list[str] = Field(
        default_factory=list,
        description=(
            "Gate names that have been OBSERVED at least once but NEVER successfully "
            "crossed by the agent. These are guaranteed entry points to regions the "
            "agent has not yet explored — each one should be treated as a high-priority "
            "backtrack target."
        ),
    )
    gates_on_cooldown: list[str] = Field(
        default_factory=list,
        description=(
            "Gate names that still represent frontier value but were retried very "
            "recently without producing room progress. Treat these as temporarily "
            "lower priority than other frontier options."
        ),
    )
    gates_seen_per_room: dict[int, list[str]] = Field(
        default_factory=dict,
        description=(
            "For each room the agent has visited, the list of gate names it has "
            "observed while in that room. Together with `known_uncrossed_gates` this "
            "forms a minimal room-graph: to reach an uncrossed gate, backtrack to "
            "the room where it was seen."
        ),
    )
    room_gate_graph: dict[int, list[str]] = Field(
        default_factory=dict,
        description=(
            "Undirected bipartite graph view: room r <-> gate g means gate g has "
            "been seen from room r or was crossed into room r. This is the explicit "
            "connectivity graph the harness currently knows."
        ),
    )
    gate_room_graph: dict[str, list[int]] = Field(
        default_factory=dict,
        description=(
            "Inverse of room_gate_graph: gate g <-> room r means the gate has been "
            "associated with room r. Use this as a coarse connectivity map, not as "
            "a guaranteed one-step path."
        ),
    )
    recent_actions: list[str] = Field(
        default_factory=list,
        description=(
            "Most recent executed actions, oldest to newest. Use this to avoid "
            "repeating a stale local action motif."
        ),
    )
    recent_positions: list[list[int]] = Field(
        default_factory=list,
        description=(
            "Agent positions for the recent trajectory window, aligned with "
            "`recent_actions`. Use this to detect local position cycles."
        ),
    )
    loop_detected: bool = Field(
        False,
        description=(
            "True when the controller detects that the recent trajectory is "
            "cycling between the same small set of positions without making "
            "exploration progress."
        ),
    )
    loop_summary: Optional[str] = Field(
        None,
        description=(
            "Short controller-written explanation of the recent loop pattern, "
            "if any. Treat this as a high-priority signal to break the cycle."
        ),
    )

    # Feedback from previous step (CaP-Agent0 'Env. Feedback' loop)
    belief_diff_narrative: Optional[str] = Field(
        None,
        description="Natural language summary of belief changes from the previous action (BeliefDiff output)",
    )
    runtime_outputs: Optional[str] = Field(
        None,
        description="Stdout/stderr-equivalent from previous action (ExecuteResult.feedback)",
    )

    # ── Plan-belief (v5): rolling self-evaluation of recent plans ──
    strategy_mode: StrategyMode = Field(
        "confident",
        description=(
            "Discrete bin of strategy_confidence: confident (>=0.7) | "
            "uncertain (>=0.4) | broken (<0.4). When 'broken', planner MUST "
            "switch action motif."
        ),
    )
    strategy_summary: Optional[str] = Field(
        None,
        description=(
            "One-line controller-written summary of recent plan realization "
            "(hits/misses, confidence value). Rendered into the prompt."
        ),
    )
    recent_plan_record_lines: list[str] = Field(
        default_factory=list,
        description=(
            "Per-step plan record history (most recent N steps). Each entry "
            "is a compact string like 'step=5 JumpTo(blue door) tag=new_room score=0.0'. "
            "Lets the planner see its own prediction track record."
        ),
    )

    # ── Exploration potential: the "intuition field" ──
    room_potentials: dict[int, float] = Field(
        default_factory=dict,
        description=(
            "Per-room exploration potential [0-1]. Higher = more expected "
            "information gain. Room -1 means 'unseen rooms exist'."
        ),
    )
    gate_potentials: dict[str, float] = Field(
        default_factory=dict,
        description=(
            "Per-gate exploration potential [0-1]. 1.0 = pure frontier "
            "(never tried). 0.0 = fully resolved (crossed). Decays with "
            "failed attempts."
        ),
    )
    frontier_hidden: bool = Field(
        False,
        description=(
            "True when unseen rooms exist but ALL known gates are already "
            "crossed. This means the gate to the unseen room has NOT been "
            "discovered yet — it is hidden in one of the visited rooms. "
            "When true, explore room interiors (Rotate, MoveForward) to "
            "find the hidden gate instead of retrying known gates."
        ),
    )

    # ── Waypoint state (harness feedback) ──
    active_waypoint_summary: Optional[str] = Field(
        None,
        description=(
            "Compact summary of the currently active waypoint and its "
            "progress/stall state. Rendered by the harness."
        ),
    )
    waypoint_stall_warning: Optional[str] = Field(
        None,
        description=(
            "Non-null when the harness detects the current waypoint has "
            "stalled. The planner MUST change waypoint when this is set."
        ),
    )
    waypoints_on_cooldown: list[str] = Field(
        default_factory=list,
        description=(
            "Waypoint keys that recently failed and should not be immediately "
            "re-selected unless strong new evidence appears. Format: type:target."
        ),
    )
    recommended_waypoint_type: Optional[WaypointType] = Field(
        None,
        description=(
            "Harness-recommended waypoint type for the next step when there is "
            "an especially important bridge or hidden-frontier recovery target."
        ),
    )
    recommended_waypoint_target: Optional[str] = Field(
        None,
        description=(
            "Harness-recommended waypoint target. Use together with "
            "`recommended_waypoint_type`."
        ),
    )
    recommended_waypoint_reason: Optional[str] = Field(
        None,
        description=(
            "Short deterministic reason why the harness recommends this waypoint."
        ),
    )
    recommended_next_hop_type: Optional[WaypointType] = Field(
        None,
        description=(
            "Harness-recommended immediate bridge subgoal derived from the "
            "connectivity graph. This is the next hop toward the higher-level waypoint."
        ),
    )
    recommended_next_hop_target: Optional[str] = Field(
        None,
        description=(
            "Concrete target for the recommended next hop. Use together with "
            "`recommended_next_hop_type`."
        ),
    )
    recommended_next_hop_reason: Optional[str] = Field(
        None,
        description=(
            "Short deterministic reason for the recommended next hop."
        ),
    )


class WaypointPlannerInput(BaseModel):
    """Low-frequency waypoint planning input for split planner mode."""
    task_goal: Optional[str] = None
    step: int
    remaining_steps: int
    agent_position: list[int]
    agent_facing: str = Field(description="north/east/south/west")
    agent_room_id: int
    room_state: RoomState
    room_state_reason: Optional[str] = None
    visited_room_ids: list[int] = Field(default_factory=list)
    total_rooms: Optional[int] = None
    room_gate_graph: dict[int, list[str]] = Field(default_factory=dict)
    gate_room_graph: dict[str, list[int]] = Field(default_factory=dict)
    known_uncrossed_gates: list[str] = Field(default_factory=list)
    gates_on_cooldown: list[str] = Field(default_factory=list)
    room_door_graph: dict[int, list[str]] = Field(default_factory=dict)
    door_room_graph: dict[str, list[int]] = Field(default_factory=dict)
    known_uncrossed_doors: list[str] = Field(default_factory=list)
    doors_on_cooldown: list[str] = Field(default_factory=list)
    waypoints_on_cooldown: list[str] = Field(default_factory=list)
    door_potentials: dict[str, float] = Field(default_factory=dict)
    door_catalog_lines: list[str] = Field(default_factory=list)
    room_potentials: dict[int, float] = Field(default_factory=dict)
    gate_potentials: dict[str, float] = Field(default_factory=dict)
    room_unresolved_candidate_counts: dict[int, int] = Field(default_factory=dict)
    frontier_hidden: bool = False
    active_waypoint_type: Optional[NavigationWaypointType] = None
    active_waypoint_target: Optional[str] = None
    active_waypoint_summary: Optional[str] = None
    navigation_invalid_reason: Optional[str] = None
    waypoint_replan_reason: Optional[str] = None
    belief_diff_narrative: Optional[str] = None
    runtime_outputs: Optional[str] = None


class WaypointPlannerOutput(BaseModel):
    """Low-frequency waypoint planner decision."""
    decision: WaypointDecision
    waypoint_type: Optional[NavigationWaypointType] = None
    waypoint_target: Optional[str] = None
    reasoning: Optional[str] = None


class ActionPlannerInput(BaseModel):
    """High-frequency action planning input for split planner mode."""
    task_goal: Optional[str] = None
    step: int
    remaining_steps: int
    agent_position: list[int]
    agent_facing: str = Field(description="north/east/south/west")
    agent_room_id: int
    room_state: RoomState
    observed_objects: list["ObservedObjectSummary"] = Field(default_factory=list)
    available_jump_targets: list[str] = Field(default_factory=list)
    active_waypoint_type: Optional[NavigationWaypointType] = None
    active_waypoint_target: Optional[str] = None
    active_waypoint_summary: Optional[str] = None
    navigation_plan: Optional[NavigationPlan] = None
    known_uncrossed_gates: list[str] = Field(default_factory=list)
    gates_on_cooldown: list[str] = Field(default_factory=list)
    known_uncrossed_doors: list[str] = Field(default_factory=list)
    doors_on_cooldown: list[str] = Field(default_factory=list)
    door_catalog_lines: list[str] = Field(default_factory=list)
    waypoints_on_cooldown: list[str] = Field(default_factory=list)
    belief_diff_narrative: Optional[str] = None
    runtime_outputs: Optional[str] = None
    loop_detected: bool = False
    loop_summary: Optional[str] = None


class ObservedObjectSummary(BaseModel):
    """Summary of an observed object for planner context."""
    name: str
    position: Optional[list[int]] = None
    room_id: Optional[int] = None
    is_gate: bool = False
    confidence: float = 0.0


class PlannerOutput(BaseModel):
    """Output from PlannerAgent. Must be returned as JSON."""
    action: str = Field(
        description="Action string, e.g. 'Rotate(90)' or 'JumpTo(table)' or 'Observe()' or 'Term()'"
    )
    reasoning: Optional[str] = Field(
        None,
        description="Brief reasoning for the chosen action"
    )
    # ── Structured expectation (Bayesian harness input) ──
    # LLM fills two bools. Harness compares against actual outcome.
    expected: ExpectedEvidence = Field(
        default_factory=ExpectedEvidence,
        description="What you expect this action to achieve. Fill honestly."
    )
    # Backward compat: harness derives this from expected + action for traces.
    expected_tag: ExpectedTag = Field(
        "rotate_scan",
        description="Derived by harness. Do not set manually.",
    )
    # ── Waypoint: planner's explicit current subgoal ──
    waypoint_type: WaypointType = Field(
        "scan",
        description="What kind of subgoal this action is advancing: gate, room, object, or scan.",
    )
    waypoint_target: str = Field(
        "current_room",
        description="The concrete target name/id for the waypoint (e.g. 'red door', '2', 'cabinet', 'current_room').",
    )


class ActionPlannerOutput(BaseModel):
    """High-frequency action planner output for split planner mode."""
    action: str = Field(
        description="Action string, e.g. 'Rotate(90)' or 'JumpTo(table)' or 'Observe()' or 'Term()'"
    )
    expected: ExpectedEvidence = Field(
        default_factory=ExpectedEvidence,
        description="What you expect this action to achieve. Fill honestly."
    )
    reasoning: Optional[str] = Field(
        None,
        description="Brief reasoning for the chosen action",
    )


class PlanRecord(BaseModel):
    """One step of plan-belief evaluation. Filled by the controller's _score_plan."""
    step: int
    action: str
    expected_tag: ExpectedTag
    realization_score: float = Field(description="0.0..1.0, deterministic rule scoring")
    room_before: int
    room_after: int
    new_objects_count: int
    was_backtrack: bool = False
    reasoning: Optional[str] = Field(None, description="Planner's own reasoning for this action")


class ActiveWaypoint(BaseModel):
    """Harness-tracked waypoint record. One active at a time."""
    waypoint_type: WaypointType
    waypoint_target: str
    age_steps: int = 0
    progress_steps: int = 0
    stalled_steps: int = 0


# Fix forward reference
PlannerInput.model_rebuild()
ActionPlannerInput.model_rebuild()


# ============================================================
# REVISE state: RevisionAgent
# ============================================================

class RevisionInput(BaseModel):
    """Input to RevisionAgent."""
    conflicts: list[ConflictDetail]
    current_belief: dict[str, ObjectBeliefSummary] = Field(
        description="Current object beliefs (name -> summary)"
    )
    new_observation_summary: str = Field(description="What was just observed")


class ObjectBeliefSummary(BaseModel):
    """Compact belief summary for revision context."""
    position: Optional[list[int]] = None
    facing: Optional[str] = None
    confidence: float = 0.0
    last_seen_step: Optional[int] = None


class RevisionDecision(BaseModel):
    """Decision for a single conflicting object."""
    object_name: str
    decision: str = Field(description="'overwrite' | 'keep' | 'reduce_confidence'")
    reasoning: Optional[str] = None


class RevisionOutput(BaseModel):
    """Output from RevisionAgent. Must be returned as JSON."""
    decisions: list[RevisionDecision] = Field(default_factory=list)


# Fix forward reference
RevisionInput.model_rebuild()


# ============================================================
# EXECUTE state: action execution (rule-based)
# ============================================================

class ExecuteInput(BaseModel):
    """Input to action execution."""
    action_string: str = Field(description="Raw action, e.g. '[Rotate(90), Observe()]'")


class ExecuteResult(BaseModel):
    """Result of action execution."""
    success: bool
    action_type: str = Field(description="'rotate' | 'move' | 'observe' | 'query' | 'term'")
    feedback: str = Field(description="Environment feedback text")
    raw_observation: Optional[str] = Field(None, description="Raw observation if Observe() was executed")
    new_position: Optional[list[int]] = None
    new_facing: Optional[list[int]] = None
    terminated: bool = False


# ============================================================
# Full FSM Step Record (for logging)
# ============================================================

class FSMStepLog(BaseModel):
    """Complete log of one FSM cycle."""
    step: int
    # PLAN
    planner_input: Optional[PlannerInput] = None
    planner_output: Optional[PlannerOutput] = None
    waypoint_planner_input: Optional[WaypointPlannerInput] = None
    waypoint_planner_output: Optional[WaypointPlannerOutput] = None
    action_planner_input: Optional[ActionPlannerInput] = None
    action_planner_output: Optional[ActionPlannerOutput] = None
    # EXECUTE
    execute_result: Optional[ExecuteResult] = None
    # PARSE
    parser_input: Optional[ParserInput] = None
    parser_output: Optional[ParserOutput] = None
    # UPDATE
    map_update: Optional[MapUpdateResult] = None
    # CHECK
    conflict_check: Optional[ConflictCheckResult] = None
    # REVISE
    revision_input: Optional[RevisionInput] = None
    revision_output: Optional[RevisionOutput] = None
    # Plan-belief (v5)
    plan_record: Optional[PlanRecord] = None
    # State snapshot after this step
    state_snapshot: Optional[dict] = None
