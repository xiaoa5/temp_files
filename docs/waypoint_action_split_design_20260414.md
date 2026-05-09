# Waypoint / Action Split Design

**Date**: 2026-04-14  
**Status**: proposed active design  
**Decision**: adopt **Scheme A**

---

## 1. Goal

Split the current single planner contract into two different planning
layers:

1. **Waypoint planner**: low-frequency subgoal update
2. **Action planner**: high-frequency primitive action selection

The purpose is to enforce the ownership boundary:

- planner proposes or updates waypoint
- harness converts waypoint into room-level navigation structure
- planner then chooses the next primitive action using that navigation structure

This avoids collapsing:

`waypoint -> navigation -> action`

back into one LLM step.

---

## 2. Why The Split Is Necessary

If one schema returns both:

- a **new waypoint**
- and the **current action**

then the returned action cannot truly depend on the harness-computed
navigation plan for that new waypoint.

That creates two bad outcomes:

1. the action is secretly based on the LLM's own implicit navigation,
   not the harness navigation layer
2. harness ownership becomes fake, because the LLM is still doing
   waypoint-to-action bridging internally

Therefore the clean design is:

- same model is allowed
- same step contract is **not**

We want two modes, two contracts, and two different invocation
frequencies.

---

## 3. Control Hierarchy

The intended hierarchy is:

1. `room_state`
2. `active_waypoint`
3. `navigation_plan`
4. `primitive_action`

Meaning:

- `room_state` is the main harness-owned navigation boundary
- `active_waypoint` is the current low-frequency subgoal
- `navigation_plan` is the harness-owned room-level route / bridge layer
- `primitive_action` is the planner's next uncertain local move

In short:

`belief/task -> room_state -> waypoint -> navigation -> action`

---

## 4. Ownership

### 4.1 Harness owns

- belief state
- room-state
- graph state
- fresh-room bootstrap state
- navigation plan
- progress / stall detection
- transition boundaries

### 4.2 Waypoint planner owns

- whether to keep or replace the current waypoint
- the type and target of the next waypoint when replacement is needed

### 4.3 Action planner owns

- the immediate primitive action
- structured expected evidence for that action

### 4.4 Explicit non-goal

The action planner should **not** be the main owner of:

- room-to-room routing
- door identity
- graph semantics
- high-frequency waypoint replacement

---

## 5. Invocation Frequency

### 5.1 Waypoint planner: low-frequency

The waypoint planner should only run on clear control boundaries.

Recommended triggers:

1. episode start, after initial room-state bootstrap setup
2. room transition
3. active waypoint completed
4. active waypoint stalled
5. current waypoint became invalid
6. hard navigation failure

It should **not** run every primitive step.

### 5.2 Action planner: high-frequency

The action planner runs every step that needs an executable primitive.

That means:

- read current local state
- read active navigation plan
- choose one primitive action

This remains the normal step-level control surface.

---

## 6. Proposed Schemas

## 6.1 Waypoint planner input

```python
class WaypointPlannerInput(BaseModel):
    task_goal: str | None = None

    step: int
    remaining_steps: int

    agent_position: list[int]
    agent_facing: str
    agent_room_id: int

    room_state: str
    room_state_reason: str | None = None

    visited_room_ids: list[int] = Field(default_factory=list)
    total_rooms: int | None = None

    room_gate_graph: dict[int, list[str]] = Field(default_factory=dict)
    gate_room_graph: dict[str, list[int]] = Field(default_factory=dict)

    known_uncrossed_gates: list[str] = Field(default_factory=list)
    gates_on_cooldown: list[str] = Field(default_factory=list)

    room_potentials: dict[int, float] = Field(default_factory=dict)
    gate_potentials: dict[str, float] = Field(default_factory=dict)
    frontier_hidden: bool = False

    active_waypoint_type: str | None = None
    active_waypoint_target: str | None = None
    active_waypoint_summary: str | None = None

    waypoint_replan_reason: str | None = None

    belief_diff_narrative: str | None = None
    runtime_outputs: str | None = None
```

