# BeliefFlow Current Problem Brief for Claude

Date: 2026-04-15

This note is the current, code-aligned problem statement for BeliefFlow after the non-oracle gate-candidate refactor work on 2026-04-15.

It is meant to answer one question clearly:

What is still actually broken now, after we already cut the bad edge from perception to topology?


## 1. Current Architecture Context

The project is now in the post-Slice-A state of the non-oracle door-anchor redesign.

Relevant design docs already in the repo:

- `docs/beliefflow_non_oracle_door_anchor_execution_plan_2026-04-15.md`
- `docs/beliefflow_non_oracle_door_anchor_redesign_2026-04-15.md`

Current high-level control stack:

1. `waypoint planner` updates low-frequency waypoint
2. harness/controller owns `room_state`
3. harness/controller owns `NavigationPlan`
4. `action planner` emits primitive action
5. topology is updated only from successful transition evidence

Relevant implementation files:

- `src/beliefflow/core/state.py`
- `src/beliefflow/rules/map_updater.py`
- `src/beliefflow/fsm/controller.py`


## 2. Runtime Semantics and Hard Constraints

These constraints are intentional and should not be weakened just to improve benchmark numbers.

Allowed as runtime evidence:

- parsed observations
- current agent pose / `room_id`
- action success / failure
- actual room change after action
- local episode history

Forbidden as runtime truth:

- `env.mask`
- `env.gates`
- `env.rooms_by_gate`
- `env.adjacent_rooms_by_room`
- `gate.ori_by_room`

Global principle:

> Only transition evidence creates topology.

This implies:

- seeing a gate does not create a confirmed door
- seeing a gate does not create a confirmed room edge
- seeing a gate does not imply persistent structural ownership by the current room


## 3. What Has Already Been Fixed

These were earlier real problems, but they are not the main open problem anymore.

### 3.1 Perception no longer directly creates topology

`GateCandidate` was introduced in `src/beliefflow/core/state.py`.

Gate observations now go to candidate memory instead of directly creating:

- door identity
- room graph edges
- topology truth

### 3.2 Topology now depends on actual room transition

Confirmed door / room graph updates are now driven by:

- successful doorway probing
- actual `room_before != room_after`

not by simple gate visibility.

### 3.3 The earlier catastrophic door-resolution failure family is narrower now

Example:

- `large/seed=11` used to fail badly
- now it can still reach `100% node coverage`
- reference: `benchmarks/phase2_20260415_120845.md`

So the current situation is not “door semantics are totally broken everywhere”.
The remaining failures are narrower and more specific.


## 4. Current Confirmed Status as of 2026-04-15

### 4.1 Local test status

Latest confirmed local test result:

- `C:\Users\YuCao\anaconda3\envs\py311\python.exe -m pytest -q`
- result: `46 passed`

### 4.2 Benchmark snapshots that matter

Useful reference runs:

- Aggregate snapshot with 6 `large` seeds:
  - `benchmarks/phase2_20260415_132145.md`
  - results:
    - `seed=1`: `100%`
    - `seed=2`: `100%`
    - `seed=3`: `96%`
    - `seed=5`: `74%`
    - `seed=11`: `100%`
    - `seed=17`: `100%`

- Stronger `seed=13` single run:
  - `benchmarks/phase2_20260415_143625.md`
  - `96% node coverage`
  - trace: `traces/episode_20260415_142636_bench_llm_split_large_seed13.jsonl`

- Current confirmed `seed=5` failure:
  - `benchmarks/phase2_20260415_154505.md`
  - `74% node coverage`
  - trace: `traces/episode_20260415_153705_bench_llm_split_large_seed5.jsonl`

- Later weaker `seed=13` run:
  - `benchmarks/phase2_20260415_161520.md`
  - `74% node coverage`
  - trace: `traces/episode_20260415_160604_bench_llm_split_large_seed13.jsonl`

- Last attempted fresh rerun:
  - `benchmarks/phase2_20260415_162030.md`
  - failed because the LLM tunnel was offline:
    - `NotFoundError`
    - `ERR_NGROK_3200`


## 5. What the Current Evidence Says

The remaining problems are not one single family.

At least three different things are happening:

1. completeness / audit tradeoff
2. local room completion after a successful transition
3. evaluation noise from repeated live LLM runs


## 6. Failure Family A: `large/seed=3` Looks Like Completeness / Audit

Reference files:

- `benchmarks/phase2_20260415_132145.md`
- `traces/episode_20260415_124644_bench_llm_split_large_seed3.jsonl`

Ground truth for `large/seed=3`:

