# Navigation Graph Development Plan

## Goal

Add a minimal harness-maintained graph layer between belief/potential and primitive action selection.

The immediate problem is no longer "what room/gate is valuable". The remaining problem is
"how do I get there from the current room". The graph is the missing bridge.

## Updated Architecture Decision

The current direction is now explicitly hierarchical:

1. `room-state` is the main navigation state
2. `waypoint` is a low-frequency goal layer
3. `navigation` decides how to advance the current waypoint from the current room
4. `action` is only the uncertain primitive execution layer

In short:

- harness owns `room-state`, graph, and navigation scaffolding
- LLM consumes that structure and picks the current primitive plus expected evidence
- waypoint remains useful, but it should NOT directly drive primitive selection

## Current Decision Boundaries

### Harness responsibilities

- maintain room/gate graph
- maintain room-level recommendation
- detect room transitions
- decide when the current room is "known" vs "fresh"
- decide when a new room should be bootstrapped before resuming navigation
- later: compute room-to-room navigation and local bridge hints

### Planner responsibilities

- consume current room state, graph summary, and navigation hint
- choose the current primitive
- predict expected evidence (`room_change`, `new_objects`)
- optionally keep declaring a waypoint, but not as a high-frequency control signal

### Explicit non-goals for the next step

- no full SLAM / metric map
- no full separate waypoint-planner agent yet
- no direct primitive-level next-hop recommendation from the current coarse graph
- no gate identity split implementation yet

## v1: Undirected Connectivity Graph

### Scope

Keep the first version deliberately small:

- Node types:
  - `room:r`
  - `gate:g`
- Edge semantics:
  - `room:r <-> gate:g`
  - Meaning: the harness has evidence that gate `g` is associated with room `r`
    because it was seen from that room or crossed into that room.

### Non-goals

Do NOT add yet:

- edge direction
- edge confidence / probability
- gate-to-gate or room-to-room derived edges
- next-hop search
- action labels on edges

### Data exposed to planner

- `room_gate_graph: dict[int, list[str]]`
- `gate_room_graph: dict[str, list[int]]`

These are coarse connectivity summaries, not guaranteed one-step routes.

### Update rules

The harness updates the graph from deterministic events only:

1. When a gate is observed in room `r`:
   - add edge `room:r <-> gate:g`
2. When the agent crosses gate `g` and arrives in room `r2`:
   - add edge `room:r2 <-> gate:g`

This is enough to accumulate a minimal room-gate connectivity sketch over time.

## v2: Recommended Next Hop

### Goal

Turn a high-level waypoint like `room:2` into a concrete intermediate hint.

Status:

- The first primitive-level next-hop attempt regressed badly.
- Root cause: the current v1 graph is only a connectivity sketch, not an immediately executable route graph.
- Therefore the next implementation step is NOT "better primitive next hop".
- The next implementation step is to insert a room-state navigation layer first.

### New planner inputs

- `recommended_next_hop_type`
- `recommended_next_hop_target`
- `recommended_next_hop_reason`

Examples:

- target waypoint: `room:2`
- next hop: `gate:red door`

or

- target waypoint: `gate:red door`
- next hop: `object:blue door`

### How to compute

Still keep it simple:

- if target is a gate seen in the current room:
  - next hop is that gate
- if target is a room and some gate is known to touch that room:
  - recommend one of those gates
- if hidden frontier is active:
  - recommend returning to the highest-value room, then searching gates there

This is still heuristic, but now "where to go" becomes "what to do next".

## v3: Derived Navigable Graph

### Goal

Move from connectivity to lightweight routing.

### Additions

- derive `room -> room` adjacency through shared gates
- expose multi-hop bridge reasoning:
  - from current room
  - toward target room
  - through candidate gate sequence

At this stage the harness can start computing:

- shortest room path
- bridge-gate candidates
- backtrack route hints

Still no need for full metric SLAM.

This is also the stage where door identity should start moving away from raw gate name:

- door identity should be determined by the room-pair it connects
- color/name is only an observed label
- if one color name implies an impossible topology, harness should later split it into multiple door instances

## v4: Action-Labeled Graph

### Goal

Attach executable meaning to graph edges.

Examples:

- `room:4 --JumpTo(green door)--> gate:green door`
- `gate:green door --cross--> room:1`

This is the first stage where the graph can directly inform primitive choice instead of
only waypoint/next-hop hints.

## Design Principles

1. Keep graph updates deterministic.
   Graph facts should come from harness-observed events, not LLM guesses.

2. Keep v1 coarse.
   The first version should only improve observability and enable later next-hop logic.

3. Do not collapse graph and belief.
   The graph says what is connected.
   Belief/potential says what is worth exploring.

4. Do not skip the next-hop layer.
   Current failures show that "target room" without "how to move toward it" is too weak.

5. Keep waypoint updates low-frequency.
   Waypoints should change on room-level events, completion, or clear failure,
   not on every primitive failure.

6. Treat room transitions as replanning boundaries.
   A room change is the natural point to refresh the high-level recommendation.

7. Newly entered rooms should bootstrap before full navigation resumes.
   If the agent enters a fresh room, first gather enough local structure
   (objects, gates, exits) before handing control back to global navigation.

## Recommended Implementation Order

1. v1 undirected room-gate graph
2. use graph in traces/prompt only
3. introduce room-state navigation scaffold in harness
4. refresh high-level recommendation on room transitions
5. add "fresh room bootstrap" behavior before resuming navigation
6. upgrade graph from gate-name edges to room-pair / door-instance reasoning
7. then re-introduce next-hop as a navigation output, not as a raw primitive hint
8. later decide whether a separate waypoint planner is needed

## Concrete Plan For Tomorrow

### Phase 1: Stabilize control layering

Implement these first:

1. Define `current_room_state` as the primary navigation state in harness.
2. Change high-level recommendation semantics from "every step" to "on room transition / completion / clear failure".
3. Keep waypoint, but make it low-frequency and subordinate to room-state navigation.

### Phase 2: Add fresh-room bootstrap

When `room_changed` enters a room not in `visited_room_ids`:

- mark the room as fresh
- temporarily pause global room-to-room navigation
- prioritize local room completion until at least one exit/gate structure is established
- then resume room-level navigation

### Phase 3: Prepare graph for real navigation

Do not implement yet, but prepare the design:

- move from `gate name -> rooms` to `door instance / candidate room-pair`
- handle repeated gate colors as labels, not identity
- detect topological inconsistency such as one gate name implying too many rooms

### Phase 4: Re-introduce navigation hints

Only after room-state and fresh-room bootstrap are stable:

- emit room-level navigation recommendation
- later emit navigation-level next hop
- only then consider primitive-level bridge hints

## Success Criteria For The Next Coding Day

The next round should be considered good if:

1. high-level recommendation no longer thrashes every step
2. entering a fresh room does not immediately pull the agent back out
3. waypoint changes become visibly less frequent in traces
4. `large/101` does not regress due to premature primitive-level routing hints

## Immediate Validation Checks

After v1 lands, verify:

1. Crossed gates add the arrival room into `gate_room_graph`
2. `room_gate_graph` and `gate_room_graph` stay consistent inverses
3. Planner traces include the graph summary
4. No benchmark regression comes purely from exposing the graph
