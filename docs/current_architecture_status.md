# BeliefFlow Current Architecture Status

**Date**: 2026-04-14  
**Purpose**: capture the current best understanding of BeliefFlow's
original intent, completed evolution, current architectural state, and
the next development priorities.

---

## 1. Executive Summary

BeliefFlow should no longer be thought of as a "planner prompt
optimization" project.

Its real goal is to build a **spatial cognition harness** for ToS-style
partially observable navigation:

- harness owns structured belief, graph state, and control scaffolding
- LLM remains a thin planner/parser layer
- deterministic state maintenance and verification stay in rules/controller
- the system externalizes working memory that monolithic prompt baselines
  keep implicit

The repo has already validated three important claims:

1. **FSM + structured state is a viable control architecture**
2. **non-oracle structured memory can materially improve large-scene
   exploration**
3. **the current bottleneck is now control layering / navigation
   semantics, not raw prompt wording**

The current repo state has one important drift:

- the latest design direction is **room-state-driven navigation**
- the current uncommitted code is still partly on the earlier
  **graph + primitive next-hop hint** path

That mismatch should be cleaned up before more prompt tuning.

---

## 2. Original Intent

The original project intent is explicit in
`docs/internal/ToS_FSM_Project_Plan.md`:

- ToS reveals failures such as active-passive gap, exploration
  inefficiency, belief instability, and belief inertia
- those failures were interpreted not only as model limitations, but as
  consequences of a monolithic end-to-end prompt architecture
- the proposed alternative was:

`FSM + multi-agent roles + explicit structured shared state + tool-driven update`

The intended research claim was never just:

- "can we tune a better planner prompt?"

It was:

- "can an explicit, modular harness maintain spatial belief more stably
  than a monolithic prompt system?"

This remains the correct project framing.

References:

- `docs/internal/ToS_FSM_Project_Plan.md`
- `docs/internal/DEV_PLAN.md`
- `docs/internal/REVIEW_REPORT.md`

---

## 3. Evolution So Far

### 3.1 Phase 0/1: Rule-first baseline

This was the correct opening move.

What was achieved:

- full FSM pipeline landed first without LLM dependence
- clean contracts were defined via Pydantic schemas
- a deterministic lower bound was established for later LLM comparison

Why it mattered:

- architecture viability was validated before model integration
- later LLM regressions could be diagnosed against a known-good baseline
- state/control boundaries were made explicit early

Status:

- complete
- still a strong baseline and debugging anchor

### 3.2 Phase 1.5: Harness refactor

This was the architectural inflection point.

Key additions:

- `PrimitiveRegistry`
- `BeliefDiff`
- `TaskSpec`
- `EpisodeTrace`
- backbone-agnostic client abstraction

Why this matters:

- LLM agents did not have to grow out of raw action strings
- the repo aligned with harness-style systems such as CaP-Agent0
- BeliefFlow got its most distinctive idea: **BeliefDiff as a
  deterministic replacement for VDM**

BeliefDiff is still one of the best ideas in the repo:

- zero-token
- deterministic
- unit-testable
- naturally serializable
- exploits the fact that belief already lives in structured state

### 3.3 Phase 2: Live LLM integration

This phase did more than connect a model.

What was achieved:

- real vLLM/Gemma integration
- parser/planner/revision agents
- offline mock tests
- controller-side schema/retry hardening
- end-to-end benchmarking

Important outcome:

- the repo moved from "architecture prototype" to "research instrument"

### 3.4 v4 room-graph patch

This is the result currently presented in `README.md`.

Core idea:

- expose `known_uncrossed_gates`
- expose `gates_seen_per_room`
- keep anti-oscillation narrow (`last_gate_crossed`, TTL=1)

Why it mattered:

- it showed that large-scene failure was not purely a reasoning limit
- a minimal non-oracle structured memory patch could break a pathological
  exploration loop
- the repo gained a concrete thesis: working-memory externalization is a
  real part of the ToS exploration bottleneck

This result is still important, but it is no longer the whole story.

---

## 4. What Has Actually Been Learned Since v4

The most important learning after the v4 success is that the remaining
problem has shifted.

The repo is no longer mainly blocked by:

- lack of frontier signal

It is now mainly blocked by:

- how high-level room goals are converted into stable navigation behavior

The sequence of post-v4 notes captures this progression clearly.

### 4.1 Frontier semantics problem

The first realization was that frontier truth and retry suppression had
been conflated.

Bad pattern:

- a gate can still represent real frontier value
- but also need temporary local suppression after an unproductive retry

Those should not be represented by the same field.

Correct conclusion:

- frontier semantics should stay stable
- anti-loop / cooldown should be separate short-horizon control signals

Reference:

- `docs/planner_prompt_frontier_issue_20260411.md`

### 4.2 Plan-belief problem

The next realization was deeper:

