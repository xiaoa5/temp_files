# Surrogate Large Failure Analysis: `seed=13` and `seed=42`

Date: 2026-04-15

Primary benchmark reference:
- [phase2_20260415_192037.md](/C:/project/my_data/beliefflow/benchmarks/phase2_20260415_192037.md)

Primary traces:
- `seed=13`: [episode_20260415_191943_bench_surrogate_split_large_seed13.jsonl](/C:/project/my_data/beliefflow/traces/episode_20260415_191943_bench_surrogate_split_large_seed13.jsonl)
- `seed=42`: [episode_20260415_191957_bench_surrogate_split_large_seed42.jsonl](/C:/project/my_data/beliefflow/traces/episode_20260415_191957_bench_surrogate_split_large_seed42.jsonl)

## 1. Context

Current surrogate large 10-seed sweep:
- Success seeds: `2 / 7 / 11 / 17 / 101`
- Failure seeds: `1 / 3 / 5 / 13 / 42`
- Aggregate: `5/10` at `100% node coverage`

This note focuses on `seed=13` and `seed=42` because they now represent two different unresolved failure families:

- `seed=13`: **candidate reacquire / local probe failure**
- `seed=42`: **room-local completion / hidden-door discovery failure**

The important point is that they are no longer the same problem.

## 2. `seed=13` Summary

Final result:
- `52% node coverage`
- `25% edge coverage`
- visited rooms: only `1` and `3`
- resolved topology: only `door_1 = blue door (1<->3)`

Final missing objects:
- `refrigerator`
- `trash can`
- `microwave`
- `plant`
- `whiteboard`
- `cabinet`
- `table`
- `printer`
- `air conditioner`
- `sofa`
- `red door`

Final gate candidates:
- room `1`: `blue door`, `green door`
- room `3`: `blue door`, `green door`
- only `blue door` is resolved
- both `green door` candidates remain unresolved

### 2.1 What is not the problem anymore

This seed is **not** mainly failing because the harness chooses the wrong hidden-frontier room.

Evidence:
- After the recent controller fixes, hidden frontier eventually stays in room `3`.
- Endgame `room_state` is repeatedly `search_hidden_frontier` with `target_room_id = 3`.
- The active target is specifically the unresolved `green door` candidate.

So the old problem:
- "the controller keeps leaving the right room"

is no longer the main blocker here.

### 2.2 Failure timeline

High-level room transitions:
- step `0`: start in room `1`
- step `2`: cross `blue door` into room `3`
- step `13`: cross back into room `1`
- step `29`: cross into room `3` again
- step `47`: accidentally cross back into room `1`

Key candidate events:
- step `13`: `gatecand_r3_green_door` first appears in room `3`
- step `20`: `gatecand_r1_green_door` first appears in room `1`
- neither candidate is ever promoted into confirmed topology

Critical late segment:
- steps `35-47`: controller stays in `search_hidden_frontier`
- navigation target remains `green door` in room `3`
- actions alternate between `MoveForward()` and rotations near the same local region
- step `47`: the agent crosses `blue door` back to room `1`, which is explicitly the wrong structural transition

### 2.3 Root cause

This seed has now collapsed into a very specific issue:

**BeliefFlow has candidate memory, but does not yet have a strong candidate-centered local probe policy.**

More precisely:
- it can remember `gatecand_r3_green_door` with a position estimate
- it can decide that room `3` is the right room to search
- it can enter `search_hidden_frontier`
- but once local movement near that remembered anchor becomes awkward, it falls back to a weak mix of:
  - direct-to-anchor movement
  - generic rotate/forward probing
  - incidental re-contact with the already-known `blue door`

This produces a bad endgame:
- the agent does not stabilize around a local probe pattern for `green door`
- it never resolves the candidate
- eventually it leaks back through the known `blue door`

### 2.4 Why this is not just a doorway bug

The controller is not failing to cross a visible, explicit target door.

Instead:
- the unresolved candidate is only remembered structurally
- the problem is **how to reacquire a not-currently-visible candidate from a weak anchor estimate**

That is a different problem from:
- "visible door, but MoveForward/Rotate sequence is broken"

### 2.5 Best classification

`seed=13` should now be classified as:

**candidate reacquire / local anchor probe**

not:
- hidden-frontier room selection
- stale room waypoint
- generic doorway probing
- pure room completeness

### 2.6 Most likely next fix direction

The next fix for this family should live in a dedicated candidate-local policy, not in generic room completion.

The missing mechanism is something like:
- anchor-centered reacquire mode
- short local search pattern around the remembered anchor
- explicit "failed approach" memory
- avoid crossing non-target resolved doors while candidate reacquire is active

In short:

`GateCandidate memory -> probe policy`

is still too weak.

## 3. `seed=42` Summary

Final result:
- `65% node coverage`
- `37% edge coverage`
- visited rooms: `1 -> 2 -> 4 -> 2 -> 4`
- room `3` is never visited
- `green door` is never observed

Final missing objects:
- `air conditioner`
- `microwave`
- `chair`
- `lamp`
- `cabinet`
- `projector`
- `whiteboard`
- `green door`