### 6.2 Waypoint planner output

```python
class WaypointPlannerOutput(BaseModel):
    decision: Literal["keep", "replace"]
    waypoint_type: Literal["room", "door", "object", "scan"] | None = None
    waypoint_target: str | None = None
    reasoning: str | None = None
```

Semantics:

- `keep`: retain current active waypoint
- `replace`: install the new `(waypoint_type, waypoint_target)`

Rule:

- if `decision == "replace"`, target fields must be non-null
- if `decision == "keep"`, harness ignores target fields

## 6.3 Harness-derived navigation plan

This is **not** produced by LLM.

```python
class NavigationPlan(BaseModel):
    mode: Literal[
        "bootstrap_room",
        "navigate_to_room",
        "pursue_door",
        "search_hidden_frontier",
        "complete_room",
        "recover"
    ]

    current_room_id: int
    target_room_id: int | None = None
    target_door_id: str | None = None

    room_path: list[int] = Field(default_factory=list)
    next_room_id: int | None = None
    preferred_exit_door_id: str | None = None

    status_summary: str | None = None
    invalid_reason: str | None = None
```

Important:

- `door_id` here is the future semantic target
- current implementation may temporarily back it with raw gate label
- long term this should migrate to door-instance or candidate room-pair identity

## 6.3a Door semantics constraint

The navigation layer should treat a door as:

- a transition interface connecting **at most two rooms**

This means:

- `door_id` is not the same as a visible label such as `red door`
- `red door` / `blue door` are observation labels
- the graph should ultimately be keyed by `door_id`, not by raw label

So the intended navigation representation is:

```text
room:2 <-> door:d17 <-> room:4
```

and **not**:

```text
room:2 <-> "red door"
room:4 <-> "red door"
room:1 <-> "red door"
```

If one observed label appears to connect more than two rooms, that should
be interpreted as:

- multiple door instances sharing the same label

not:

- one door connecting three or more rooms

## 6.4 Action planner input

```python
class ActionPlannerInput(BaseModel):
    task_goal: str | None = None

    step: int
    remaining_steps: int

    agent_position: list[int]
    agent_facing: str
    agent_room_id: int

    room_state: str

    observed_objects: list[ObservedObjectSummary] = Field(default_factory=list)
    available_jump_targets: list[str] = Field(default_factory=list)

    active_waypoint_type: str | None = None
    active_waypoint_target: str | None = None
    active_waypoint_summary: str | None = None

    navigation_mode: str
    navigation_target_room_id: int | None = None
    navigation_target_door_id: str | None = None
    navigation_room_path: list[int] = Field(default_factory=list)
    navigation_next_room_id: int | None = None
    navigation_preferred_exit_door_id: str | None = None
    navigation_summary: str | None = None

    known_uncrossed_gates: list[str] = Field(default_factory=list)
    gates_on_cooldown: list[str] = Field(default_factory=list)
    waypoints_on_cooldown: list[str] = Field(default_factory=list)

    belief_diff_narrative: str | None = None
    runtime_outputs: str | None = None
    loop_detected: bool = False
    loop_summary: str | None = None
```

## 6.5 Action planner output

```python
class ActionPlannerOutput(BaseModel):
    action: str
    expected: ExpectedEvidence = Field(default_factory=ExpectedEvidence)
    reasoning: str | None = None
```

Deliberate removal:

- no waypoint update in the action planner output

That is the key separation.

---

## 7. Control Flow

## 7.1 High-level loop

```text
INIT
  -> room-state initialized by harness
  -> maybe bootstrap current room

if waypoint replan boundary:
  call WaypointPlanner
  update active waypoint

harness derives NavigationPlan from:
  room_state + active_waypoint + graph + belief

call ActionPlanner with:
  local observation + active_waypoint + NavigationPlan

execute primitive
parse/update/check
harness updates:
  belief
  graph
  room_state
  waypoint progress
  navigation validity
```

