"""
SharedState: the single source of truth shared by all agents.

All agents read/write this state. No agent has its own private memory.
"""

from __future__ import annotations
from typing import Literal, Optional
from pydantic import BaseModel, Field


PlannerMode = Literal["legacy", "split"]
ROOM_STATE_VALUES = (
    "bootstrap_room",
    "navigate_to_room",
    "search_hidden_frontier",
    "complete_room",
    "recover",
)
RoomState = Literal[
    "bootstrap_room",
    "navigate_to_room",
    "search_hidden_frontier",
    "complete_room",
    "recover",
]
DoorStatus = Literal["partial", "resolved", "ambiguous"]
GateCandidateStatus = Literal["raw", "pending_probe", "stale", "dead"]


class DoorLabelObservation(BaseModel):
    """Literal door label seen from a specific room and step."""
    observed_label: str
    observed_from_room: int
    step: int
    visible_in_fov: bool = True


class DoorHypothesis(BaseModel):
    """Harness-side door hypothesis before full room-pair resolution."""
    door_id: str
    observed_labels: list[str] = Field(default_factory=list)
    seen_from_rooms: list[int] = Field(default_factory=list)
    room_a: int
    room_b: Optional[int] = None
    status: DoorStatus = "partial"
    confidence: float = 0.0


class DoorInstance(BaseModel):
    """Resolved door instance connecting exactly two rooms."""
    door_id: str
    room_a: int
    room_b: int
    canonical_label: Optional[str] = None


class GateCandidate(BaseModel):
    """Perception-only gate memory. This is not structural topology."""
    candidate_id: str
    observed_from_room: int
    position_estimate: Optional[list[int]] = None
    heading_estimate: Optional[str] = None
    label_posterior: dict[str, float] = Field(default_factory=dict)
    seen_count: int = 0
    last_seen_step: Optional[int] = None
    approach_attempts: int = 0
    last_approach_step: Optional[int] = None
    status: GateCandidateStatus = "raw"


class NavigationPlan(BaseModel):
    """Harness-owned navigation plan derived from room-state + waypoint + graph."""
    mode: RoomState
    current_room_id: int
    target_room_id: Optional[int] = None
    target_candidate_id: Optional[str] = None
    target_candidate_label: Optional[str] = None
    target_candidate_position: Optional[list[int]] = None
    target_door_id: Optional[str] = None
    target_door_label: Optional[str] = None
    room_path: list[int] = Field(default_factory=list)
    next_room_id: Optional[int] = None
    preferred_exit_door_id: Optional[str] = None
    preferred_exit_label: Optional[str] = None
    status_summary: Optional[str] = None
    invalid_reason: Optional[str] = None


class AgentPose(BaseModel):
    """Agent's current position and orientation."""
    position: list[int] = Field(description="[x, y] grid coordinates")
    facing: list[int] = Field(description="Orientation unit vector, e.g. [0,1]=North")
    room_id: int = Field(description="Current room ID")

    @property
    def facing_name(self) -> str:
        mapping = {(0, 1): "north", (1, 0): "east", (0, -1): "south", (-1, 0): "west"}
        return mapping.get(tuple(self.facing), "unknown")


class ObjectBelief(BaseModel):
    """Belief about a single object's state."""
    name: str
    position: Optional[list[int]] = Field(None, description="Estimated [x, y] position")
    facing: Optional[str] = Field(None, description="Estimated facing direction (north/east/south/west)")
    has_orientation: bool = Field(True, description="Whether this object has meaningful orientation")
    confidence: float = Field(0.0, description="Confidence in position estimate [0, 1]")
    observed: bool = Field(False, description="Whether this object has been observed")
    last_seen_step: Optional[int] = Field(None, description="Step number when last observed")
    room_id: Optional[int] = Field(None, description="Which room the object is in")
    is_gate: bool = Field(False, description="Whether this is a door/gate")

    # Raw observation data (last seen)
    last_ego_dir: Optional[str] = Field(None, description="Last observed egocentric direction")
    last_dist: Optional[str] = Field(None, description="Last observed distance bin")
    last_observed_from: Optional[list[int]] = Field(None, description="Position from which last observed")
    last_observed_facing: Optional[list[int]] = Field(None, description="Agent facing when last observed")


class Conflict(BaseModel):
    """A detected conflict between new observation and existing belief."""
    object_name: str
    conflict_type: str = Field(description="'position' | 'facing' | 'disappeared' | 'new_object'")
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    step: int = Field(description="Step at which conflict was detected")


class StepRecord(BaseModel):
    """Record of a single step in the exploration history."""
    step: int
    fsm_state: str
    action: Optional[str] = None
    observation_summary: Optional[str] = None
    agent_pose: Optional[AgentPose] = None
    conflicts_detected: list[str] = Field(default_factory=list)


class TaskSpec(BaseModel):
    """
    Episode-level task specification.

    Maps to CaP-Agent0 Figure 7 'Task Description' box.
    Describes the goal, success criteria, and budget for a single episode.
    LLM agents read this to know WHAT they're trying to achieve.
    """
    goal: str = Field(
        default="Build complete spatial belief of all objects in the environment",
        description="Natural language goal description",
    )
    success_criteria: dict = Field(
        default_factory=lambda: {"min_node_coverage": 1.0},
        description="Structured success criteria, e.g. {'min_node_coverage': 1.0}",
    )
    max_steps: int = Field(default=20, description="Step budget")
    notes: Optional[str] = Field(None, description="Optional extra context")


