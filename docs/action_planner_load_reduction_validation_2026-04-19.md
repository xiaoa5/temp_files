# Action Planner Load Reduction Validation (2026-04-19)

## Scope

This note records the `gemma4-31b` investigation into whether BeliefFlow's
high-frequency `action planner` is overloaded, and which prompt reductions are
safe to keep.

This document is deliberately narrow:
- only `split` planner mode
- only `llm` agents
- only non-cheating changes (no example stuffing into prompts)
- only prompt/input-load changes, not new control policies


## Current Stable Reductions

These two reductions are now treated as the stable baseline:

1. **FOV-only `observed_objects` for action planner**
   - Keep only currently visible objects in `ActionPlannerInput.observed_objects`
   - Do not resend all historically observed objects every step
   - Implemented in:
     - [C:\project\my_data\beliefflow\src\beliefflow\fsm\controller.py](C:\project\my_data\beliefflow\src\beliefflow\fsm\controller.py)

2. **Remove `runtime_outputs` from action planner input**
   - Keep runtime feedback for low-frequency waypoint planning
   - Do not resend raw previous-step feedback to the high-frequency action planner
   - Implemented in:
     - [C:\project\my_data\beliefflow\src\beliefflow\fsm\controller.py](C:\project\my_data\beliefflow\src\beliefflow\fsm\controller.py)

These are retained because they reduce load without obvious performance harm.


## Prompt Profiling

Added diagnostic script:
- [C:\project\my_data\beliefflow\scripts\profile_prompt_load.py](C:\project\my_data\beliefflow\scripts\profile_prompt_load.py)

Purpose:
- monkeypatch prompt builders
- record per-call user-message length
- attribute prompt size to sections such as:
  - `navigation_plan`
  - `navigation_status`
  - `door_catalog`
  - `belief_diff`
  - `runtime_outputs`
  - `observed_objects`

### Main profiling conclusion

`observed_objects` is **not** the dominant action-planner burden.

In real `large` episodes, the largest action-planner sections were repeatedly:
- `navigation_status`
- `navigation_plan`
- `door_catalog`
- `belief_diff`
- previously also `runtime_outputs`

So the overload hypothesis was only partially correct:
- historical observed objects were a bug/noise source
- but they were **not** the main prompt-weight source


## Experiments

### Kept

#### A. FOV-only `observed_objects`

Status: **kept**

Result:
- reduced prompt/cost
- did not produce a clear stable coverage gain
- still worth keeping because it removes obviously irrelevant history

#### B. Remove action-side `runtime_outputs`

Status: **kept**

Result:
- reduced high-frequency prompt size
- did not obviously damage the strongest `gemma4-31b` runs
- cleaner ownership boundary: raw previous runtime feedback stays with waypoint/harness


### Reverted

#### C. Remove `door_catalog_lines` from action planner

Status: **reverted**

Result:
- prompt got lighter
- behavior degraded materially
- `door_catalog` is not just noise; it appears to support local follow-through

Observed failure shape:
- success rates fell on representative `large` seeds
- total token count rose again because episodes dragged longer


#### D. Compact `navigation_plan` / `status_summary` / `belief_diff`

Status: **reverted**

Result:
- prompt got much lighter
- but behavior degraded, especially on seeds that require stable long-horizon follow-through

Most important sub-finding:
- truncating `belief_diff` was harmful
- `seed=13` recovered as soon as full `belief_diff_narrative` was restored


## Gemma Validation

Backbone:
- `gemma4-31b`
- through the current tunnel-backed local vLLM endpoint

### Reference 5-seed run on stable reduced-load line

Command:

```bash
conda run -n py311 python scripts/measure_backbone_usage.py \
  --backbone gemma4-31b --planner-mode split --agents llm \
  --preset large --seeds 42 1 7 3 13 --quiet
```

Observed run:
- `42`: `100%`
- `1`: `100%`
- `7`: `100%`
- `3`: `91%`
- `13`: `100%`

Totals:
- calls: `497`
- prompt tokens: `485,672`
- completion tokens: `42,158`
- total tokens: `527,830`

Interpretation:
- this is the best observed behavior on the current reduced-load line
- but not the only observed behavior; live variance still exists


### Additional 5-seed batch

Command:

```bash
conda run -n py311 python scripts/measure_backbone_usage.py \
  --backbone gemma4-31b --planner-mode split --agents llm \
  --preset large --seeds 2 5 11 17 101 --quiet
```

Observed run:
- `2`: `100%`
- `5`: `78%`
- `11`: `83%`
- `17`: `100%`
- `101`: `100%`

Totals:
- calls: `539`
- prompt tokens: `534,394`
- completion tokens: `45,983`
- total tokens: `580,377`

Interpretation:
- `2 / 17 / 101` look strong on the current line
- `5 / 11` remain incompletely solved


### Sentinel rerun note

A later sentinel rerun on `42 / 13` produced:
- `42`: `91%`
- `13`: `100%`

This confirms that run-to-run variance remains real even on Gemma.

Implication:
- do not overfit to one sweep
- use repeated live runs before introducing new control mechanisms


## Current Interpretation

### What we learned

1. `action planner` **was overloaded**
   - but not mainly because of historical `observed_objects`
   - the heavier burdens are the structured navigation/control text blocks

2. Some apparent prompt "noise" is actually functional
   - `door_catalog`
   - full `belief_diff_narrative`

3. There is a real boundary between:
   - **safe prompt reduction**
   - **semantic amputation**

### Safe boundary so far

Safe:
- FOV-only observed objects
- no action-side runtime feedback

Unsafe:
- deleting action-side door catalog
- compressing navigation/control semantics too aggressively
- truncating belief diff into only a short summary


## Recommended Next Step

Do **not** continue blind prompt shaving.

The next improvements should come from one of these directions instead:

1. **Harness-side stronger control context**
   - not by deleting semantic fields
   - but by compiling clearer, better-factored local constraints

2. **More disciplined live evaluation**
   - repeated runs on ambiguous seeds
   - especially `5`, `11`, and other remaining tails

3. **Failure-family-first changes**
   - only after repeated evidence
   - avoid adding broad new mechanisms from single-run regressions


## Files touched in this investigation

- [C:\project\my_data\beliefflow\src\beliefflow\fsm\controller.py](C:\project\my_data\beliefflow\src\beliefflow\fsm\controller.py)
- [C:\project\my_data\beliefflow\src\beliefflow\agents\action_planner_agent.py](C:\project\my_data\beliefflow\src\beliefflow\agents\action_planner_agent.py)
- [C:\project\my_data\beliefflow\scripts\profile_prompt_load.py](C:\project\my_data\beliefflow\scripts\profile_prompt_load.py)
- [C:\project\my_data\beliefflow\scripts\measure_backbone_usage.py](C:\project\my_data\beliefflow\scripts\measure_backbone_usage.py)
- [C:\project\my_data\beliefflow\tests\test_controller_navigation_scaffolding.py](C:\project\my_data\beliefflow\tests\test_controller_navigation_scaffolding.py)
- [C:\project\my_data\beliefflow\tests\test_split_planner_agents_offline.py](C:\project\my_data\beliefflow\tests\test_split_planner_agents_offline.py)
