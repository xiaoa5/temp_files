# Room-State Navigation Requirements And Current Issues

## Purpose

This note captures the current architectural requirements, confirmed failure modes, and the agreed next-step plan for the BeliefFlow planner stack.

The goal is to restart from a clean thread without losing:

- what has already been learned
- what should be preserved
- what should be rolled back
- what the next coding day should implement first

## Current High-Level Direction

The project is no longer mainly about prompt tuning.

The current direction is:

- belief and graph state should live in the harness
- LLM should be a thin layer
- navigation should be driven mainly by room-state
- waypoint should remain, but as a low-frequency goal layer
- primitive actions are uncertain and should not directly carry high-level navigation semantics

In short:

- `harness`: state, graph, belief, navigation scaffold
- `LLM`: choose current primitive and fill expected evidence

## Agreed Architecture

The agreed hierarchy is:

1. `room-state`
2. `waypoint`
3. `navigation`
4. `action`

Meaning:

- `room-state` is the main high-level navigation state
- `waypoint` is the current subgoal, updated infrequently
- `navigation` decides how to move from the current room toward the current waypoint
- `action` is only the uncertain primitive execution layer

## Harness Responsibilities

The harness should own:

- belief state
- room-state
- graph maintenance
- room-level recommendation
- room transition detection
- fresh-room bootstrap logic
- later: room-to-room navigation
- later: door-instance reasoning

The harness should not rely on the LLM to invent structure that can be derived deterministically.

## Planner Responsibilities

The planner should remain thin.

The planner should do:

- consume current room state and graph summary
- choose one primitive action
- provide structured expected evidence
- optionally declare a waypoint, but not use waypoint as a high-frequency control knob

The planner should not be the main owner of:

- graph semantics
- room-to-room navigation
- door identity
- frontier truth

## Expected LLM Output

The intended thin output remains close to:

- `action`
- `expected.room_change`
- `expected.new_objects`

Waypoint can remain in output, but should be interpreted as a low-frequency subgoal layer, not as a direct action-control layer.

## Waypoint Semantics

Waypoint is still useful, but its role is narrower than before.

Confirmed principles:

- waypoint changes should be infrequent
- waypoint should be more stable than action
- single primitive failures should not immediately trigger waypoint replacement
- room transition, waypoint completion, or clear navigation failure should trigger replan

Good mental model:

- waypoint answers: "where am I trying to get"
- navigation answers: "how do I advance that goal from the current room"
- action answers: "what is the next uncertain primitive"

## Room-State Semantics

Room-state should become the main navigation boundary.

Agreed rule:

- when `room_changed`, that is a high-level replanning boundary

Two cases:

### Known room

If the new room is already known:

- resume or continue global navigation
- obey harness room-level recommendation

### Fresh room

If the new room is fresh:

- temporarily pause global navigation
- first bootstrap the room
- discover objects, exits, and gates
- establish enough local structure
- then return to global room-to-room navigation

This is the agreed "fresh-room bootstrap" rule.

## Bootstrap Semantics

At episode start, graph is empty.

Therefore:

- there is no meaningful room-to-room navigation yet
- the system should not try to navigate globally at step 1
- initial behavior should be local bootstrap of the starting room

Bootstrap stage should focus on:

- local scan
- finding visible gates
- building initial room-gate structure

Navigation starts only after minimal structure exists.

## Current Graph Design

The current graph is a minimal undirected bipartite graph.

Node types:

- `room:r`
- `gate:g`

Edge semantics:

- `room:r <-> gate:g`

Meaning:

- gate `g` has been seen from room `r`
- or gate `g` was crossed into room `r`

Current exported fields:

- `room_gate_graph`
- `gate_room_graph`

This graph is useful as a connectivity sketch.

It is not yet:

- a room-to-room route graph
- a directed graph
- an action-labeled graph
- a guaranteed immediately executable path representation

## Graph Ownership

Graph should be maintained by the harness.

Reason:

- graph facts come from deterministic evidence
- gate observation and room transition are environment facts
- LLM should consume the graph, not author it

In short:

- `graph = harness-maintained structure`

## Door Identity Semantics

The current graph still keys gates by name/color.

This is now considered structurally insufficient.

The agreed semantic direction is:

- a door is identified by the two rooms it connects
- color/name is only an observed label

Meaning:

- door identity should ultimately be based on a room-pair or candidate room-pair
- `blue door`, `green door`, `red door` are labels, not true identity

This matters because repeated same-color doors can exist.

## Repeated Gate Name Problem

One confirmed issue is that a single gate name can appear to connect too many rooms.

Example:

```json
{
  "blue door": [1, 2, 4],
  "green door": [1, 2],
  "red door": [2, 4]
}
```

Interpretation:

- `green door` plausibly represents one bridge between rooms `1` and `2`
- `red door` plausibly represents one bridge between rooms `2` and `4`
- `blue door -> [1,2,4]` is topologically suspicious

The likely meaning is not "one blue door connects three rooms".

The likely meaning is:

- there are multiple same-color blue-door instances
- current name-keyed graph is collapsing them into one node

Therefore, future graph work should support:

- detecting topological inconsistency from connectivity
- later splitting one gate label into multiple door instances

## Current Major Problems

### 1. Primitive-Level Next-Hop Is Too Early

The current `recommended_next_hop_*` path is the main live regression source.

Why:

- the current graph is only a coarse connectivity sketch
- it is not detailed enough to produce primitive-level bridge hints safely
- the system has already shown that direct gate next-hop hints can drag the planner into repeated invalid attempts

Observed effect:

- `large/101` was pulled from a solved or near-solved regime back into budget failure when primitive-level next-hop was used directly

Conclusion:

- current primitive-level next-hop should not remain on the main control path

### 2. High-Level Recommendation Is Still Too Eager

The current harness still recomputes recommendation every step.

This conflicts with the agreed architecture.

It should instead be driven mainly by:

- room transition
- completion
- clear navigation failure

Not by:

- every primitive step

### 3. Door Identity Is Still Name-Keyed

This makes graph semantics too weak for real navigation.

As long as graph identity is still raw gate name:

- repeated colors will collapse
- topological ambiguity will remain
- future room-to-room navigation will stay fragile

### 4. Planner Contract Is Still Too Wide

Current planner input still mixes:

- old plan-belief compatibility fields
- potentials
- graph fields
- waypoint state
- recommendation fields
- next-hop fields

This is wider than the intended "thin LLM" direction.

It should be narrowed after the room-state navigation boundary is stabilized.

## What Should Be Preserved

These directions are still considered correct and worth keeping:

- belief and potentials in the harness
- waypoint as a low-frequency subgoal layer
- graph maintained by harness
- room as the main navigation state
- fresh-room bootstrap as a distinct mode
- structured expected evidence from the planner

## What Should Be Rolled Back Or De-Emphasized

These should not remain as the main direction:

- direct primitive-level `recommended_next_hop` from the current coarse graph
- relying on raw gate name as long-term door identity
- recomputing high-level recommendation every primitive step
- using action-level behavior as the main signal for waypoint changes

## Immediate Implementation Priority

The next coding day should focus on control layering first, not richer prompts.

Recommended order:

1. remove or disable primitive-level `recommended_next_hop_*` from the active control path
2. make high-level recommendation room-transition-driven instead of step-driven
3. implement explicit fresh-room bootstrap
4. keep waypoint, but lower its update frequency and subordinate it to room-state navigation
5. only after that, start upgrading graph semantics toward room-pair / door-instance reasoning

## Intended Near-Term Behavior

The intended behavior after the next round should look like this:

### Episode start

- bootstrap current room
- discover local gates and structure
- no global room-to-room navigation yet

### When entering a known room

- resume navigation
- follow harness room-level recommendation

### When entering a fresh room

- pause global navigation
- bootstrap that room first
- discover exits and gates
- then return to room-level navigation

### When a door guess fails

- do not collapse the full room-level goal immediately
- update local door/graph belief
- re-evaluate navigation from the current room

## Longer-Term Graph Direction

The longer-term graph should evolve toward:

- room-to-room navigation as the main route layer
- doors as local transition interfaces
- door identity based on connected room-pairs
- color/name only as observation labels

Eventually:

- global route: `room -> room`
- local execution: choose gate/color likely to realize the next room transition
- if actual arrival contradicts the prediction, update graph and replan

## Practical Success Criteria

The next coding round should be considered good if:

1. room-level recommendation no longer thrashes every primitive step
2. entering a new room does not immediately pull the agent back out
3. waypoint changes become visibly less frequent in traces
4. primitive-level failures no longer dominate the high-level navigation state
5. graph remains useful as structure, without being over-trusted as an action router

## Short Summary

The project has already identified the correct direction:

- room-state should be primary
- graph should live in the harness
- waypoint should remain but become lower-frequency
- action is too uncertain to directly carry waypoint semantics

The current main gap is not "lack of ideas".

The current main gap is architectural cleanup:

- remove premature primitive routing
- stabilize room-state navigation
- add fresh-room bootstrap
- then upgrade graph identity and room-to-room navigation
