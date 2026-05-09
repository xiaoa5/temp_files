# BeliefFlow Full Project Problem Summary for Claude 4.7

Date: 2026-04-17
Repo: `C:\project\my_data\beliefflow`
Audience: Claude 4.7 / external architectural review

## 1. Why this note exists

This is a consolidated project-level problem brief.

It is not just about one failing seed or one recent patch.
It is meant to summarize:

- what BeliefFlow is actually trying to do
- what major problem families we have already encountered
- which ones are already fixed enough
- which ones are still open
- which directions we explicitly think are too early or too risky
- what kind of advice is actually useful now

The immediate goal is to help an external model reason about:

- current open problems after the recent `seed=42` fix
- whether the remaining failures are real harness issues vs live LLM variance
- what the narrowest defensible next mechanism would be, if any

## 2. What the project is trying to do

BeliefFlow should not be thought of as a prompt-tuning repo.

It is a **spatial cognition harness** on top of Theory-of-Space:

- harness/controller owns structured state
- structured state is built incrementally from observations
- LLM is a thin parser/planner layer
- deterministic controller logic handles state maintenance, verification, and control scaffolding

High-level stack:

1. parser produces structured observation
2. controller updates belief/state
3. waypoint planner chooses low-frequency subgoal
4. harness derives `room_state` and `NavigationPlan`
5. action planner emits primitive action
6. controller applies narrow deterministic overrides where needed

The core thesis is:

- a meaningful part of ToS failure is not "reasoning weakness"
- it is "working-memory externalization and control layering weakness"

## 3. Hard runtime constraints

These constraints are intentional and should not be weakened just to improve benchmark numbers.

Allowed as runtime evidence:

- parsed observations
- current agent pose / `room_id`
- action success or failure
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

Implications:

- seeing a gate does not create a confirmed door
- seeing a gate does not create a confirmed room edge
- seeing a gate does not imply persistent structural ownership by the current room

## 4. What has already been learned and solved

### 4.1 Rule-first FSM architecture was the correct base

Early work established:

- deterministic FSM loop
- explicit Pydantic contracts
- structured `SharedState`
- rule-first lower bound for debugging

This part is not the bottleneck anymore.

### 4.2 v4 room-graph memory patch proved structured state matters

Earlier on, exposing:

- `known_uncrossed_gates`
- `gates_seen_per_room`

to the planner broke a pathological exploration loop on `large/seed=101`.

This validated that:

- non-oracle structured memory can materially improve exploration
- frontier exposure is better than crude blacklisting

This result remains important historically, but it is no longer the main frontier of the project.

### 4.3 The project moved away from "prompt optimization"

Subsequent design work showed the real direction is:

- room-state-driven harness
- split `waypoint -> navigation -> action`
- LLM as thin policy layer inside stronger control scaffolding

This shift is already captured in:

- `docs/current_architecture_status.md`
- `docs/waypoint_action_split_design_20260414.md`
- `docs/room_state_navigation_requirements_20260414.md`

### 4.4 Door semantics had to be made non-oracle

Earlier runtime logic incorrectly allowed gate perception to create structure directly.

That led to:

- false door identity
- false room-edge creation
- over-merged same-label door hypotheses
- impossible local navigation targets

The project then moved to a stricter non-oracle interpretation:

- gate sighting creates only `GateCandidate`
- confirmed topology comes only from successful crossing + actual room change

Relevant design docs:

- `docs/beliefflow_non_oracle_door_anchor_execution_plan_2026-04-15.md`
- `docs/beliefflow_non_oracle_door_anchor_redesign_2026-04-15.md`

### 4.5 `seed=42` specific control leak is now fixed enough

We recently fixed a very narrow failure family:

- fresh hidden-door candidate appears
- but old doorway probe still steals the next step
- agent leaves before following through on the fresh discovery

Fix:

- short **fresh raw candidate commitment window**
- only in topologically suspicious rooms
- can clear mismatched pending doorway probe

Evidence:

- surrogate `large/seed=42` -> `100%`
- live `llm + split large/seed=42` -> `100%`

We currently treat this as:

- **closed for design**
- **open for monitoring**

Meaning:

- do not keep designing around `seed=42`
- but keep it as a sentinel seed in future sweeps

