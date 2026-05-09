# BeliefFlow LLM Task Decomposition and Memory Questions for Claude

Date: 2026-04-17
Repo: `C:\project\my_data\beliefflow`
Audience: Claude / external architectural discussion

## 1. Why this note exists

We have a new suspicion:

> the remaining failures may not only be about controller policy or model quality;
> the per-call LLM task itself may still be too heavy, especially for smaller models.

This note focuses on one narrow question:

- are we giving the LLM too much to do per call?
- if yes, which LLM role is overloaded?
- if we split responsibilities further, how do we preserve the implicit correlations
  that previously lived inside one single LLM call?
- what kind of harness-owned memory is required so that decomposed agents do not
  lose continuity?

This is not a note about door semantics or `seed=42` only.
It is specifically about:

- LLM task load
- task decomposition
- inter-agent communication
- episodic memory / continuity

## 2. Current hypothesis

Current best guess:

- `parser` is probably not the bottleneck
- `revision` is probably not the bottleneck
- `waypoint planner` is somewhat heavy but still acceptable because it is low-frequency
- **`action planner` is the most overloaded LLM role**

And the key architectural tension is:

- if we keep things bundled, one LLM call can use implicit internal associations
- if we decompose into more agents, those associations are lost unless they become
  explicit structured state

So the problem is not just:

- "should we split more?"

It is:

- **what information should stay implicit in one call, and what must be made explicit
  in harness-owned memory if calls are decomposed?**

## 3. Current split architecture

At a high level, split mode today is:

1. harness updates state
2. `waypoint planner` chooses low-frequency subgoal
3. harness derives `room_state` and `NavigationPlan`
4. `action planner` emits one primitive action
5. parser extracts visible objects
6. revision only runs on conflicts

Relevant files:

- `src/beliefflow/agents/waypoint_planner_agent.py`
- `src/beliefflow/agents/action_planner_agent.py`
- `src/beliefflow/agents/parser_agent.py`
- `src/beliefflow/agents/revision_agent.py`
- `src/beliefflow/core/schemas.py`
- `src/beliefflow/fsm/controller.py`
- `src/beliefflow/core/state.py`

## 4. What each LLM role is currently asked to do

### 4.1 Parser

Current parser task is narrow:

- read raw observation
- extract visible objects into structured JSON

Inputs:

- raw observation
- current position
- current facing

This is a standard structured extraction task.
It is likely not the main issue.

### 4.2 Revision

Current revision task is also relatively narrow:

- read a batch of belief conflicts
- decide `overwrite` / `keep` / `reduce_confidence`

It is only invoked on conflict.
It is not the per-step control bottleneck.

### 4.3 Waypoint planner

Current waypoint task is already fairly heavy, but it is low-frequency.

`WaypointPlannerInput` currently includes roughly:

- task goal
- step / remaining steps
- pose / room
- `room_state` and reason
- visited rooms / total rooms
- legacy room-gate graph
- room-door graph
- uncrossed gates / doors
- cooldowns
- waypoint cooldowns
- door potentials / gate potentials / room potentials
- `room_unresolved_candidate_counts`
- `frontier_hidden`
- active waypoint
- replan reason
- belief diff narrative
- runtime outputs

This is a lot, but because waypoint planning happens at boundary moments,
this may still be acceptable.

### 4.4 Action planner

Current action task looks the most problematic.

`ActionPlannerInput` currently includes roughly:

- task goal
- step / remaining steps
- pose / room
- `room_state`
- `observed_objects`
- `available_jump_targets`
- active waypoint
- `navigation_plan`
- uncrossed gates / doors
- cooldowns
- door catalog
- waypoint cooldowns
- belief diff narrative
- runtime outputs
- loop detection

In addition, the action planner is asked to output:

- one primitive action
- plus `expected.room_change`
- plus `expected.new_objects`

So the action planner is not only choosing an action.
It is also performing a local outcome forecast.

## 5. The most suspicious design issue

