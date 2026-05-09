# Door / Navigation Refactor Implementation Plan

**Date**: 2026-04-14  
**Status**: active implementation plan  
**Scope**: migrate BeliefFlow from the current single-planner /
gate-label-centric control path toward:

- split waypoint planner + action planner
- harness-owned room-state navigation
- door-instance semantics
- graph used as navigation structure, not raw primitive router

---

## 1. Objective

Implement the architecture already agreed in the design notes:

1. planner gives or updates waypoint
2. harness converts waypoint into room-level navigation plan
3. planner converts navigation plan into the current primitive action
4. door semantics move from raw label to door-instance / door-hypothesis

The implementation goal is **not** to ship every long-term idea at once.

The immediate goal is to:

- stabilize control layering
- remove current architectural drift
- preserve observability
- keep the system runnable throughout the migration

---

## 2. Implementation Principles

1. **Do not do a big-bang rewrite**
   Keep the repo runnable after each phase.

2. **Keep old and new paths side by side temporarily**
   Use a config flag or controller mode switch until the new path is validated.

3. **Refactor control boundaries before richer semantics**
   Split waypoint/action first, then deepen door identity.

4. **Keep harness ownership real**
   Navigation structure must be computed by the controller/harness, not
   re-embedded into one LLM output.

5. **Preserve traceability**
   Every phase must keep or improve trace/debug visibility.

6. **Do not trust raw gate labels as long-term graph identity**
   But do not block early migration on full splitting logic.

---

## 3. Current Starting Point

Current code already has:

- room/gate memory
- gate cooldown
- waypoint tracking
- room/gate graph summaries
- `recommended_waypoint_*`
- `recommended_next_hop_*`
- single `PlannerOutput` that mixes action and waypoint

Current main problems:

1. `PlannerOutput` conflates low-frequency waypoint and high-frequency action
2. `recommended_next_hop_*` is still on the active control path
3. graph identity is still raw gate label
4. room-state is not yet the explicit top-level navigation state
5. fresh-room bootstrap is not yet the central control boundary

---

## 4. Target End State

The target architecture is:

`room_state -> active_waypoint -> navigation_plan -> primitive_action`

Persistent harness state owns:

- room-state
- graph
- door hypotheses / instances
- active waypoint
- navigation plan

LLM contracts become:

- `WaypointPlanner`: low-frequency
- `ActionPlanner`: high-frequency

Graph semantics become:

- room <-> door_id <-> room

Execution remains label-based locally:

- navigation picks `door_id`
- action still may emit `JumpTo(red door)`

---

## 5. Delivery Phases

## Phase 0: Baseline Cleanup And Safety Net

### Goal

Freeze a clean baseline before control refactor begins.

### Tasks

1. Fix current planner test drift
   - update `tests/test_planner_agent_offline.py`
   - align schema fallback test with current `PlannerOutput` contract

2. Capture baseline benchmark set to compare against during migration
   - `small`: 4 seeds
   - `medium`: 4 seeds
   - `large`: at least seeds `42, 7, 13, 101`

3. Add an explicit controller mode/config switch
   - `planner_mode = "legacy" | "split"`

### Files

- `tests/test_planner_agent_offline.py`
- `config/models.yaml` or a future runtime config file
- optionally `demo_fsm.py`

### Success criteria

- tests green again
- migration can begin without losing a known baseline

---

## Phase 1: Add New Types Without Changing Runtime Behavior

### Goal

Introduce the new schemas and state models first, but do not switch the
 live control path yet.

### Tasks

1. Add room-state type(s)

Suggested location:

- `src/beliefflow/core/schemas.py`

Add:

```python
RoomState = Literal[
    "bootstrap_room",
    "navigate_to_room",
    "search_hidden_frontier",
    "complete_room",
    "recover",
]
```

2. Add new planner I/O schemas

Suggested location:

- `src/beliefflow/core/schemas.py`

Add:

- `WaypointPlannerInput`
- `WaypointPlannerOutput`
- `ActionPlannerInput`
- `ActionPlannerOutput`
- `NavigationPlan`

3. Add door semantics data types

Suggested location:

- persistent structures in `src/beliefflow/core/state.py`
- possibly helper DTOs in `src/beliefflow/core/schemas.py`

Add:

- `DoorLabelObservation`
- `DoorHypothesis`
- `DoorInstance`
- `DoorStatus`

4. Extend `SharedState` with room-state and door fields

Suggested additions:

- `room_state`
- `room_state_reason`
- `door_hypotheses`
- `door_instances`
- optional `active_navigation_plan`

### Files

- `src/beliefflow/core/schemas.py`
- `src/beliefflow/core/state.py`

### Success criteria

- repo still runs on legacy path
- new data models exist and serialize cleanly
- no runtime behavior changes yet

---

## Phase 2: Harness-Control Refactor Before LLM Split