## 5. Current code-level state

Important current controller/state concepts:

- `GateCandidate`
- `room_state`
- `NavigationPlan`
- `active_candidate_commitment_id`
- `active_candidate_commitment_room_id`
- `active_candidate_commitment_started_step`

Diagnostic instrumentation currently present:

In `GateCandidate`:

- `approach_attempts`
- `last_approach_step`

In `SharedState`:

- `room_last_fresh_discovery_step_by_room`
- `room_exit_with_local_debt_count`
- `room_exit_after_fresh_discovery_count`
- `commitment_window_opened_count`
- `commitment_window_cleared_probe_count`
- `gate_candidate_abandon_reason_by_candidate`

These are intended to help classify future live failures, not to add new policy.

## 6. Current benchmark picture

### 6.1 Surrogate

We now treat `surrogate` as:

- deterministic debugging baseline
- smoke/regression detector

not:

- performance proxy for live LLM

Reason:

- several seeds show large proxy mismatch
- example: surrogate can fail badly where live LLM succeeds

Representative post-`seed=42` surrogate snapshot:

- `100%`: `7, 11, 17, 42`
- `96%`: `3`
- weaker: `1=70%`, `2=52%`, `5=78%`, `13=52%`, `101=61%`

Aggregate:

- `4/10` success
- mean node coverage about `81%`

Interpretation:

- surrogate still has forensic value
- surrogate should not be optimized as if it were the real target

### 6.2 Live LLM

Latest important live results:

- `seed=42`: `100%` after commitment fix
- `seed=5`: `96%`
- `seed=13`: `100%` in one earlier strong run

Partial post-fix 10-seed live sweep was interrupted by ngrok quota.
Completed seeds were:

- `1 = 70%`
- `2 = 100%`
- `3 = 70%`
- `5 = 96%`
- `7 = 91%`

This means:

- we still do not have a complete post-`seed=42` live picture
- current evidence is still partially censored by infrastructure

## 7. Current failure-family hypothesis

The current evidence suggests the remaining failures are **not one single family**.

### 7.1 `seed=42`

Status:

- fixed enough
- keep as sentinel

### 7.2 `seed=1`

Current evidence:

- surrogate low
- live low
- both around `70%`

This is currently the strongest candidate for a **real deterministic harness shortcoming**.

It is the seed I would prioritize next if forced to choose one true harness target now.

### 7.3 `seed=3`

Current evidence:

- surrogate relatively strong (`96%`)
- live weaker (`70%`)
- historically some earlier live runs were stronger

This looks more like:

- mixed family
- live variance
- or live-only under-completion / follow-through failure

This is **not** a good seed to patch against yet.

### 7.4 `seed=7`

Current evidence:

- surrogate `100%`
- live `91%`

This most likely looks like:

- audit/completeness tail
- not a structural navigation collapse

### 7.5 `seed=13`

Historically this looked like:

- candidate exists
- but local reacquire/probe may be weak

However live LLM has also shown strong performance there.
So `seed=13` should only move back up in priority if future live traces clearly show:

- candidate exists
- approach attempts rise
- reacquire keeps failing

### 7.6 `seed=5`

Live LLM now gets this mostly right (`96%`).
So it no longer looks like a strong justification for new harness work.

## 8. What we explicitly do not want to do yet

We have several ideas that are probably directionally sound, but too early for the current evidence level.

These include:

- full belief-distribution control
- expected-value scoring for candidate choice
- broad exploration-vs-audit scoring framework
- heavy controller formalism
- optimizing surrogate toward live performance

Reason:

- current failures are still not cleanly separated
- candidate set completeness and local probe quality are not fully characterized
- adding a more abstract scoring layer too early would make debugging harder

In short:

the project is now in a **"do not overfit to noise"** phase.

## 9. The main methodological risk right now

The current danger is not "we are missing one more clever mechanism."

The current danger is:

- adding policy before the evidence has split the failure families cleanly

The three things that still need separation are:

1. true deterministic harness defects
2. live LLM variance
3. high-coverage but unfinished audit/completeness tails

This is why recent work has emphasized:

- narrow fixes
- more observability
- resisting premature abstraction

## 10. Current invariants that seem most useful