class SharedState(BaseModel):
    """
    The complete shared state. All agents read/write this.

    This is the ONLY way agents communicate.
    No agent has private memory or shared conversation context.
    """
    # Episode task spec (CaP-Agent0 'Task Description')
    task: TaskSpec = Field(default_factory=TaskSpec)

    # Runtime planning mode scaffolding.
    planner_mode: PlannerMode = Field(
        default="legacy",
        description="Controller/planner wiring mode: legacy single-planner or split waypoint/action scaffolding.",
    )

    # Current step
    step: int = 0

    # Agent pose
    agent: AgentPose = Field(default_factory=lambda: AgentPose(
        position=[0, 0], facing=[0, 1], room_id=1
    ))

    # Object beliefs
    objects: dict[str, ObjectBelief] = Field(
        default_factory=dict,
        description="name -> ObjectBelief mapping"
    )
    gate_candidates: dict[str, GateCandidate] = Field(
        default_factory=dict,
        description="candidate_id -> perception-only gate candidate memory",
    )
    gate_candidates_by_room: dict[int, list[str]] = Field(
        default_factory=dict,
        description="observed_from_room -> gate candidate ids seen from that room",
    )

    # Unexplored regions
    unexplored_regions: list[list[int]] = Field(
        default_factory=list,
        description="List of [x, y] positions not yet observed"
    )

    # Exploration history
    history: list[StepRecord] = Field(default_factory=list)

    # Active conflicts (to be resolved by RevisionAgent)
    conflicts: list[Conflict] = Field(default_factory=list)

    # Exploration budget
    max_steps: int = 20
    total_rooms: Optional[int] = Field(
        None,
        description="Total number of rooms in the current episode, if known",
    )

    # Coverage metrics
    node_coverage: float = 0.0
    edge_coverage: float = 0.0

    # Top-level harness navigation state (split mode scaffolding).
    room_state: RoomState = Field(
        default="bootstrap_room",
        description="Harness-owned room navigation state.",
    )
    room_state_reason: Optional[str] = Field(
        None,
        description="Short deterministic explanation of the current room-state.",
    )
    room_entry_step_by_room: dict[int, int] = Field(
        default_factory=dict,
        description="Last step at which each room was entered for the current local-completion stint.",
    )
    room_entry_position_by_room: dict[int, list[int]] = Field(
        default_factory=dict,
        description="Entry anchor position for the current local-completion stint in each room.",
    )
    room_completion_guard_by_room: dict[int, bool] = Field(
        default_factory=dict,
        description="Whether a room is still in a protected post-transition local-completion stint.",
    )
    room_recent_novelty_by_room: dict[int, list[bool]] = Field(
        default_factory=dict,
        description="Recent per-room novelty booleans for local completion heuristics.",
    )
    room_vantage_bins_by_room: dict[int, list[str]] = Field(
        default_factory=dict,
        description="Observed room-local vantage bins for local completion heuristics.",
    )
    room_last_fresh_discovery_step_by_room: dict[int, int] = Field(
        default_factory=dict,
        description="Most recent step at which each room produced a fresh local discovery signal.",
    )
    room_exit_with_local_debt_count: int = Field(
        default=0,
        description="Diagnostic counter: exits that happened while the prior room still had local debt.",
    )
    room_exit_after_fresh_discovery_count: int = Field(
        default=0,
        description="Diagnostic counter: exits that happened shortly after a fresh local discovery in that room.",
    )
    active_candidate_commitment_id: Optional[str] = Field(
        None,
        description="Short-lived hidden-frontier commitment to a freshly seen unresolved gate candidate.",
    )
    active_candidate_commitment_room_id: Optional[int] = Field(
        None,
        description="Room in which the active gate-candidate commitment is scoped.",
    )
    active_candidate_commitment_started_step: Optional[int] = Field(
        None,
        description="Step at which the active gate-candidate commitment window began.",
    )
    commitment_window_opened_count: int = Field(
        default=0,
        description="Diagnostic counter: number of fresh-candidate commitment windows opened.",
    )
    commitment_window_cleared_probe_count: int = Field(
        default=0,
        description="Diagnostic counter: number of times a fresh commitment cleared a mismatched pending doorway probe.",
    )
    gate_candidate_abandon_reason_by_candidate: dict[str, str] = Field(
        default_factory=dict,
        description="Latest recorded reason why a gate candidate commitment/track was abandoned.",
    )
    door_label_observations: list[DoorLabelObservation] = Field(
        default_factory=list,
        description="Literal door label observations kept separate from door identity.",
    )
    door_hypotheses: dict[str, DoorHypothesis] = Field(
        default_factory=dict,
        description="door_id -> partial/resolved door hypothesis",
    )
    door_instances: dict[str, DoorInstance] = Field(
        default_factory=dict,
        description="door_id -> resolved door instance",
    )
    active_navigation_plan: Optional[NavigationPlan] = Field(
        None,
        description="Harness-derived navigation plan in split mode.",
    )

    # Last observation: objects currently in FOV (for JumpTo eligibility)
    last_visible_objects: list[str] = Field(
        default_factory=list,
        description="Object names seen in the most recent Observe()"
    )

    def get_observed_objects(self) -> list[ObjectBelief]:
        return [o for o in self.objects.values() if o.observed]

    def get_unobserved_objects(self) -> list[str]:
        return [name for name, o in self.objects.items() if not o.observed]

    def get_visible_object_names(self) -> list[str]:
        """Objects that have been observed and are candidates for JumpTo."""
        return [name for name, o in self.objects.items() if o.observed]

    def remaining_steps(self) -> int:
        return self.max_steps - self.step
