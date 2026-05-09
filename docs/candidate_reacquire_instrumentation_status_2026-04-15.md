# Candidate Reacquire Instrumentation Status

Date: 2026-04-15
Repo: `C:\project\my_data\beliefflow`

## What was added

We added two diagnostic-only fields to `GateCandidate`:

- `approach_attempts`
- `last_approach_step`

Files:

- `src/beliefflow/core/state.py`
- `src/beliefflow/fsm/controller.py`
- `tests/test_controller_navigation_scaffolding.py`

## Semantics

This is instrumentation only.

No planner ranking, room-state arbitration, or navigation policy was changed.

A candidate reacquire attempt is recorded only when:

1. the active navigation plan was `search_hidden_frontier`
2. it had a concrete `target_candidate_id`, `target_candidate_label`, and `target_candidate_position`
3. the agent was already close to the remembered candidate anchor
4. the step did **not** re-see the candidate in the parser output
5. the step was **not** a successful `JumpTo(target_candidate_label)`

This is intentionally conservative.

It is meant to tell us:

- "the system got to the anchor region and still failed to reacquire"

not:

- "the system spent one more step moving in that candidate's general direction"

## Why this was added

This follows the latest discussion with Claude:

- do not add another real control intervention yet
- first improve trace readability for the next full live sweep

The goal is to distinguish more quickly between:

1. candidate was never created
2. candidate was created but never really approached
3. candidate was approached repeatedly but reacquire kept failing

The new fields are especially relevant to the old `seed=13` family.

## Test status

Current local result:

- `65 passed`

Relevant tests:

- `tests/test_controller_navigation_scaffolding.py`

New test coverage includes:

- near-anchor non-reacquire increments `approach_attempts`
- successful `JumpTo(target_candidate)` does not increment it

## Behavior regression check

### Single-seed smoke

Surrogate `large/seed=42` after instrumentation:

- `100%`

Benchmark:

- `benchmarks/phase2_20260415_224338.md`

### Full surrogate 10-seed sweep

After instrumentation:

- `benchmarks/phase2_20260415_224951.md`

Current result:

- `4/10` success
- mean node coverage `81%`

This matches the earlier post-`seed=42` surrogate baseline:

- `benchmarks/phase2_20260415_213900.md`

So the instrumentation appears behavior-neutral.

## What this means

We now have:

1. the `seed=42` commitment fix in place
2. confirmation that the fix hit its intended failure family
3. lightweight candidate-reacquire instrumentation
4. no observed deterministic regression from that instrumentation

## Recommended next experiment

When a fresh live endpoint is available:

1. run full `large` 10-seed live sweep once
2. ideally run the same 10 seeds a second time
3. then inspect:
   - which seeds are consistently bad
   - for bad seeds, whether unresolved candidates show repeated `approach_attempts`

The target seed set remains:

- `1, 2, 3, 5, 7, 11, 13, 17, 42, 101`

## Current judgment

The project should not add another new controller mechanism before that live rerun.

At this moment, the most valuable new information will come from:

- post-`seed=42` live traces
- with `approach_attempts` visible

not from another surrogate-only policy patch.
