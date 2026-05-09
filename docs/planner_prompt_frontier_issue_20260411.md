# Planner Prompt / Frontier Issue Note

Date: 2026-04-11  
Branch: `planner-prompt-optimization`

## Goal

This note summarizes the current planner-prompt optimization work, the benchmark outcomes, the frontier/gate-state issue that is still unresolved, and the next design direction.

The intended long-term direction is:

- keep deterministic rules for belief/state maintenance
- make the planner feel less like a rule executor
- move toward `belief -> skill -> action`

## Current Prompt Direction

The planner prompt was recently rewritten from a numbered rule table into a 3-layer structure:

1. `Planning principles`
2. `Available skills`
3. `Hard constraints`

The desired interpretation is:

- principles = strong high-level constraints / goals
- skills = reusable local strategy patterns
- hard constraints = protocol and safety requirements

This direction appears conceptually correct. In particular, the planner is no longer framed as a literal procedural rule engine.

## What Worked

### Before the latest prompt experiments

Two important upgrades had already landed:

- `plan-belief` / `strategy_mode`
- `MoveForward()` exploration primitive
- frontier clean-up for Bug A/C

These changes produced strong large-scale results in one run:

- `small`: 100% mean node coverage
- `medium`: 96% mean node coverage
- `large`: 99% mean node coverage, 75% 100%-coverage rate

Benchmark file:

- `benchmarks/phase2_20260411_193353.md`

Notable large results from that run:

- `large/42`: `35 steps / 100% / coverage`
- `large/7`: `42 steps / 100% / coverage`
- `large/101`: `47 steps / 100% / coverage`
- `large/13`: `50 steps / 96% / budget`

So the overall framework is not broken. In fact, the current prompt architecture can support strong large-scene coverage.

## Two Different Problems That Appeared

### Problem 1: Endgame inefficiency

Observed in:

- `large/101`
- `medium/13`

Behavior:

- the planner reaches high coverage
- but the final one or two missing objects take too many steps
- this looks like a missing "cleanup / targeted completion" skill

This motivated adding an `Endgame completion` principle and a `Targeted completion` skill.

### Problem 2: Sticky frontier / gate semantics

Observed most clearly in:

- `medium/13`

Bad behavior:

- the planner repeatedly re-targets the same gate
- the gate remains in `known_uncrossed_gates`
- the planner falls into `JumpTo(gate) -> rotate -> JumpTo(gate)` loops

This is not mainly a prompt problem. It is a controller-side gate-state semantics problem.

## Important Trace Observations

### Good trace shape

When things work, the planner behaves roughly like:

- expand frontier
- enter new room / region
- do short local scan
- switch skill when stagnation appears
- eventually finish cleanup

### Bad `medium/13` trace

Trace:

- `traces/episode_20260411_200059_bench_llm_medium_seed13.jsonl`

Observed behavior:

- coverage reaches only `60%`
- `known_uncrossed_gates` keeps advertising `red door`
- planner repeatedly does:
  - `JumpTo(red door)`
  - `Rotate(180)`
  - `JumpTo(red door)`
  - `Rotate(180)`

This is a classic sticky-frontier failure.

### Bad patch outcome

A minimal patch was tried in `controller.py`:

- when a successful `JumpTo(gate)` happened without room change
- the gate was suppressed from `known_uncrossed_gates` while the agent stayed in that room

This did reduce the `medium/13` collapse from `60%` to `90%`, but it damaged `large/101` badly:

- `large/101`: dropped to `74%`

Relevant benchmark files:

- `benchmarks/phase2_20260411_202932.md`
- `benchmarks/phase2_20260411_203754.md`

Conclusion:

- the patch suppressed loops
- but it also suppressed real frontier value
- so it was too coarse

## Root Cause

The current system still conflates two different meanings:

1. **Frontier value**
   - whether a gate still represents unresolved exploration potential

2. **Immediate retry suppression**
   - whether that gate should be temporarily avoided because the planner just tried it and got stuck

These should not be represented by the same signal.

Right now the planner strongly trusts frontier-related signals. Once the prompt became more principle-driven, this trust increased. That is good when the signals are clean, but bad when the gate semantics are mixed.

So the recent failures are best explained as:

- prompt is now more belief-driven
- gate/frontier belief is still semantically overloaded
- therefore the planner is reasoning hard on partially wrong abstractions

## Why This Is Not Just a Prompt Bug

The prompt rewrite itself is not the main problem.

Evidence:

- with clean-enough frontier signals, the new prompt style achieves strong large-scene results
- the worst collapses happen when gate state becomes sticky
- a controller-side hotfix can dramatically change outcomes without changing the prompt

So the next step should not be "more prompt tweaks first".
It should be "repair gate state semantics, then re-evaluate the prompt".

## Recommended Next Design

### 1. Split gate state into separate meanings

Instead of forcing everything through `known_uncrossed_gates`, introduce separate controller-side concepts such as:

- `known_uncrossed_gates`
  - gates whose frontier value is still unresolved
- `temporarily_avoid_gates`
  - gates that should not be reselected immediately because a recent retry was unproductive

Or equivalently, maintain a small internal gate status machine with states like:

- `seen`
- `stepped_on`
- `entered_new_room`
- `recent_failed_retry`

### 2. Keep frontier semantics stable

The planner should continue to trust frontier.
Therefore frontier should mean:

- unresolved exploration opportunity

and not:

- "a gate I just bounced on"

### 3. Keep anti-loop separate from frontier

Short-horizon anti-loop suppression should be a separate planning signal, not a mutation of frontier truth.

This is consistent with the broader design goal:

- rules maintain structured belief cleanly
- planner reasons over clean belief and chooses skills

## Prompt Direction After Gate Fix

Once gate semantics are fixed, the current prompt direction still seems promising:

- principles as strong constraints
- skills as reusable planning patterns
- hard constraints as protocol/safety

The prompt should probably remain in this style rather than reverting to a procedural rule table.

## Short Summary

What is already good:

- `belief -> skill -> action` is the right planner framing
- the prompt abstraction is improving
- large-scene coverage can become very strong

What is still wrong:

- gate/frontier semantics are overloaded
- the planner can be trapped by sticky frontier signals
- the attempted hotfix was too aggressive and damaged true frontier pursuit

What should happen next:

1. repair gate-state semantics properly
2. re-run `medium/13` and `large/101`
3. only then continue prompt-level optimization

