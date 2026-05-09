# BeliefFlow Post-`seed=42` Open Problems for GPT-5.4 Pro

Date: 2026-04-16
Repo: `C:\project\my_data\beliefflow`
Audience: GPT-5.4 Pro / external architectural review

## 1. Why this note exists

We recently fixed a concrete harness failure family centered on `large/seed=42`.

The fix was:

- a narrow **fresh raw candidate commitment window**
- scoped to topologically suspicious rooms
- designed to stop a fresh hidden-door candidate from immediately losing control to an old doorway probe

This fix now appears to work on both surrogate and live LLM runs.

So the question is no longer:

- "how do we fix `seed=42`?"

The question is now:

- **what remains after `seed=42` is fixed?**
- **which remaining issues are real harness targets vs LLM variance?**
- **what is the narrowest next mechanism, if any, that is still worth adding?**

## 2. Current code state

Recent controller-side additions:

### A. `seed=42` fix

Files:

- `src/beliefflow/core/state.py`
- `src/beliefflow/fsm/controller.py`
- `tests/test_controller_navigation_scaffolding.py`

Mechanism:

- `active_candidate_commitment_id`
- `active_candidate_commitment_room_id`
- `active_candidate_commitment_started_step`

Behavior:

- if a **fresh unresolved raw gate candidate** appears inside a **topologically suspicious room**
- the harness opens a short commitment window
- during that window, hidden-frontier targeting is pinned to that fresh candidate
- and a mismatched pending doorway probe can be cleared

### B. New instrumentation

Files:

- `src/beliefflow/core/state.py`
- `src/beliefflow/fsm/controller.py`
- `tests/test_controller_navigation_scaffolding.py`

New `GateCandidate` fields:

- `approach_attempts`
- `last_approach_step`

New observability fields in `SharedState`:

- `room_last_fresh_discovery_step_by_room`
- `room_exit_with_local_debt_count`
- `room_exit_after_fresh_discovery_count`
- `commitment_window_opened_count`
- `commitment_window_cleared_probe_count`
- `gate_candidate_abandon_reason_by_candidate`

Semantics:

- purely diagnostic
- no ranking or control-flow change
- increments only when the agent is already near the remembered candidate anchor
- and still fails to reacquire the candidate on that step

This is intended to help diagnose future post-fix live traces, especially old `seed=13`-style candidate reacquire cases.

These counters are also intended to make it easier to classify:

- whether a failure exited a room while local debt remained
- whether the recent `seed=42` patch actually triggered during a run
- and whether a candidate was abandoned because of expiry / room change / resolution

## 3. Current regression status

Local tests:

- `65 passed`

Relevant docs:

- `docs/post_seed42_commitment_status_for_claude_2026-04-15.md`
- `docs/candidate_reacquire_instrumentation_status_2026-04-15.md`

## 4. Evidence that `seed=42` is no longer the main blocker

### Surrogate confirmation

`large/seed=42` after the commitment fix:

- `100%`
- `43 steps`

Benchmarks:

- `benchmarks/phase2_20260415_211639.md`
- `benchmarks/phase2_20260415_224338.md`

### Live LLM confirmation

`large/seed=42` with `llm + split + gemma4-31b` after the same fix:

- `100%`
- `33 steps`

Benchmark:

- `benchmarks/phase2_20260415_213204.md`

### Before this fix

The same seed previously failed live:

- `78%`

Benchmark:

- `benchmarks/phase2_20260415_203444.md`

### Conclusion

The specific failure:

- fresh hidden-door candidate appears
- but an old doorway probe still steals the next step

appears genuinely addressed.

I currently consider this family **fixed enough**.

## 5. Current surrogate baseline

After all current patches and instrumentation:

Benchmark:

- `benchmarks/phase2_20260415_224951.md`

Seed set:

- `1, 2, 3, 5, 7, 11, 13, 17, 42, 101`

Results:

- `100%`: `7, 11, 17, 42`
- `96%`: `3`
- low: `1=70%`, `2=52%`, `5=78%`, `13=52%`, `101=61%`

Aggregate:

- `4/10` success
- mean node coverage `81%`

Interpretation:

- surrogate is still useful as a **deterministic debugging baseline**
- but it is no longer a good performance proxy for live LLM

We now treat surrogate mainly as:

- smoke test
- harness regression detector

not:

- model-quality stand-in

## 6. Current live LLM baseline

We attempted a full live 10-seed `large` sweep with:

- `llm + split + gemma4-31b`

Benchmark:

- `benchmarks/phase2_20260415_222837.md`

But the ngrok endpoint hit monthly request quota (`ERR_NGROK_727`) mid-run.

### Completed seeds