The controller is increasingly easier to reason about in terms of local invariants rather than global scoring theory.

Useful invariants include:

### Invariant A

Fresh discovery should not be immediately preempted by stale probe state.

This is the family already addressed by the `seed=42` commitment fix.

### Invariant B

A room should not be exited too quickly after fresh local discovery while local debt still exists.

This looks like the most plausible next family for completeness-tail failures.

### Invariant C

When the agent is already back near a candidate anchor, repeated failure to reacquire should become explicit in the trace.

This is why `approach_attempts` instrumentation was added.

## 11. What kind of next mechanism would be acceptable

If we are forced to add one more deterministic mechanism before full reruns clarify the picture, the narrowest defensible candidate is:

**bounded local audit exit guard**

Intended shape:

- only after recent fresh discovery in current room
- only while some local debt remains
- only for a short bounded budget
- only suppresses premature room exit
- does not change global scoring framework

This is much narrower than:

- global candidate reprioritization
- global exploration-vs-audit scorer
- full probabilistic control

But even this mechanism should ideally wait for stronger repeated live evidence.

## 12. What experiment discipline matters now

The next useful progress is more likely to come from better experiment protocol than from a bigger controller.

Recommended discipline:

1. keep `seed=42` as sentinel
2. prioritize high-information live seeds first
3. avoid fixed run order that gets censored by quota
4. rerun non-100% seeds before designing new policy
5. inspect the **first irreversible mistake**, not only final coverage

Suggested high-information seed priority:

- `42`
- `1`
- `7`
- `3`
- `13`

Then expand outward.

## 13. What advice would actually be useful from Claude 4.7

The most useful feedback now is not:

- "here is a better grand unified controller"

The useful feedback is:

### A. Failure-family classification

Given the current evidence, do you agree with:

- `42` fixed enough
- `1` as strongest harness target
- `7` as audit/completeness tail
- `3` as ambiguity/variance bucket
- `13` as conditional candidate-reacquire family only if future traces light it up

### B. Narrow next mechanism choice

If one more deterministic mechanism is justified now, what is the narrowest one?

Current candidate answer:

- bounded local audit exit guard

Is there a better one that is still equally local and low-risk?

### C. Observability adequacy

Are the current diagnostic signals enough, or is there one more cheap trace field that would significantly improve family classification?

Current observability fields include:

- `approach_attempts`
- `last_approach_step`
- `room_exit_with_local_debt_count`
- `room_exit_after_fresh_discovery_count`
- `commitment_window_opened_count`
- `commitment_window_cleared_probe_count`
- `gate_candidate_abandon_reason_by_candidate`

### D. Live protocol design

What is the most statistically disciplined but still affordable rerun protocol under unstable tunnel quota?

Especially:

- how many reruns per seed are enough
- whether to prioritize all seeds once vs failed seeds twice
- what summary metric is most trustworthy

### E. Anti-overfitting guardrail

What rule should we use to decide that a seed is "too ambiguous to patch against"?

## 14. Related docs already in this repo

These are the most relevant existing notes:

- `docs/current_architecture_status.md`
- `docs/beliefflow_problem_brief_for_claude_2026-04-15.md`
- `docs/non_oracle_large_failure_analysis_20260415.md`
- `docs/post_seed42_commitment_status_for_claude_2026-04-15.md`
- `docs/candidate_reacquire_instrumentation_status_2026-04-15.md`
- `docs/post_seed42_open_problems_for_gpt54pro_2026-04-16.md`
- `docs/belief_as_probability_expected_value_note_2026-04-15.md`
- `docs/belief_distribution_committed_hypothesis_design_2026-04-15.md`

## 15. Bottom line

BeliefFlow is no longer mainly blocked by:

- basic room graph construction
- crude door semantics
- or the specific `seed=42` candidate-preemption bug

It is now blocked by something narrower and more subtle:

- separating true harness defects from LLM noise
- distinguishing structural failure from completeness tail
- adding only the smallest local mechanism that repeated evidence actually justifies

The current best guess is:

- `seed=1` is the next real harness target
- `seed=7` is likely audit/completeness tail
- `seed=3` should not yet drive a patch
- `seed=42` should remain only a sentinel

So the project is at a point where:

- **experimental discipline matters more than controller cleverness**

