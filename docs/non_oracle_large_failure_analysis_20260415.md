# BeliefFlow Large Failure Analysis (Non-Oracle Harness)

Date: 2026-04-15

## Executive Summary

I tightened the harness so door handling is less ToS-specific and less oracle-like:

- no label-only door merge
- no gate `room_id` reassignment from env mask
- doorway traversal uses an action-based probe sequence
- pending doorway probes stay active instead of dropping immediately into `recover`
- gate recording now uses current FOV only, not stale previously observed gate objects

This did fix one real class of failures:

- `large seed=11` now reaches 100% node coverage: `benchmarks/phase2_20260414_235919.md`
- `large seed=3` now reaches 100% node coverage: `benchmarks/phase2_20260415_000737.md`

However, once the oracle-like shortcuts were removed, the remaining large-scale problem became clearer. The harness still fails on multiple large seeds:

- `seed=1`: 91% node, budget
- `seed=2`: 96% node, budget
- `seed=5`: 91% node, budget
- `seed=17`: 74% node, budget

See `benchmarks/phase2_20260415_004329.md`.

My current conclusion is:

1. local doorway probing is no longer the main blocker
2. the real blocker is now **door anchor attribution and memory under non-oracle observations**
3. there is also a smaller secondary issue in **budget-aware room completion**

## Hard Constraint

The next design should **not cheat** by using ToS internals as runtime truth.

At runtime, the harness should only rely on:

- parsed observations
- current agent pose / room id
- action success/failure
- actual room change after actions
- local episode history

It should **not** rely on:

- env `mask`
- env `gates`
- env `rooms_by_gate`
- env `adjacent_rooms_by_room`
- gate `ori_by_room`

Using those may be acceptable for offline evaluation or debugging, but not as the online control solution.

## What Changed In Code

The main relevant files are:

- `src/beliefflow/fsm/controller.py`
- `src/beliefflow/rules/map_updater.py`
- `src/beliefflow/core/state.py`

Important current behavior:

- `RuleMapUpdater` still writes every visible object's `room_id` as `state.agent.room_id`
  - see `src/beliefflow/rules/map_updater.py`
- `ObjectBelief.room_id` is a single scalar field for both regular objects and gates
  - see `src/beliefflow/core/state.py`
- controller now avoids oracle gate reassignment, but still builds room<->door memory from gate observations
  - see `src/beliefflow/fsm/controller.py`

This means the current representation still conflates at least three different things:

1. the room the agent is standing in when it sees a gate
2. the room-side anchor from which the gate is reachable
3. the actual structural door instance connecting two rooms

That conflation is now the main problem.

## Current Benchmark State

### Solved targeted seeds

- `seed=11`: `benchmarks/phase2_20260414_235919.md`
  - 27 steps
  - 100% node coverage
- `seed=3`: `benchmarks/phase2_20260415_000737.md`
  - 42 steps
  - 100% node coverage

These were mainly fixed by keeping pending doorway probes alive and driving them through a local action sequence.

### Still failing seeds

From `benchmarks/phase2_20260415_004329.md`:

| seed | steps | node | edge | term |
|---|---:|---:|---:|---|
| 1 | 50 | 91% | 47% | budget |
| 2 | 50 | 96% | 51% | budget |
| 5 | 50 | 91% | 44% | budget |
| 17 | 50 | 74% | 27% | budget |

Tests are currently clean:

- `39 passed`

## What The Failures Actually Look Like

### Seed 1

Final state:

- current room: 4
- room state: `navigate_to_room`
- active nav target: `door_5 = green door`

But the true gate layout for seed 1 is:

- `red door`: rooms `[3, 1]`
- `blue door`: rooms `[4, 2]`
- `green door`: rooms `[2, 1]`

So room 4 should only be incident to **blue**, not **green**.

This means the harness ended up believing there is a room-4-local `green door` anchor, which is structurally impossible.

Missing objects:

- `computer`, `microwave`

Both are actually in room 4, so the system both:

- mis-attributed the gate situation in room 4
- failed to finish local completion in room 4

### Seed 5

Final state:

- current room: 3
- room state: `navigate_to_room`
- active nav target: `door_3 = green door`

But the true gate layout for seed 5 is:

- `red door`: rooms `[2, 4]`
- `blue door`: rooms `[1, 3]`
- `green door`: rooms `[2, 1]`

So room 3 should only be incident to **blue**, not **green**.

Again, the harness is carrying an impossible room-local gate anchor.

Missing objects:

- `oven`, `table`

Both are actually in room 4. So this seed looks like:

- wrong gate anchor attribution
- failure to route back into the truly missing room

### Seed 17

Final state:

- current room: 4
- room state: `navigate_to_room`
- active nav target: `door_4 = green door`

But the true gate layout for seed 17 is:

- `red door`: rooms `[4, 2]`
- `blue door`: rooms `[1, 3]`
- `green door`: rooms `[1, 2]`

So room 4 should only be incident to **red**, not **green**.

This is the cleanest example that the harness is mixing up:

- seeing a gate from a room
- owning that gate as a room-local anchor

Missing objects:

- `bookshelf`, `cabinet`, `chair`, `scanner`, `trash can` in room 3
- `table` in room 1

