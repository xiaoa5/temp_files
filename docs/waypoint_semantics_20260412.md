# Waypoint Semantics (Minimal First Pass)

## Why This Layer Exists

Current failure mode:

- `belief` / `potential` can imply a high-level direction
- the planner still emits only a single primitive
- that primitive layer is too low-level to reliably realize multi-step intent

Example:

- harness knows `room 2` is the best candidate for hidden frontier search
- planner still falls into `Rotate(90)` in `room 4`
- the missing layer is an explicit intermediate target

This document defines that missing layer as a **waypoint**, but keeps it inside the existing planner.

No separate waypoint planner is introduced in this first pass.

## Core Idea

Planner output becomes:

- `action`: the immediate primitive to execute now
- `expected`: the immediate evidence prediction
- `waypoint`: the higher-level target that this primitive is supposed to advance

Harness then tracks whether recent primitives are actually making progress toward that waypoint.

So the control flow becomes:

`belief -> waypoint -> primitive`

instead of:

`belief -> primitive`

## Waypoint Definition

A waypoint is the planner's explicit current subgoal.

It is not a full plan.
It is a short-horizon intention that can survive for several steps.

### Waypoint fields

| Field | Meaning |
|---|---|
| `waypoint_type` | What kind of subgoal this is |
| `waypoint_target` | The concrete target name/id |
| `waypoint_reason` | Optional short label for trace readability only |

### Minimal waypoint types

| `waypoint_type` | `waypoint_target` example | Meaning |
|---|---|---|
| `gate` | `red door` | Reach or retry a specific gate |
| `room` | `2` | Return to or search a specific room |
| `object` | `cabinet` | Use a specific visible object as a vantage anchor |
| `scan` | `current_room` | Stay local and scan current area for additional information |

First pass should stop here.

Do not add more types yet.

## Planner Output Contract

Planner still returns one primitive.
It now also returns one waypoint.

```python
class PlannerOutput(BaseModel):
    action: str
    expected: ExpectedEvidence
    waypoint_type: Literal["gate", "room", "object", "scan"]
    waypoint_target: str
```

Examples:

```text
action = "JumpTo(red door)"
waypoint_type = "gate"
waypoint_target = "red door"
```

```text
action = "JumpTo(red door)"
waypoint_type = "room"
waypoint_target = "2"
```

```text
action = "Rotate(90)"
waypoint_type = "scan"
waypoint_target = "current_room"
```

Important:

- waypoint is not inferred afterward by harness
- planner must state it explicitly
- primitive and waypoint are allowed to differ
  - e.g. action `JumpTo(red door)` can serve waypoint `room 2`

## Harness State

Harness maintains one active waypoint record.

```python
class ActiveWaypoint(BaseModel):
    waypoint_type: str
    waypoint_target: str
    age_steps: int = 0
    progress_steps: int = 0
    stalled_steps: int = 0
```

### Meaning

| Field | Meaning |
|---|---|
| `age_steps` | How many steps this waypoint has been active |
| `progress_steps` | How many steps measurably advanced it |
| `stalled_steps` | Consecutive steps without progress |

First pass does not need more than one active waypoint.

## Waypoint Progress Semantics

Progress must be deterministic and harness-computed.

### `gate` waypoint

Goal: reach or test a named gate.

Progress evidence:

- action moves to that gate
- agent reaches that gate cell
- room changes through that gate

Stall evidence:

- repeated actions do not reduce distance to that gate
- repeated local scans with no change in gate status

Completion:

- gate is reached and crossed
- or gate is reached and judged exhausted for now

### `room` waypoint

Goal: return to or enter a room.

Progress evidence:

- `agent.room_id` becomes target room
- action moves through a gate whose destination is consistent with target room

Stall evidence:

- planner keeps rotating in the same room
- no room transition after several steps

Completion:

- target room is entered

### `object` waypoint

Goal: use an object as a vantage anchor.

Progress evidence:

- action reaches that object
- from that object, new observation is obtained

Stall evidence:

- object already reached but no new evidence after repeated scans

Completion:

- target object reached and local information gain obtained
- or object judged unhelpful

### `scan` waypoint

Goal: locally search current area.

Progress evidence:

- new objects discovered
- new gate discovered
- useful reconfirmation if you later decide to count it

Stall evidence:

- repeated rotations or short moves with no new evidence

Completion:

- local information gain falls low enough
- or planner chooses a new waypoint

## Replanning Rules

Harness should not hard-pick the next action.
It should only decide whether the current waypoint is still credible.

### Keep waypoint

Keep current waypoint if:

- recent step made progress toward it
- or there is still short-horizon evidence that current primitive sequence is advancing it

### Force waypoint refresh

Require replanning if any of these hold:

- `stalled_steps >= 3`
- `age_steps >= 6` and `progress_steps == 0`
- hidden frontier exists but current waypoint is `scan/current_room` for too long
- target gate/room/object becomes invalid

This is the key benefit:

You no longer only ask whether the primitive failed.
You ask whether the primitive sequence is still advancing the declared waypoint.

## Hidden Frontier Integration

This is the immediate use case.

When:

- `unseen_rooms > 0`
- `known_uncrossed_gates == []`

the harness should expose:

- `hidden_frontier_detected = true`
- `hidden_frontier_candidate_rooms = [...]`

Then planner should choose a waypoint like:

- `waypoint_type = "room"`
- `waypoint_target = "2"`

and primitives under it may be:

- `JumpTo(red door)`
- `JumpTo(blue door)`
- `Rotate(90)`

depending on what best advances return to that room.

This solves the current failure mode:

- the planner is no longer asked to jump directly from "room 2 potential is high" to one primitive
- it can commit to a room-level subgoal first

## First-Pass Scope

This first pass should do only these things:

1. Add waypoint fields to `PlannerOutput`
2. Add one active waypoint record in harness
3. Compute deterministic progress/stall for the four waypoint types
4. Surface waypoint state in traces
5. Use waypoint stall as a replanning trigger

It should **not** do these yet:

- separate waypoint planner agent
- multi-waypoint plan stacks
- natural-language waypoint reasoning
- learned waypoint scoring
- full graph search over rooms

## Intended Outcome

If this layer works, the planner can say:

- "my waypoint is room 2"

and the harness can later say:

- "you spent 4 steps in room 4 and made zero progress toward room 2"

That is the missing diagnostic signal in the current system.

Without waypoint, the harness only sees primitive failure.
With waypoint, it can see **subgoal failure**.