The single most suspicious current detail is this:

- `action_planner_input.observed_objects` is built from `state.get_observed_objects()`
- and `state.get_observed_objects()` returns **all historically observed objects**
- not just the objects currently visible in the field of view

Relevant code path:

- `FSMController._build_action_planner_input()`
- `SharedState.get_observed_objects()`

This means the high-frequency action planner sees:

- current visible targets
- **plus the whole historically observed object set**

This is likely bad for small models because:

1. it dilutes attention
2. it introduces irrelevant historical anchors into a local control decision
3. it makes "what should I do right now?" look more like
   "re-evaluate the entire known world every step"

In short:

- the action planner is supposed to be local
- but one of its major inputs is still global-history flavored

## 6. Why this matters more for smaller models

Recent `gpt-5.4-nano` high-information run over `large` seeds:

- `42 -> 70%`
- `1 -> 100%`
- `7 -> 96%`
- `3 -> 48%`
- `13 -> 96%`

This suggests that the current harness is still usable by smaller models,
but not robustly enough.

One possible interpretation is:

- the remaining issue is not only model capacity
- it is that the per-call decision surface is still too broad

Small models may fail not because they cannot reason at all, but because:

- too many state fragments compete for attention
- the task boundary for a single action call is still underspecified

## 7. Core concern: decomposition loses implicit association

There is a real reason not to split too aggressively.

Inside one single LLM call, some correlations are implicit:

- why this target matters now
- how this action continues a multi-step hypothesis
- why a fresh candidate should outrank a stale bridge
- whether the current room should be completed before leaving

If we decompose the system into more agents or narrower calls,
those implicit links disappear.

So decomposition creates a new burden:

- **the harness must explicitly represent the associations that a monolithic call
  previously kept internally**

This is the main design challenge.

## 8. Three kinds of association that matter

### 8.1 Semantic association

Examples:

- "we are probing this candidate because it may open unseen structure"
- "this room is suspiciously incomplete"
- "this action is part of finishing the current waypoint"

These associations are not simple state facts.
They are hypothesis-level meaning.

### 8.2 Deterministic structural association

Examples:

- room graph
- resolved doors
- cooldowns
- active room state
- whether room change actually happened

These should not be left implicit inside the LLM.
They should remain harness-owned.

### 8.3 Short-horizon continuity association

Examples:

- recent actions
- recent positions
- repeated failures around the same candidate
- how long the current commitment has been active

These are memory-like and are crucial for avoiding oscillation.

## 9. Current communication problem

The current split design already uses structured communication:

- waypoint planner outputs waypoint
- harness derives navigation
- action planner consumes navigation

But this may still be too weak, because the action planner still has to reconstruct
too much latent intent from a broad input.

We suspect the missing piece is:

- stronger explicit communication of **active hypothesis / local control constraints**

instead of making the action planner infer those from many separate weak hints.

## 10. Proposed framing: harness as communication bus

The likely correct pattern is not:

- multiple agents free-chatting with each other

It is:

- harness owns the shared communication bus

That means:

1. parser writes structured observation
2. harness updates belief and memory
3. waypoint planner chooses or updates a hypothesis/subgoal
4. harness compiles that into a narrow local control context
5. action planner only solves the immediate local choice
6. harness updates memory again

So the communication layer should be:

- shared state
- explicit hypothesis record
- explicit local control context

not:

- agent-to-agent natural language delegation

## 11. Candidate solution direction: explicit active hypothesis

One possible missing structure is something like:

```python
ActiveHypothesis:
    type                # e.g. probe_candidate / complete_room / navigate_bridge
    target_id
    target_label
    source_room
    reason
    commit_step
    failure_count
    constraints
```

Example constraints:

- `stay_in_room = True`
- `suppress_non_target_exits = True`
- `prefer_visible_target = True`
- `max_local_probe_steps = 4`

This would let the harness explicitly tell the action planner:

- what line of reasoning is currently active
- what continuity should be preserved
- what actions are locally disallowed