- BeliefFlow still lacked explicit belief over the **expected
  consequence of the current plan**

The planner could output an action and a coarse tag, but was not forced
to maintain a strong falsifiable hypothesis about:

- why the action was chosen
- what evidence it expected
- how confidence should change after execution

Correct conclusion:

- the next Bayesian upgrade should operate on explicit planning
  hypotheses, not only on object/gate/room belief

Reference:

- `docs/belief_flow_bayesian_issue_20260411.md`

### 4.3 Tag-family posterior regression

An attempted upgrade used coarse `expected_tag` families as posterior
units.

This regressed.

Why it regressed:

- `new_room` is too coarse to be a real hypothesis unit
- `new_object` is also too coarse
- ToS room transition evidence is often delayed
- family-level penalties over-regularized the planner

Correct conclusion:

- Bayesian update remains the right direction
- but **tag family** is the wrong unit
- future posterior memory must be tied to more local context such as
  `(action, target, room-context, expected evidence)`

Reference:

- `docs/tag_family_posterior_regression_20260411.md`

### 4.4 Waypoint layer

The next improvement was to insert a missing intermediate layer:

`belief -> waypoint -> primitive`

This was a real advance.

Why:

- pure primitive-level control was too low-level
- the harness needed to detect subgoal failure, not only primitive failure

Correct retained insight:

- waypoint is useful
- waypoint should be stable across several steps
- waypoint progress/stall should be measured by the harness

Reference:

- `docs/waypoint_semantics_20260412.md`

### 4.5 Graph / next-hop experiments

The next step added a minimal room-gate graph and began deriving
`recommended_next_hop`.

This was a useful exploration step, but it also revealed a boundary:

- the current graph is only a coarse connectivity sketch
- it is not yet reliable enough to safely drive primitive-level routing

Correct conclusion:

- graph is useful as harness-maintained structure
- graph should not yet be over-trusted as an action router

Reference:

- `docs/navigation_graph_dev_plan_20260412.md`

### 4.6 Current best conclusion: room-state must become primary

The latest architectural conclusion is the cleanest one so far:

`room-state -> waypoint -> navigation -> action`

Meaning:

- room-state is the main high-level navigation boundary
- waypoint remains, but as a lower-frequency subgoal layer
- navigation bridges room-level intent to local execution
- action is the uncertain primitive layer only

This is currently the best description of where BeliefFlow should go.

Reference:

- `docs/room_state_navigation_requirements_20260414.md`

---

## 5. Current Code State

### 5.1 What is already in code

The codebase already contains substantial machinery for the current
direction:

- controller-maintained room/gate memory
- gate cooldown separation
- room and gate potentials
- waypoint tracking
- graph summaries
- harness recommendations
- planner expected-evidence output

Key files:

- `src/beliefflow/fsm/controller.py`
- `src/beliefflow/core/schemas.py`
- `src/beliefflow/agents/planner_agent.py`

### 5.2 Current architectural drift

The most important drift today is:

- latest architecture docs say primitive-level next-hop should be
  rolled back or de-emphasized
- current uncommitted code still exposes and emphasizes
  `recommended_next_hop_*`

This means the repository currently spans **two different design
moments**:

1. graph + next-hop exploration
2. room-state-first cleanup

The docs are already ahead of the code.

### 5.3 Planner contract is too wide

The current `PlannerInput` now carries many layers at once:

- belief state
- frontier state
- loop signals
- plan-belief summary
- room/gate potentials
- waypoint state
- graph state
- high-level recommendation
- next-hop recommendation

This is understandable during exploration, but it is wider than the
intended "thin LLM" direction.

The next cleanup should narrow the contract after the room-state
navigation boundary is stabilized.

---

## 6. What Is Validated vs What Is Still Open

### 6.1 Validated

These claims are already well supported by code and experiments:

- rule-first FSM architecture works
- harness refactor was the correct move
- BeliefDiff is a strong core abstraction
- live LLM integration is real, not mocked
- non-oracle room/gate state can materially improve exploration
- prompt-only framing is not sufficient for large-scene stability
- control/state semantics matter more than wording once scenes get large

### 6.2 Still open

These are not yet settled:

- whether current room-state guidance will generalize across large seeds
- how to represent door identity beyond raw gate label
- what the correct posterior unit is for plan-level belief update
- whether ensemble materially helps once control layering is cleaner
- whether MacroLibrary is necessary immediately, or only after
  room-state/navigation cleanup

---

## 7. Benchmark Interpretation

The benchmark archive shows that the repo has moved beyond one lucky
single-seed patch, but also that the system is not yet stabilized.

Important interpretation:

- there are strong runs showing that the current framework can solve
  large scenes
- there are also sharp regressions when control semantics become
  over-eager or graph hints are over-trusted

So the correct reading is not:

- "the architecture failed"

It is:

- "the architecture is expressive enough, but the control layering is
  still unstable"

This is exactly why more prompt micro-tuning should not be the next
priority.

Representative files:

- `benchmarks/phase2_20260411_193353.md`
- `benchmarks/phase2_20260412_201153.md`
- `benchmarks/phase2_20260412_211156.md`
- `benchmarks/phase2_20260412_230911.md`
- `benchmarks/phase2_20260413_004923.md`

---

## 8. Documentation State

The repo narrative is currently split across several generations:

### 8.1 Still useful

- `docs/internal/ToS_FSM_Project_Plan.md`
- `docs/internal/DEV_PLAN.md`
- `docs/internal/STAGE_REPORT.md`
- `docs/internal/REVIEW_REPORT.md`

### 8.2 Now more current than README

- `docs/planner_prompt_frontier_issue_20260411.md`
- `docs/belief_flow_bayesian_issue_20260411.md`
- `docs/tag_family_posterior_regression_20260411.md`
- `docs/waypoint_semantics_20260412.md`
- `docs/navigation_graph_dev_plan_20260412.md`
- `docs/room_state_navigation_requirements_20260414.md`

### 8.3 Current mismatch

`README.md` still tells the v4 room-graph success story.

That story is true, but incomplete.

It does not yet reflect:

- the waypoint layer
- the graph/next-hop experiments
- the latest decision that room-state should become primary

This file exists to bridge that gap until README and DEV_PLAN are
rewritten.

---

## 9. Immediate Engineering Debt

### 9.1 Test drift

Current local test baseline is not fully clean.

At the time of writing:

- `pytest -q` => `12 passed, 1 failed`

The failing test is:

- `tests/test_planner_agent_offline.py::test_schema_fallback_path`

Cause:

- test still expects the older fallback prompt contract
  (`action` + `reasoning`)
- implementation now uses the newer contract
  (`action` + `expected`)

This is normal architectural drift, but it should be fixed before making
larger control changes.

### 9.2 Current branch scope

Current branch:

- `planner-prompt-optimization`

This branch name no longer describes the real work very well.

The actual work has already shifted toward:

- room-state navigation semantics
- graph ownership
- harness-side control layering

---

## 10. Recommended Next Development Order

The next work should optimize for architectural cleanup, not new feature
breadth.

### Phase A: Stabilize control layering

Do first:

1. remove or feature-flag primitive-level `recommended_next_hop_*` from
   the active control path
2. make high-level recommendation room-transition / completion /
   hard-failure driven instead of step-driven
3. preserve graph as structure and observability, not as a direct action
   router

Success condition:

- high-level recommendation no longer thrashes every primitive step

### Phase B: Implement explicit room-state and fresh-room bootstrap

Do next:

1. define room-state as the primary navigation boundary in the harness
2. when entering a fresh room, pause global navigation
3. bootstrap local structure first: scan, discover gates, establish exits
4. resume global room-level navigation only after enough local structure
   exists

Success condition:

- entering a new room does not immediately pull the agent back out

### Phase C: Upgrade graph semantics

After control layering is stable:

1. move from raw gate-name identity toward door-instance / candidate
   room-pair semantics
2. derive lightweight room-to-room adjacency
3. keep graph updates deterministic

Success condition:

- graph becomes navigation-relevant without collapsing repeated labels

### Phase D: Reintroduce navigation hints carefully

Only after A-C:

1. reintroduce room-level navigation recommendation
2. later reintroduce navigation-level next hop
3. only then consider whether primitive-level bridge hints are safe again

Success condition:

- graph hints improve behavior without reopening limit-cycle regressions

### Phase E: Plan-belief upgrade at the right unit

Only after navigation is cleaner:

1. keep `expected.room_change` / `expected.new_objects`
2. stop treating `expected_tag` as the posterior unit
3. attach belief update to local planning hypotheses such as:
   - specific gate attempt in a specific room context
   - specific hidden-frontier search hypothesis
   - specific local completion hypothesis

Success condition:

- repeated falsified local hypotheses lose support without suppressing
  whole action families

---

## 11. Recommended Documentation Follow-up

After code cleanup begins, the repo docs should be consolidated in this
order:

1. update `README.md` to reflect that v4 was a key milestone, not the
   final architecture
2. rewrite the active section of `docs/internal/DEV_PLAN.md`
3. keep this file as the short current-state bridge
4. later fold the strongest parts of the 2026-04-11 to 2026-04-14 notes
   into one cleaner architecture note

---

## 12. Bottom Line

BeliefFlow has already succeeded at the hardest early step:

- it established a credible harness alternative to monolithic ToS-style
  prompting

The project is now in a different phase.

The key question is no longer:

- "can better prompt wording fix the planner?"

The key question is:

- "can room-state-centered harness control reliably turn belief and graph
  structure into stable navigation behavior?"

That is the correct next frontier for the repo.
