# BeliefFlow Bayesian Issue Note

Date: 2026-04-11  
Branch: `planner-prompt-optimization`

## Purpose

This note reframes the current planner problem at the correct level.

The immediate symptom is that some benchmark runs still fall into repeated action motifs or low-value local loops.

The deeper issue is that the current system is not yet truly `BeliefFlow` in the Bayesian sense.

It maintains object belief, room-graph belief, and some strategy summaries, but it does **not** yet maintain an explicit belief over the **expected consequence of the current plan**.

That is the missing layer.

## Short Version

If the system is called `BeliefFlow`, the thing that should flow is not only:

- object position belief
- gate / room frontier belief
- loop / stagnation summaries

It should also be:

- belief about **why the current action was chosen**
- belief about **what evidence that action is expected to produce**
- posterior confidence in that planning hypothesis after execution

Right now, when the planner loops, it is not because it "expects to loop".

It loops because the planner can output actions without being forced to make a sufficiently explicit, falsifiable prediction about what the action is supposed to achieve.

## Current State

The current branch already contains several useful pieces:

- structured planner input signals
- `strategy_mode` and `strategy_summary`
- `expected_tag` on planner output
- plan scoring after execution
- loop and stagnation signals
- frontier and room-progress signals

This is directionally correct, but still not enough.

The current `expected_tag` system is too coarse. It behaves more like heuristic bookkeeping than a real hypothesis-update loop.

Example:

- `expected_tag = new_room`
- action = `JumpTo(red door)`
- actual result = no room change

This lowers a score, but it still does not represent a properly updated belief such as:

- "the hypothesis that this door leads to new room progress is now weaker"
- "the hypothesis that repeating this local motif is useful is now unlikely"
- "the planner should shift probability mass to an alternative exploration explanation"

## Why This Matters

The planner is currently being improved through:

- better principles
- better skills
- better frontier semantics
- better retry suppression

Those are useful.

But they are still largely prompt-level and controller-level guidance.

They do not yet turn the planner into an agent that explicitly proposes and updates planning hypotheses.

That is why certain failures still look like:

- repeated gate bouncing
- repeated local completion without new information
- repeated room-local scans after the expected gain has already collapsed

The problem is not that the planner explicitly wants to loop.

The problem is that the planner is allowed to continue acting without a strong enough representation of:

- what it expected
- whether that expectation was supported
- how much confidence should remain in the current local strategy

## Evidence From Recent Runs

### Medium seed 13

Recent run:

- `benchmarks/phase2_20260411_214008.md`
- result: `14 steps / 100% / coverage`

This run shows that the recent gate/frontier semantic fixes can work.

### Large seed 101

Recent run:

- `benchmarks/phase2_20260411_215002.md`
- result: `50 steps / 70% / budget`

Trace:

- `traces/episode_20260411_214011_bench_llm_large_seed101.jsonl`

Important observations:

- later in the episode, `known_uncrossed_gates` is often empty
- `gates_on_cooldown` is not the dominant failure source
- the planner still falls into a repeating motif across rooms 1, 2, and 4
- room 3 is never reached in this bad run

This means the latest failure is no longer mainly a frontier bookkeeping bug.

It is a planner-level failure to update belief about the usefulness of the current exploration hypothesis.

By contrast, an earlier successful run:

- `traces/episode_20260411_192739_bench_llm_large_seed101.jsonl`

did eventually reach room 3 and complete coverage.

So the current problem is not lack of representational power in the environment or parser.

It is failure to stabilize plan-level belief update.

## The Core Conceptual Gap

Current system:

- action
- coarse expected tag
- execution
- heuristic score
- strategy summary

Needed system:

- action hypothesis
- expected evidence
- actual evidence
- posterior update
- revised strategy confidence

In other words, the planner should not merely say:

- "I choose `JumpTo(red door)` with tag `new_room`"

It should say something closer to:

- "I choose `JumpTo(red door)` because I believe this action will most likely produce room transition or reveal a new frontier"

And after execution, the system should update a belief like:

- room-transition hypothesis for this local doorway context: weakened
- repeated reuse of this motif: lower posterior confidence
- local completion hypothesis: stronger or weaker depending on actual evidence

That is much closer to Bayesian planning.

## Practical Reformulation

The plan-level state should become explicitly falsifiable.

Minimal conceptual structure:

### 1. Action hypothesis

Examples:

- `enter_new_room`
- `reveal_new_frontier`
- `complete_local_scan`
- `probe_blind_spot`
- `recover_from_stagnation`

### 2. Expected evidence

Examples:

- room id change
- at least one new object
- new gate discovery
- changed visible set
- increased coverage

### 3. Actual evidence

Already mostly available from the controller:

- `room_changed`
- `new_objects`
- `coverage_delta`
- `available_jump_targets`
- `loop_detected`
- `belief_diff_narrative`

### 4. Posterior update

Instead of only lowering a generic score, update confidence in the active plan hypothesis.

For example:

- if `enter_new_room` repeatedly predicts room change and fails, that hypothesis should rapidly lose support
- if `complete_local_scan` keeps producing new visible structure, it should retain support
- if a local motif produces no new evidence for multiple steps, its posterior should collapse

## Why This Is Better Than More Prompt Tweaks

Prompt work is still useful, but the current bottleneck is deeper than wording.

The planner needs stronger internal pressure to avoid actions whose claimed purpose keeps being falsified.

Without that, any prompt can still regress:

- too abstract -> the planner wanders
- too procedural -> the planner overfits local rule patterns
- too frontier-heavy -> the planner overcommits to doors
- too skill-heavy -> the planner repeats local motifs

The Bayesian framing gives a more principled control signal:

- not "this action type is discouraged"
- but "the hypothesis motivating this action has lost posterior support"

## Recommended Next Direction

Do **not** continue only with prompt-level principle/skill tuning.

Instead, promote the existing plan-belief mechanism into a more explicit hypothesis-testing loop.

Concretely:

1. Replace or extend coarse `expected_tag` with a more explicit action-hypothesis field.
2. Define structured expected evidence per step.
3. Compute posterior-style confidence updates from actual execution evidence.
4. Feed the planner not only `strategy_mode`, but also which planning hypotheses have recently failed.
5. Use prompt principles and skills only as interpretation layers on top of that stronger belief state.

## One-Sentence Summary

The current planner can describe skills and principles, but it still does not maintain a sufficiently explicit posterior belief over whether its own plan hypothesis is being confirmed or falsified; that is the real gap between the current system and a genuine `BeliefFlow` / Bayesian planning system.