## 7.2 Detailed step semantics

### A. Room-state update

Harness first decides:

- am I bootstrapping a fresh room?
- navigating toward a known target room?
- searching hidden frontier?
- completing current room?
- recovering from failure?

### B. Waypoint boundary check

Harness determines whether waypoint replanning is needed.

If no:

- keep current waypoint

If yes:

- call waypoint planner
- install or retain waypoint according to returned decision

### C. Navigation derivation

Harness computes `NavigationPlan` from:

- `room_state`
- `active_waypoint`
- graph
- door hypotheses / resolved door instances
- room freshness
- current room vs target room relation

### D. Action selection

Action planner receives:

- current local state
- current active waypoint
- current navigation plan

and returns:

- one primitive
- expected evidence

### E. Verification

Harness verifies:

- did the primitive advance the navigation plan?
- did it advance the waypoint?
- did room-state change?

This determines whether:

- stay in current mode
- refresh waypoint
- rebuild navigation plan

---

## 8. Room-State Recommendations

A minimal first-pass `room_state` enum could be:

```python
RoomState = Literal[
    "bootstrap_room",
    "navigate_to_room",
    "search_hidden_frontier",
    "complete_room",
    "recover"
]
```

Semantics:

- `bootstrap_room`: fresh room, gather exits/gates/local structure first
- `navigate_to_room`: global room-level movement toward target room
- `search_hidden_frontier`: unseen rooms exist but known uncrossed gates do not
- `complete_room`: finish local search in current room
- `recover`: current route or waypoint lost validity

This can evolve later, but it is enough for the first implementation pass.

---

## 9. Boundary Rules

### 9.1 When waypoint may change

Waypoint may change only when one of these is true:

- room transition
- waypoint complete
- waypoint stalled
- waypoint invalid
- hard failure

### 9.2 When navigation plan may change

Navigation plan may change when:

- waypoint changed
- room changed
- graph changed enough to invalidate route assumptions
- room-state changed

### 9.3 When action changes

Action changes every step as usual.

This is the only high-frequency layer.

---

## 10. Why This Design Matches The Thin-LLM Direction

This split keeps the LLM thin in the right way:

- LLM does not own graph semantics
- LLM does not own room-to-room routing
- LLM does not thrash waypoint every step
- LLM only chooses:
  - low-frequency waypoint updates
  - high-frequency local primitive actions

Meanwhile the harness owns:

- structure
- memory
- routing
- verification
- progress accounting

That is exactly the intended BeliefFlow architecture.

---

## 11. Migration From Current Code

Current code still has:

- one `PlannerOutput`
- waypoint fields mixed into step-level action output
- `recommended_next_hop_*` still exposed on the action path

Recommended migration order:

1. add new waypoint planner schemas and types
2. add `NavigationPlan` as harness-owned structure
3. introduce harness-owned door semantics:
   - raw gate label becomes observation only
   - graph identity moves toward `door_id`
   - partial door hypotheses are allowed before room-pair resolution
4. stop requiring action planner output to include waypoint fields
5. feature-flag or remove `recommended_next_hop_*` from active control
6. introduce room-state-driven waypoint replan boundaries
7. only then refine graph identity further if needed

---

## 12. First Implementation Success Criteria

This split should be considered successful if:

1. waypoint updates become visibly less frequent in traces
2. action planning still runs every step
3. entering a fresh room no longer immediately triggers global pullback
4. current action clearly depends on harness navigation summary, not on a
   same-step implicit waypoint jump
5. prompt logic becomes easier to reason about because waypoint and
   action are no longer entangled in one output schema

---

## 13. Bottom Line

The correct implementation of Scheme A is:

- **same model is fine**
- **same step contract is not**

BeliefFlow should use:

- one low-frequency waypoint planner contract
- one high-frequency action planner contract
- one harness-owned navigation plan in between

That is the cleanest way to preserve harness ownership of navigation
while still letting the LLM choose the uncertain local primitive action.