### Goal

Move control ownership into the controller first, before splitting the
planner agents.

### Tasks

1. Introduce explicit room-state computation in `FSMController`

Add controller methods such as:

- `_derive_room_state(...)`
- `_room_state_reason(...)`
- `_entered_fresh_room(...)`

2. Add fresh-room bootstrap semantics

Behavior:

- episode start begins in `bootstrap_room`
- entering a never-before-visited room enters `bootstrap_room`
- global room navigation is paused until enough local structure exists

3. Introduce harness-owned navigation plan derivation

Add controller methods such as:

- `_build_navigation_plan(...)`
- `_navigation_plan_from_waypoint(...)`
- `_navigation_plan_summary(...)`

4. De-emphasize primitive-level next hop

Immediate rule:

- `recommended_next_hop_*` should no longer be a hard active signal
- keep it only for trace/debug if needed

5. Keep using the legacy planner output temporarily

At this phase the legacy planner may still return:

- action
- waypoint

but the harness should already own:

- room-state
- navigation plan

This allows a staged migration.

### Files

- `src/beliefflow/fsm/controller.py`
- `src/beliefflow/core/state.py`
- maybe `src/beliefflow/core/schemas.py`

### Success criteria

- room-state exists in traces
- fresh-room bootstrap is visible in traces
- high-level recommendation no longer thrashes every primitive step
- `recommended_next_hop_*` is no longer the main control mechanism

---

## Phase 3: Split Planner Into Waypoint Planner And Action Planner

### Goal

Make the LLM contracts match the new harness ownership.

### Tasks

1. Add `LLMWaypointPlannerAgent`

Suggested location:

- `src/beliefflow/agents/waypoint_planner_agent.py`

Responsibilities:

- receive `WaypointPlannerInput`
- return `WaypointPlannerOutput`
- only decide keep/replace + target

2. Add `LLMActionPlannerAgent`

Suggested location:

- `src/beliefflow/agents/action_planner_agent.py`

Responsibilities:

- receive `ActionPlannerInput`
- return `ActionPlannerOutput`
- only decide one primitive action + expected evidence

3. Reuse shared prompting helpers where possible

Possible shared helpers:

- object summarization
- graph summary rendering
- action grammar hints

4. Keep old `LLMPlannerAgent` temporarily

Use for:

- legacy mode
- fallback comparison

5. Add minimal rule-based equivalents if needed

If fast testing is needed, add:

- `RuleWaypointPlanner`
- `RuleActionPlanner`

These can be thin and heuristic.

### Files

- `src/beliefflow/agents/waypoint_planner_agent.py`
- `src/beliefflow/agents/action_planner_agent.py`
- `src/beliefflow/agents/planner_agent.py` (keep temporarily)
- `demo_fsm.py`

### Success criteria

- split mode runs end-to-end
- waypoint planner is invoked only on low-frequency boundaries
- action planner runs every step
- action output no longer contains waypoint fields

---

## Phase 4: Door Semantics Migration

### Goal

Stop using raw gate label as the main graph identity.

### Tasks

1. Add door hypothesis creation/update logic

Controller helpers:

- `_observe_door_label(...)`
- `_match_or_create_door_hypothesis(...)`
- `_resolve_crossed_door_endpoint(...)`

2. Keep label observations separate from door identity

On observation:

- record visible label
- attach to door hypothesis if match is plausible
- otherwise create new partial hypothesis

3. On room transition, resolve endpoints

When a door is actually crossed:

- current room and arrival room should update the chosen door hypothesis
- transition may resolve `room_b`

4. Mark ambiguity instead of forcing wrong merges

If one raw label appears to connect too many rooms:

- mark relevant hypotheses as `ambiguous`
- avoid promoting raw label as a trusted route fact

5. Move graph builders from `gate_name` to `door_id`

New graph form:

- `room_door_graph`
- `door_room_graph`

Keep raw-label summaries separately for prompt/execution context.

### Files

- `src/beliefflow/core/state.py`
- `src/beliefflow/fsm/controller.py`
- maybe `src/beliefflow/core/schemas.py`

### Success criteria

- graph no longer collapses repeated labels into a single trusted node
- traces show partial/resolved/ambiguous door state
- navigation plan can refer to `door_id`

---

## Phase 5: Action-Layer Integration With Door Identity

### Goal

Let navigation plan use `door_id` while local action still uses visible
labels.

### Tasks

1. Add mapping from `door_id` to current local execution anchor

Controller method:

- `_resolve_visible_anchor_for_door(door_id, state) -> str | None`

2. Update `ActionPlannerInput`

Include:

- semantic navigation target door id
- visible preferred execution anchor if available

3. Keep primitive action grammar unchanged

Still emit:

- `JumpTo(red door)`
- `Rotate(90)`
- `MoveForward()`

This avoids changing the executor path too early.