- `rooms_by_gate = {'red door': [3, 1], 'blue door': [1, 2], 'green door': [2, 4]}`
- `objects_by_room = {`
  - `1: ['chair', 'computer', 'vase', 'oven', 'trash can']`
  - `2: ['lamp', 'microwave', 'table', 'printer', 'television']`
  - `3: ['air conditioner', 'bookshelf', 'scanner', 'refrigerator', 'sofa']`
  - `4: ['projector', 'monitor', 'cabinet', 'whiteboard', 'plant']`
  - `}`

Observed behavior in the `96%` run:

- final node coverage: `0.957`
- only missing object: `air conditioner`
- final `room_state`: `navigate_to_room`
- resolved doors already include:
  - `door_1: red door (1<->3)`
  - `door_2: green door (1<->2)`
  - `door_3: green door (4<->2)`

Interpretation:

- topology is mostly solved
- multiple doors are already resolved
- the failure is not “the system never found the room graph”
- it is much closer to “one object in one room was left behind before budget exhausted”

This is the cleanest example of a room completeness / second-pass audit problem.


## 7. Failure Family B: `large/seed=5` Is Not Just Audit

Reference files:

- `benchmarks/phase2_20260415_154505.md`
- `traces/episode_20260415_153705_bench_llm_split_large_seed5.jsonl`

Ground truth for `large/seed=5`:

- `rooms_by_gate = {'red door': [2, 4], 'blue door': [1, 3], 'green door': [2, 1]}`
- `adjacent_rooms_by_room = {2: [1, 4], 4: [2], 1: [2, 3], 3: [1]}`
- `objects_by_room = {`
  - `1: ['scanner', 'microwave', 'lamp', 'trash can', 'cabinet']`
  - `2: ['sofa', 'bookshelf', 'air conditioner', 'plant', 'computer']`
  - `3: ['monitor', 'refrigerator', 'projector', 'television', 'chair']`
  - `4: ['oven', 'whiteboard', 'printer', 'vase', 'table']`
  - `}`

Final state from the trace:

- final node coverage: `0.739`
- missing:
  - `oven`
  - `whiteboard`
  - `printer`
  - `vase`
  - `table`
  - `red door`
- resolved doors:
  - `door_1: blue door (1<->3)`
  - `door_2: green door (1<->2)`
- unresolved candidate still present:
  - `gatecand_r3_green_door` remains `raw`

Important point:

This failure is not “the harness cannot cross doors at all”.

The trace shows it does manage to:

- resolve `blue door` as `1<->3`
- resolve `green door` as `1<->2`
- enter room 2

But it still fails to sustain enough local completion in room 2 to discover:

- `red door`
- room 4
- all room 4 objects

So `seed=5` is closer to:

- “successful traversal exists, but post-transition local completion is too weak”

than to:

- “door semantics are fundamentally broken”

This is why I do not think `seed=5` is a pure audit problem like `seed=3`.


## 8. Failure Family C: `large/seed=13` Exposes Evaluation Noise

Reference files:

- stronger run:
  - `benchmarks/phase2_20260415_143625.md`
  - `traces/episode_20260415_142636_bench_llm_split_large_seed13.jsonl`
- weaker run:
  - `benchmarks/phase2_20260415_161520.md`
  - `traces/episode_20260415_160604_bench_llm_split_large_seed13.jsonl`

Ground truth for `large/seed=13`:

- `rooms_by_gate = {'red door': [2, 4], 'blue door': [1, 3], 'green door': [2, 1]}`
- `objects_by_room = {`
  - `1: ['chair', 'computer', 'lamp', 'monitor', 'television']`
  - `2: ['refrigerator', 'trash can', 'microwave', 'plant', 'whiteboard']`
  - `3: ['oven', 'scanner', 'bookshelf', 'vase', 'projector']`
  - `4: ['cabinet', 'table', 'printer', 'air conditioner', 'sofa']`
  - `}`

What matters here is not one exact terminal state.

What matters is that the same environment seed produced very different outcomes:

- `96%` in one run
- `74%` in another run

Final state from the weaker run:

- final node coverage: `0.739`
- missing:
  - `cabinet`
  - `table`
  - `printer`
  - `air conditioner`
  - `sofa`
  - `red door`
- only resolved door:
  - `door_1: blue door (1<->3)`
- unresolved candidate:
  - `gatecand_r3_green_door` remains `raw`

Interpretation:

- `seed=13` does contain a real control problem around candidate reacquisition / hidden frontier
- but it is also currently too noisy to use as a single-run proof of improvement

This matters a lot:

If the same seed flips between `96%` and `74%`, then single-run benchmark deltas are not trustworthy enough for fine-grained controller tuning.


## 9. Experiments Tried on 2026-04-15 and Then Rejected