Final resolved doors:
- `door_1 = blue door (1<->2)`
- `door_2 = red door (2<->4)`

There is no topology bug here:
- the resolved edges are coherent
- the harness does not invent impossible room pairs

### 3.1 What is not the problem

This seed is **not** primarily a candidate reacquire failure.

Reason:
- the missing bridge, `green door`, is never observed at all
- there is no unresolved `green` candidate to reacquire

So this is not like `seed=13`.

### 3.2 Failure timeline

High-level room transitions:
- step `3`: room `1 -> 2` through `blue door`
- step `14`: room `2 -> 4` through `red door`
- step `26`: room `4 -> 2` through `red door`
- step `38`: room `2 -> 4` through `red door`

Important observation:
- all successful traversal is concentrated on the already-discovered `blue` and `red` paths
- room `3` remains fully unseen

First room-2 visit:
- step `3`: room `2` is entered
- visible objects include `table`, `sofa`, `trash can`, `refrigerator`, `red door`
- steps `6-11`: local completion explores around currently visible structure
- step `12`: hidden frontier starts targeting `red door`
- step `13`: jumps to `red door`
- step `14`: enters room `4`

Second room-2 visit:
- step `26`: room `2` re-entered
- steps `27-31`: local completion continues, seeing `plant`, `sofa`, `red door`, `blue door`
- step `32`: navigation already pivots away again
- step `37`: jumps to `red door`
- step `38`: re-enters room `4`

At no point does room `2` reveal `green door`.

### 3.3 Root cause

This seed is best understood as:

**room-local completion is too willing to consider a multi-door room "good enough" after surveying around already-known anchors.**

More concretely:
- room `2` has visible, actionable `blue door` and `red door`
- those two known doors dominate local movement and backtracking decisions
- hidden frontier can be satisfied by "go through the known unresolved/resolved doorway I already have"
- room `2` never gets a stronger second-pass search for a third, still-unseen doorway

So the system is structurally competent enough to do:
- `1 <-> 2`
- `2 <-> 4`

but not disciplined enough to say:
- "room `2` is a high-risk incomplete room because it mediates remaining unseen structure and should get a more deliberate unknown-door search"

### 3.4 Why this is different from `seed=5`

`seed=5` and `seed=42` are related, but not identical.

Shared trait:
- both indicate that local room completion is still too weak for hidden door discovery

Difference:
- `seed=5` already improved enough to at least create the crucial missing candidate in some runs
- `seed=42` is earlier in the failure chain: the hidden door (`green`) is never discovered at all

So `seed=42` is a purer example of:

**unknown-door discovery failure inside an already-visited room**

### 3.5 Best classification

`seed=42` should be classified as:

**room-local completion / hidden-door discovery**

not:
- candidate reacquire
- topology corruption
- invalid room-path navigation

### 3.6 Most likely next fix direction

The next fix here should not be more doorway probing.

It should be a stronger room-completion or audit policy, especially for rooms that:
- are already known bridges in the map
- still sit between the agent and unseen rooms
- have only been explored around already-known doors

The missing mechanism is something like:
- "unknown-door search" inside a provisionally complete room
- second-pass audit over under-covered vantage bins
- deprioritize re-consuming already-known door anchors when unseen rooms still remain

In short:

`room completion -> audit / hidden-door search`

is still too weak.

## 4. Direct Comparison

`seed=13`
- candidate exists
- right room is eventually selected
- topology remains too sparse because the candidate is never resolved
- failure is local anchor reacquire / probe

`seed=42`
- candidate never exists
- topology that does exist is coherent
- the hidden door is never discovered in the relevant room
- failure is room-local completion / audit

This is the key conclusion:

**These two seeds should not be "fixed together" with one patch.**

They belong to different next-stage mechanisms.

## 5. Development Implications

Recommended ordering:

1. Treat `seed=13` as the benchmark for candidate-local search policy.
2. Treat `seed=42` as the benchmark for completion/audit policy.
3. Do not mix those two fixes into a single generic hidden-frontier patch.

Why:
- `seed=13` needs better behavior after a candidate already exists
- `seed=42` needs better behavior before the candidate exists

That is a clean architectural split.

## 6. Questions Worth Asking an External Model

For `seed=13`:
- What is the minimal non-oracle policy for reacquiring an unresolved gate candidate from a weak position estimate?
- How should BeliefFlow represent failed approaches or local dead-end approaches around a candidate anchor?
- Should candidate reacquire temporarily suppress non-target resolved doors?

For `seed=42`:
- How should a room be recognized as "topologically suspiciously incomplete" even after provisional local completion?
- What is the lightest-weight audit policy that can discover hidden doors without destroying global exploration efficiency?
- How should known visible doors be deprioritized when a room still plausibly contains undiscovered structure?

## 7. Current Bottom Line

At this point the surrogate experiments have already established:

- `seed=11` was a real harness bug and is now fixed
- `seed=13` is now a focused candidate-probe problem
- `seed=42` is now a focused room-completion/audit problem

That is enough clarity to stop treating the remaining failures as one blended "large is unstable" story.
