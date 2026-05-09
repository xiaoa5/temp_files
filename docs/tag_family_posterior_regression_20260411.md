# Tag-Family Posterior Regression Note

Date: 2026-04-11  
Branch: `planner-prompt-optimization`

## Purpose

This note summarizes a failed upgrade attempt on top of the current
`plan-belief` system.

The goal of that attempt was reasonable:

- make the planner more Bayesian
- stop repeated failed planning hypotheses
- use recent plan outcomes to suppress bad strategies

However, the implementation regressed performance.

This document explains:

- what was changed
- why it regressed
- what the current stable point is
- what kind of Bayesian upgrade should happen next instead

## Stable Baseline Before the Failed Change

The stable branch state before the failed change already included:

- planner `reasoning` captured and fed back through `recent_plan_record_lines`
- `gates_on_cooldown` separated from `known_uncrossed_gates`
- `new_room` scoring partially corrected for ToS gate-cell delay
- principles / skills prompt structure

This version was not perfect, but it was stable enough to produce:

- `large/101 = 96%`

Benchmark:

- `benchmarks/phase2_20260411_230433.md`

The remaining problem at that stage was:

- not catastrophic failure
- but inefficient endgame / incomplete cleanup
- especially on `large/101`

## Failed Upgrade Attempt

The attempted upgrade added controller-side memory at the `expected_tag` level:

- per-tag posterior confidence
- per-tag fail streak

Conceptually:

- `new_room`
- `new_object`
- `backtrack`
- `rotate_scan`

were each treated as a hypothesis family with their own rolling confidence.

These values were then exposed through `strategy_summary`, so the planner could
see things like:

- `new_room post=0.49 streak=2`
- `new_object post=0.03 streak=10`

The intention was:

- if a tag family keeps failing, the planner should stop trusting it

## Observed Regression

After adding `tag_confidence` and `tag_fail_streak`, `large/101` regressed badly:

- result: `74%`

Benchmark:

- `benchmarks/phase2_20260411_231727.md`

Trace:

- `traces/episode_20260411_230731_bench_llm_large_seed101.jsonl`

This was not noise.

After reverting the tag-family posterior logic while keeping the other recent
improvements, the same seed recovered back to:

- `96%`

Benchmark:

- `benchmarks/phase2_20260411_233033.md`

So the regression was caused by the new tag-family posterior mechanism itself.

## Why It Regressed

### 1. Tags are too coarse to act as Bayesian hypothesis units

`new_room` is not a single hypothesis.

It can mean very different things:

- this specific gate probably leads to an unvisited room
- this current doorway context is still promising
- this step is part of a multi-step room-entry attempt

The failed implementation punished the entire `new_room` family, not the
specific planning hypothesis that had actually failed.

That was too aggressive.

### 2. `new_room` is not a one-step proposition in ToS

In ToS, `JumpTo(gate)` often lands on a shared gate cell first.
The actual `room_changed` signal may happen one step later.

Even after narrowing the partial credit to the current pending gate attempt,
the tag-family posterior still treated `new_room` as something that should
quickly lose support after repeated misses.

This is structurally wrong.

`new_room` often requires:

- a doorway approach
- one or more local follow-up actions
- delayed room transition evidence

So it should not be punished like a simple one-step failed classifier.

### 3. `new_object` is also not a clean family-level hypothesis

`new_object` includes many distinct exploration situations:

- local rotate scan
- room-corner probing
- long jump to a new vantage
- blind-spot completion

Those situations do not share the same failure semantics.

Punishing all `new_object` actions because several recent ones failed causes
the planner to suppress too much of the useful search space.

### 4. The planner became over-regularized

In the bad run, the planner quickly learned:

- `new_room` is failing
- `new_object` is failing
- `rotate_scan` is failing

Once all major tags were treated as low-posterior, the planner no longer had
a healthy way to express exploration intent.

That is why the run collapsed from a difficult-but-recoverable `96%` state
down to a much worse `74%` state.

## Key Lesson

The failed upgrade shows that:

- Bayesian-style update is still the right direction
- but the unit of update cannot be the coarse `expected_tag`

The `expected_tag` values are too broad.

They are useful as:

- compact bookkeeping
- lightweight scoring hints
- trace summaries

They are **not** rich enough to serve as the true posterior unit.

## Current Stable Point

The current stable point should remain:

- keep planner `reasoning`
- keep `recent_plan_record_lines`
- keep `gates_on_cooldown`
- keep narrowed gate-delay partial credit for `new_room`
- do **not** add tag-family posterior confidence or fail streak logic

This is the version that recovered `large/101` back to `96%`.

## What a Better Bayesian Upgrade Should Look Like

The next upgrade should operate at the level of a concrete planning hypothesis,
not a tag family.

Examples of better hypothesis units:

- "this specific gate path will likely enter an unseen room"
- "this current room corner likely hides the remaining missing object"
- "this local rotate sequence is still increasing viewpoint quality"
- "this backtrack route is likely to reconnect to a useful frontier"

That means the posterior memory should attach to something closer to:

- action + target + local context
- expected evidence + actual evidence
- possibly room-conditioned or gate-conditioned hypotheses

In short:

- bad unit: `new_room`
- better unit: `JumpTo(red door)` from room 2 while room 3 is still unseen

## Recommended Next Discussion Direction

The next design discussion should focus on:

1. What is the right hypothesis unit?
2. What evidence should confirm or weaken that hypothesis?
3. How long should the hypothesis stay alive?
4. How should that posterior be exposed back to the planner?

The discussion should **not** continue by tuning:

- tag-family thresholds
- tag-family streak lengths
- stronger penalties on `new_room` / `new_object`

That path has already been falsified by experiment.

## One-Sentence Summary

The failed experiment showed that `expected_tag` is too coarse to be the unit
of Bayesian posterior update; using family-level confidence and streak penalties
over-regularizes the planner and causes real regressions, so future
`BeliefFlow` work should move toward hypothesis-level, not tag-level, belief
updates.
