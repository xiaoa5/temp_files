# BeliefFlow Post-`seed=42` Commitment Status for Claude

Date: 2026-04-15
Repo: `C:\project\my_data\beliefflow`
Branch/worktree: local working tree with uncommitted changes

## 1. What just changed

We added a very narrow harness-side mechanism aimed at the `large/seed=42` failure family.

Files changed:

- `src/beliefflow/core/state.py`
- `src/beliefflow/fsm/controller.py`
- `tests/test_controller_navigation_scaffolding.py`

### Mechanism

`fresh raw candidate commitment window`

- Only applies inside a **topologically suspicious room**
- Only applies to a **fresh unresolved raw gate candidate**
- Opens a short commitment window (`5` steps)
- During that window:
  - hidden-frontier target is pinned to that candidate
  - old candidate ranking should not immediately steal control
  - a mismatched pending doorway probe in the same room is cleared

This is intentionally not a full belief-sampling / expected-value controller.

It is a small anti-greedy harness patch.

## 2. Why we added it

The concrete leak we saw in live `seed=42` was:

1. the system finally sees a fresh `green door` candidate
2. but the agent is still physically near / on a previously active resolved doorway
3. the controller keeps following the old pending doorway probe
4. the agent crosses away before the fresh candidate is followed through

So the bad edge was:

`fresh candidate appears -> old doorway probe still wins next step`

The new patch tries to cut exactly that edge.

## 3. Current code-level behavior

### New state fields

In `SharedState`:

- `active_candidate_commitment_id`
- `active_candidate_commitment_room_id`
- `active_candidate_commitment_started_step`

### New controller behavior

In `FSMController`:

- detect fresh unresolved `raw` candidate in suspicious room
- open short commitment window
- prefer committed candidate in `_hidden_frontier_probe_candidate()`
- force `search_hidden_frontier` while commitment is active
- clear mismatched pending doorway probe when fresh committed candidate appears
- existing hidden-frontier guardrails still apply

## 4. Regression status

Current local test result:

- `63 passed`

Relevant test file:

- `tests/test_controller_navigation_scaffolding.py`

New targeted tests cover:

- commitment opens in suspicious room
- commitment overrides default candidate ranking briefly
- commitment expires cleanly
- commitment clears mismatched pending doorway probe

## 5. Surrogate results after this patch

### Targeted confirmation

`large/seed=42` with surrogate is now:

- `100% node coverage`
- `43 steps`

Benchmark:

- `benchmarks/phase2_20260415_211639.md`

Collateral check:

- `large/seed=5`: still `78%`
- `large/seed=13`: still `52%`

Benchmark:

- `benchmarks/phase2_20260415_211650.md`

Interpretation:

- the patch is narrow
- it appears to hit the `42` failure family specifically
- it does not meaningfully change `5` or `13`

### Full surrogate 10-seed snapshot

Current `surrogate + split + large` over seeds

- `1, 2, 3, 5, 7, 11, 13, 17, 42, 101`

Results:

- `100%`: `7, 11, 17, 42`
- `96%`: `3`
- weaker: `1=70%`, `2=52%`, `5=78%`, `13=52%`, `101=61%`

Aggregate:

- `4/10` success
- mean node coverage `81%`

Benchmark:

- `benchmarks/phase2_20260415_213900.md`

Interpretation:

- surrogate remains a **debugging baseline**, not a performance proxy for live LLM
- but it still helps test whether a harness patch is hitting the intended failure family

## 6. Live LLM results after this patch

### Confirmed post-patch success

`large/seed=42` with live `llm + split + gemma4-31b`:

- `100% node coverage`
- `33 steps`

Benchmark:

- `benchmarks/phase2_20260415_213204.md`

This matters because the previous live result for the same seed was:

- `78%`

Previous benchmark:

- `benchmarks/phase2_20260415_203444.md`

So this patch appears to fix the concrete live `seed=42` issue, not just surrogate behavior.

### Partial 10-seed live run

We attempted `large` live LLM over:

- `1, 2, 3, 5, 7, 11, 13, 17, 42, 101`

But the ngrok endpoint hit monthly HTTP request quota mid-run.

Completed seeds:

- `1 = 70%`
- `2 = 100%`
- `3 = 70%`
- `5 = 96%`
- `7 = 91%`

Failed due infrastructure quota:

- `11, 13, 17, 42, 101`

Benchmark:

- `benchmarks/phase2_20260415_222837.md`

The error was:

- `ERR_NGROK_727`
- account monthly HTTP requests limit reached

## 7. What now seems solved vs not solved

### Likely solved enough for now

#### A. `seed=42` family

This no longer looks like the main blocker.

Current evidence:

- surrogate `42` now `100%`
- live LLM `42` now `100%`

So the specific issue

- "fresh hidden-door candidate appears but old doorway probe immediately steals control"

seems substantially fixed.

### No longer first-priority harness blockers

#### B. `seed=13` family

Earlier live evidence already suggested LLM can compensate a lot here.

Before quota exhaustion we had:

- `large/seed=13` live = `100%`

from:

- `benchmarks/phase2_20260415_203444.md`

So `13` still looks more like:

- local candidate reacquire / probe execution
- something LLM is better at than surrogate

#### C. `seed=5` family

Live result still looks much better than surrogate:

- surrogate `5 = 78%`
- live `5 = 96%`

So `5` seems increasingly like:

- partially LLM-solvable local ranking / room-completion behavior
- not the best next harness target

## 8. What remains unclear

The current unresolved question is no longer `seed=42`.

The more useful open question now is:

### What are the remaining live failure families in `large` after the `seed=42` fix?

From the partial live run, the non-success seeds we still saw were:

- `seed=1 = 70%`
- `seed=3 = 70%`
- `seed=7 = 91%`

These are more interesting now than `42`.

But we do not yet have a complete post-patch live 10-seed picture because of endpoint quota.

## 9. My current diagnosis

### Strong claim

The system is now in a different stage than before.

Before:

- biggest blocker was structural harness error around hidden candidate follow-through

Now:

- that specific blocker appears fixed
- remaining failures are more heterogeneous

### Working hypothesis

The next unresolved issues are probably a mix of:

1. room-local completion / audit budget allocation
2. local probe/reacquire cases where surrogate is weak but LLM is okay
3. some seeds where even live LLM still under-explores or exits too early

### Important implication

I do **not** think the next move should be:

- full belief distribution sampling
- full expected-value candidate scoring

That still feels too early.

The current codebase still benefits more from:

- deterministic harness fixes when they clearly target a concrete leak
- otherwise, using live LLM to decide whether a remaining issue is actually worth harness complexity

## 10. Questions for Claude

Here are the concrete questions I would like help with.

### Q1. Given the current evidence, should we treat `seed=42` as "fixed enough" and stop optimizing that family?

The post-patch evidence is:

- surrogate `42 = 100%`
- live `42 = 100%`

Is that enough to declare success for this harness mechanism?

### Q2. For the remaining live failures (`seed=1`, `seed=3`, `seed=7` in the partial run), what is the most likely failure family?

Do they look more like:

- room-completion / audit insufficiency
- local probe / candidate reacquire
- LLM variance
- or something else?

### Q3. Should surrogate continue to be improved as a debugging baseline, or has it reached the point of diminishing returns?

Current evidence:

- surrogate helped us find and validate the `42` fix
- but surrogate remains much weaker than live LLM on several seeds

So should we:

- keep investing in surrogate improvements
- or freeze it as "good enough for harness debugging"

### Q4. Is there a principled next harness target now, or should we pause harness work until we can rerun the full live 10-seed set?

In other words:

- do we already have enough evidence to pick the next deterministic mechanism
- or is the right move to wait for a fresh endpoint and finish the post-patch live sweep first

### Q5. If we do choose one more deterministic harness direction, what is the narrowest next candidate?

Possible options:

- stronger room audit / completeness policy
- limited candidate reacquire failure tracking
- anti-premature room exit
- something else

The goal is:

- minimal mechanism
- clearly target one failure family
- avoid adding large policy complexity

## 11. Bottom line

The important update is:

- the `seed=42` harness issue that looked structurally important now appears genuinely improved
- both surrogate and live LLM support that claim

So the project should probably stop treating `42` as the main open blocker.

The next decision is about **what remains after `42` is fixed**, not how to keep polishing `42`.