## 12. Candidate solution direction: local control context

Instead of giving the action planner the full mixed world summary every step,
the harness could compile a much narrower context.

For example, under different modes:

### `navigate_to_room`

Only provide:

- current pose
- target room
- preferred exit door id / visible label
- visible jump targets
- maybe recent loop summary

### `candidate_reacquire`

Only provide:

- candidate target
- anchor estimate
- recent approach attempts
- current visible targets
- current room-local constraints

### `complete_room`

Only provide:

- current room-local scan objective
- uncovered vantage bins
- visible anchors
- recent novelty tail

### `doorway_probe`

Potentially even less LLM responsibility is needed here.
Some of this might be better kept deterministic in the harness.

## 13. Candidate solution direction: explicit episodic memory

The user suggestion that history of actions and positions should become memory
is likely correct.

But the likely right form is not raw transcript history.
It should be compressed harness-owned episodic memory.

Possible components:

### A. Trajectory memory

- recent actions
- recent positions
- recent facings
- loop signature

### B. Target-attempt memory

- candidate attempt count
- last attempt step
- last seen step
- same-target repeated failure pattern

### C. Room-completion memory

- room vantage bins
- room recent novelty
- last fresh discovery step in room
- room local debt

### D. Commitment memory

- active hypothesis
- commit age
- progress count
- failure count
- abandonment reason

This memory should remain harness-owned and structured,
not dumped as raw natural-language history every step.

## 14. Current suspicion about what should be reduced first

If we do nothing else, the first reduction target should probably be
the action planner input.

Likely reductions:

### Remove or reduce

- all historically observed objects
- global door catalog on every step
- uncrossed-door/global frontier lists on every step
- some cooldown lists on every step

### Keep

- current visible jump targets
- current local navigation target
- current local mode
- active hypothesis summary
- short recent loop/trajectory memory

### Move into harness-owned compiled context

- the interpretation of frontier importance
- "do not leave this room"
- "this candidate has priority for 4 more steps"
- "this doorway probe is stale"

## 15. The main open architectural question

How much of the current split planner design should remain:

- `waypoint -> navigation -> action`

and how much should be refined into:

- `hypothesis -> local_control_context -> action`

That is, is waypoint alone enough as the communication layer?
Or do we need an explicit intermediate hypothesis/constraint object?

## 16. What advice would be useful from Claude

The most useful questions for external review are:

### A. Is the diagnosis correct?

Do you agree that the current most overloaded LLM role is the high-frequency
`action planner`, not parser/revision?

### B. Is `observed_objects = all historically observed objects` a design bug?

Should action planning ever see that full set?
Or should it be reduced to current FOV plus local target context?

### C. What is the right communication object?

If implicit associations are being lost by decomposition, what is the minimum
explicit structure that should replace them?

Options include:

- stronger waypoint object
- explicit `ActiveHypothesis`
- explicit `LocalControlContext`
- both

### D. What memory should be explicit?

Which short-horizon memories must be harness-owned for decomposition to work?

Especially:

- recent actions / positions
- approach attempts
- room completion debt
- commitment history

### E. What should remain inside one LLM call?

Is the right move:

- keep current split architecture and slim the action prompt
- or split even further into narrower action modes
- or partially re-bundle some currently separated reasoning

### F. What is the narrowest next experiment?

What is the cleanest low-risk experiment to test the hypothesis that
the action planner task is too heavy?

Candidate experiments:

1. remove historical `observed_objects` from action planner input
2. replace them with current-FOV-only summaries
3. add explicit local constraints like `stay_in_room`
4. keep waypoint planner unchanged and only slim action planner

## 17. Bottom line

The current question is not merely:

- "is the model too weak?"

The deeper question is:

- **is the harness still asking one LLM call to do too many intertwined things at once?**

And if we decompose the task further:

- **what structured communication and memory must the harness provide so that
  the lost implicit correlations become explicit and stable?**

That is the design problem we want help thinking through.