These were tried seriously, but I do not currently recommend adopting them as-is.

### 9.1 Anchor reacquire for pending doorway probe

Idea:

- if doorway probe drifted away from remembered local anchor, force explicit reacquire before probing again

Outcome:

- did not robustly improve `seed=5`
- harmed `seed=13`
- reverted

### 9.2 Allocentric wall-side normalization and direct wall-normal doorway probe

Idea:

- convert phrases like `on left wall` into a more explicit wall-direction hypothesis
- use that to choose first doorway crossing direction deterministically

Outcome:

- locally plausible
- could reproduce correct crossing behavior in specific doorway cases
- but did not give a robust benchmark improvement
- also damaged other seeds
- reverted

### 9.3 Room object quota / underfilled-room heuristic before hidden frontier

Idea:

- if a room had “too few observed objects”, keep `complete_room` active instead of switching to hidden frontier

Outcome:

- swallowed legitimate hidden-frontier cases
- worsened benchmark behavior
- reverted


## 10. What Is Still Retained from This Turn

These are still present in the current worktree and are not the rolled-back parts:

- `GateCandidate` memory remains
- candidate-targeted hidden-frontier planning remains
- current-room visible unresolved-candidate preference remains
- no-op hidden-frontier deadlock guard remains

In other words:

- the system does now have `perception -> candidate memory`
- but that is not yet enough to make large-seed behavior stable


## 11. My Current Diagnosis

### 11.1 `seed=3`

This is mainly:

- a completeness / audit problem

not:

- a topology problem

### 11.2 `seed=5`

This is mainly:

- a post-transition local completion problem

More concretely:

- after successfully entering room 2, the harness does not reliably stay in the correct local completion mode long enough to discover `red door` and room 4

So I would currently classify it as:

- not pure audit
- not pure door ontology
- more like room-local completion competing badly with global navigation pressure

### 11.3 `seed=13`

This is partly:

- hidden-frontier / candidate reacquisition weakness

but also:

- evaluation noise

So it is useful as a warning sign, but dangerous as a single-run optimization target.


## 12. What I Think the Real Open Problem Is

The current open problem is no longer:

- “how do we stop gate sightings from creating fake topology?”

That part is already addressed better than before.

The real open problem now is:

How should the harness define and manage room completion, second-pass audit, and candidate reacquisition under non-oracle constraints, without collapsing back into cheating or endless probing loops?

That question has three subparts:

1. When is a room “temporarily complete”?
2. When should the harness re-enter a room for audit?
3. How do we keep post-transition local completion from being preempted too early by global hidden-frontier pressure?


## 13. What I Do Not Want as an Answer

I do not want suggestions that rely on:

- using `mask`
- using ground-truth gate adjacency at runtime
- assuming that visible gate == structural room-local anchor
- hand-wiring topology from environment metadata

I also do not want a full rewrite unless absolutely necessary.

The next useful step should be:

- semantically correct
- minimal
- debuggable


## 14. Concrete Questions for Claude

These are the questions I actually want help with.

### Q1. How should `seed=5` be classified?

Is `large/seed=5` best thought of as:

- a doorway-probe state machine problem
- a room-local completion problem
- or a two-stage problem where traversal succeeds but room completion exits too early?

### Q2. What is the right non-oracle definition of “room temporarily complete”?

I do not think there is an absolute completeness definition.

So what is the right operational definition for BeliefFlow?

For example, should it depend on:

- recent novelty decay
- candidate exhaustion
- vantage diversity
- unsuccessful local probes
- remaining budget

### Q3. Should BeliefFlow explicitly separate:

- exploration phase
- audit phase

If yes:

- what should trigger the transition
- and how should audit choose which room to revisit first?

### Q4. For `seed=5`, should the next mechanism live in:

- `complete_room`
- `search_hidden_frontier`
- doorway probing
- or a new post-transition room-local state?

### Q5. How should progress be evaluated when the same `large/seed=13` can produce both `96%` and `74%`?

What is the right evaluation protocol for controller changes under live LLM variance?

For example:

- repeated runs per seed?
- fixed benchmark seed set with multiple trials each?
- frozen rule planner for controller-only ablations?
- parser fixed / action planner live?


## 15. My Current Leaning

If I had to pick one direction now, I would not go back to door topology redesign first.

I would focus on:

1. defining a clean `temporary room completion` rule
2. adding an explicit second-pass `audit` notion
3. protecting post-transition local completion from being preempted too early

Why:

- that explains `seed=3`
- it plausibly explains `seed=5`
- and it avoids overfitting to noisy `seed=13`

But I am not fully confident that this is the smallest correct next move.
That is exactly the point of asking Claude.