### Files

- `src/beliefflow/fsm/controller.py`
- `src/beliefflow/agents/action_planner_agent.py`
- possibly `src/beliefflow/env/adapter.py`

### Success criteria

- navigation uses semantic door identity
- execution still works through visible labels
- no executor rewrite required

---

## Phase 6: Cleanup And Contract Narrowing

### Goal

Once split mode is stable, remove legacy contract clutter.

### Tasks

1. Remove step-level waypoint fields from the active action path

2. Narrow action planner prompt/context

Remove legacy-only fields that are no longer needed there.

3. Decide what to do with:

- old `PlannerInput`
- old `PlannerOutput`
- `recommended_next_hop_*`
- legacy `LLMPlannerAgent`

4. Rewrite README / DEV_PLAN to reflect the new architecture

### Success criteria

- active code path matches current architecture docs
- control layers are easy to inspect and explain

---

## 6. Suggested Code Changes By File

## 6.1 `src/beliefflow/core/schemas.py`

Add:

- `RoomState`
- `WaypointPlannerInput`
- `WaypointPlannerOutput`
- `ActionPlannerInput`
- `ActionPlannerOutput`
- `NavigationPlan`

Retain temporarily:

- `PlannerInput`
- `PlannerOutput`

## 6.2 `src/beliefflow/core/state.py`

Add persistent state:

- room-state fields
- door observation / hypothesis / instance collections
- optional navigation-plan snapshot

## 6.3 `src/beliefflow/fsm/controller.py`

This will carry most of the migration work.

Add:

- room-state derivation
- waypoint boundary checks
- navigation plan derivation
- door hypothesis lifecycle
- visible anchor resolution
- split-mode control flow

## 6.4 `src/beliefflow/agents/`

Add:

- `waypoint_planner_agent.py`
- `action_planner_agent.py`

Keep temporarily:

- `planner_agent.py`

## 6.5 `demo_fsm.py`

Update agent construction to support:

- legacy planner mode
- split planner mode

## 6.6 `tests/`

Need new tests for:

- waypoint planner schema path
- action planner schema path
- room-state transitions
- bootstrap behavior
- door hypothesis resolution
- ambiguous same-label door handling

---

## 7. Validation Plan

## 7.1 Unit tests

Add focused tests for:

1. room-state transitions
2. fresh-room bootstrap entry/exit
3. waypoint replan boundary detection
4. navigation plan derivation
5. door hypothesis creation
6. door endpoint resolution after crossing
7. ambiguous label detection

## 7.2 Offline planner tests

Mock-client tests should cover:

1. waypoint planner keep decision
2. waypoint planner replace decision
3. action planner action + expected evidence
4. action planner fallback path

## 7.3 Integration tests

Legacy mode:

- must continue to run during migration

Split mode:

- should run end-to-end on at least one seed per preset before wider benchmark

## 7.4 Benchmarks

Minimum benchmark checkpoints:

1. after Phase 2
2. after Phase 3
3. after Phase 4/5

Track at least:

- node coverage
- 100% completion rate
- room entry counts
- waypoint churn
- room-state transitions
- repeated local loop rate

---

## 8. Practical Rollout Strategy

Recommended branch strategy:

1. keep current branch alive
2. implement migration in small commits
3. benchmark after each phase, not only at the end

Recommended commit granularity:

1. test fix + baseline
2. new schema/state types
3. controller room-state scaffolding
4. split waypoint/action agents
5. door hypothesis support
6. graph migration
7. cleanup/removal

This will make regressions much easier to locate.

---

## 9. Risks And Mitigations

### Risk 1: Too much change lands at once

Mitigation:

- keep legacy mode alive
- ship by phase

### Risk 2: Door semantics blocks everything

Mitigation:

- use partial door hypotheses first
- do not wait for full splitting logic before progressing

### Risk 3: LLM split increases complexity without benefit

Mitigation:

- preserve benchmark checkpoints
- compare split mode against legacy mode early

### Risk 4: Action planner loses too much context after contract narrowing

Mitigation:

- narrow gradually
- benchmark prompt/context size vs performance

---

## 10. First Three Concrete Coding Days

## Day 1

- fix failing planner test
- add schema/state scaffolding
- add controller mode switch

## Day 2

- implement room-state
- implement fresh-room bootstrap
- de-emphasize `recommended_next_hop_*`

## Day 3

- add waypoint planner + action planner split path
- run first split-mode smoke benchmark

Only after those three days:

- start door hypothesis migration

---

## 11. Bottom Line

The implementation order should be:

1. **stabilize baseline**
2. **add new contracts and state types**
3. **move control ownership into harness**
4. **split waypoint planner from action planner**
5. **migrate from gate labels to door semantics**
6. **clean up legacy path**

That order is the safest way to turn the current exploratory code into
the architecture the repo has already converged on conceptually.