This is not just one missed object. This is a navigation/control failure caused by unstable gate anchoring.

### Seed 2

This seed is slightly different.

Final state:

- current room: 4
- room state: `complete_room`
- node coverage: 96%
- missing object: `cabinet` in room 2

This looks less like gross door corruption and more like:

- the system spent too much budget before full coverage
- room completion / exit policy may still be too weak or too myopic

So I think seed 2 is a **secondary budget/completion problem**, not the main ontology problem.

## Main Diagnosis

### 1. `ObjectBelief.room_id` is the wrong abstraction for gates

For regular objects, a single `room_id` is fine.

For gates, a single `room_id` is not enough, because the harness needs to distinguish:

- `observed_from_room`
- `currently visible from this room`
- `this gate anchor is reachable from this room`
- `this door structurally connects room A <-> room B`

The current object model collapses these into one field.

### 2. Gate observations are still being over-committed into room-local structure

`RuleMapUpdater` writes visible gates with `room_id = state.agent.room_id`.

That is a reasonable local observation record, but it is **not** a valid structural claim.

After removing oracle gate reassignment, this became visible:

- a gate seen while standing in room 4 can get stored as if it were a room-4-local anchor
- even when structurally that gate belongs to some other room pair

This is exactly the pattern in seeds `1`, `5`, and `17`.

### 3. The harness still lacks a principled room-local door anchor memory

What we actually need is not:

- "gate object has room_id = X"

but something closer to:

- "from room X, I have seen a gate label L at approximate anchor position P"
- "I have tried crossing from this anchor N times"
- "crossing evidence has or has not linked this anchor to another room"

In other words, the harness needs an explicit **door anchor memory**, separate from generic object belief.

### 4. Door identity and door anchor are currently mixed together

Under non-oracle constraints, the harness should not assume:

- one observed gate label in one room immediately equals a resolved door instance

Instead, it likely needs:

- room-local anchor sightings
- a door instance hypothesis layer
- transition evidence to connect anchors across rooms

Right now those layers are still mixed.

### 5. There is also a secondary budget-aware room completion issue

Seed 2 strongly suggests that even with mostly correct navigation, the harness can still miss one object because:

- it exits a room too early
- or enters the last room too late
- or does not reprioritize remaining object uncertainty under a tight budget

This is probably not the main blocker, but it is real.

## What I Think Is The Real Open Problem

The core open problem is:

**How should BeliefFlow represent and update door anchors under pure observation + transition evidence, without using ToS oracle geometry?**

More concretely:

1. How should a gate sighting be represented?
2. How should the harness distinguish:
   - observed-from room
   - anchor room
   - structural door endpoints
3. When can two room-local gate sightings be merged into one door instance?
4. How should navigation revisit a previously seen door anchor that is not currently in FOV?
5. How should controller logic avoid inventing impossible room-local anchors?

## What I Would Ask Claude / GPT-5.4 Pro

I would ask for a proposal that respects these constraints:

1. Runtime must not use ToS `mask` / `gates` / adjacency as online truth.
2. The design should explicitly separate:
   - generic object belief
   - room-local door anchor memory
   - structural door instance hypotheses
3. The proposal should explain how to recover from cross-room visibility without oracle room reassignment.
4. The proposal should explain how to revisit anchors not currently in FOV.
5. The proposal should include controller-state implications, not just data schema.

Concrete questions:

- What is the right state model for a gate under these constraints?
- Should a door anchor be keyed by `(label, observed_from_room)` or something richer?
- How should anchor merge / split decisions be made without geometry oracle?
- How should `navigate_to_room` behave when only a stale local anchor exists?
- How should `complete_room` trade off against unresolved anchor revisits under a 50-step budget?

## My Current Best Guess

I currently suspect the next correct step is:

1. keep `ObjectBelief` for normal objects
2. stop treating gates as ordinary objects for structural memory
3. introduce a separate `DoorAnchor` layer
4. let `DoorInstance` be created only from transition evidence
5. let navigation target anchors, not generic gate objects

But I am not yet confident enough in the exact update rules to implement that blindly.

That is why I am writing this note before the next code change.

## Relevant Files

- `src/beliefflow/core/state.py`
- `src/beliefflow/rules/map_updater.py`
- `src/beliefflow/fsm/controller.py`
- `tests/test_controller_navigation_scaffolding.py`
- `tests/test_gate_navigation_runtime.py`

## Relevant Benchmark Artifacts

- `benchmarks/phase2_20260414_235919.md`
- `benchmarks/phase2_20260415_000737.md`
- `benchmarks/phase2_20260415_004329.md`

## Relevant Trace Artifacts

- `traces/episode_20260414_235415_bench_llm_split_large_seed11.jsonl`
- `traces/episode_20260414_235929_bench_llm_split_large_seed3.jsonl`
- `traces/episode_20260415_000758_bench_llm_split_large_seed1.jsonl`
- `traces/episode_20260415_001748_bench_llm_split_large_seed2.jsonl`
- `traces/episode_20260415_002546_bench_llm_split_large_seed5.jsonl`
- `traces/episode_20260415_003518_bench_llm_split_large_seed17.jsonl`