- `seed=1`: `70%`
- `seed=2`: `100%`
- `seed=3`: `70%`
- `seed=5`: `96%`
- `seed=7`: `91%`

### Unfinished due infrastructure quota

- `11, 13, 17, 42, 101`

So we still do **not** have a complete post-`seed=42` live 10-seed picture.

## 7. What I think the real open problems are

I no longer think the project's main open problem is:

- door semantics
- hidden candidate follow-through in suspicious bridge rooms

That specific class was important, but the new evidence says it is not the main blocker anymore.

The current open problems look more like this:

### A. Live failures whose family is still ambiguous

From the partial live sweep:

- `seed=1 = 70%`
- `seed=3 = 70%`
- `seed=7 = 91%`

The main question is whether these are:

1. real deterministic harness shortcomings
2. LLM variance
3. collateral regression from the recent `seed=42` patch

Right now I do **not** think we have enough evidence to know which.

### B. Audit/completeness tails still likely exist

`seed=7 = 91%` feels like:

- under-completion
- audit/completeness tail

not a structural navigation collapse.

The same is probably true for at least part of `seed=3`, but that is not yet certain because `seed=3` also showed a much stronger earlier live result in prior experiments.

### C. Candidate reacquire is still not fully characterized

We previously thought old `seed=13` represented:

- candidate exists
- but local reacquire/probe is weak

Live LLM had historically done much better there than surrogate.

That is why we added `approach_attempts` instrumentation:

- to make the next full live rerun easier to classify

And more recently we also added room/commitment observability so the next rerun can answer:

- did the run exit a room while local debt still existed?
- did it exit shortly after a fresh discovery?
- did the commitment window actually open?
- was a stale doorway probe cleared?
- why was a candidate abandoned?

## 8. What I do **not** think is the right next move

I do **not** think the next move should be:

- belief-distribution sampling
- expected-value candidate scoring
- full hypothesis-commitment controller redesign

Why:

- `seed=42` was fixed without any of that
- current uncertainty is more about **what remains**, not lack of a higher-level formalism
- adding a bigger decision framework now would make the next debugging cycle harder, not easier

I also do **not** think we should keep pushing surrogate quality upward.

At this point surrogate is already useful enough for harness smoke checks.

## 9. The decision point

The most important strategic question is:

### Should we add another deterministic harness mechanism now, or should we wait for a clean full live rerun?

My current leaning is:

- wait for the full live rerun
- ideally run the full post-fix live 10-seed set **twice**
- then use the new `approach_attempts` instrumentation to classify failures

But I want a second opinion on whether that is the right discipline, or whether there is already a clearly justified narrow next mechanism.

## 10. Concrete questions for GPT-5.4 Pro

### Q1. Do you agree that `seed=42` should now be considered "fixed enough" and de-prioritized?

Evidence:

- surrogate `42 = 100%`
- live `42 = 100%`
- both after the new commitment-window patch

Would you consider that family closed for now?

### Q2. Given the current evidence, are `seed=1`, `seed=3`, and `seed=7` likely to be:

- LLM variance
- audit/completeness failures
- collateral regression from the recent patch
- or three different things?

We currently do not have enough repeated live runs to separate those explanations confidently.

### Q3. Is waiting for a full repeated post-fix live sweep the correct next step?

Proposed protocol:

1. rerun full `large` 10-seed set once when a fresh endpoint is available
2. ideally rerun the same 10 seeds a second time
3. classify failures using:
   - node coverage outcome
   - trace shape
   - `approach_attempts`

Is this the right move, or is there already enough evidence to justify one more narrow harness intervention before rerunning?

### Q4. If you *do* think there is already enough evidence for one more deterministic mechanism, what is the narrowest one?

The options I see are:

- stronger room audit / completeness mechanism
- anti-premature room exit after fresh discoveries
- candidate reacquire policy using the new `approach_attempts`
- something else

Constraints:

- prefer minimal mechanism
- prefer clear failure-family targeting
- avoid new large policy abstractions

### Q5. Do you agree that surrogate should now be treated as a frozen debugging baseline rather than an optimization target?

Current evidence:

- surrogate was useful for hitting the `seed=42` bug
- but surrogate and live now differ too much on several seeds to justify continued surrogate-specific optimization

Would you freeze surrogate here?

## 11. My current summary

I think the project is in a healthier state than before:

- the old `seed=42` harness blocker seems genuinely addressed
- instrumentation is now in place for future candidate-reacquire diagnosis
- no new behavior regressions have been observed in deterministic tests

So the main uncertainty is no longer "what mechanism should exist?"

It is:

- **what is actually still failing after the `seed=42` fix, and how much of that is real vs noisy?**

That is the question I want GPT-5.4 Pro to help answer.
