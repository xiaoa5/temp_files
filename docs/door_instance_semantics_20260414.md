# Door Instance Semantics

**Date**: 2026-04-14  
**Status**: proposed active design

---

## 1. Goal

Define what a "door" means in BeliefFlow's graph and navigation layers.

The intended rule is:

- a door is a **transition interface connecting two rooms**

This means the system should stop using raw observed labels such as
`red door` or `blue door` as long-term graph identity.

---

## 2. Core Decision

BeliefFlow should distinguish between:

1. **door identity**
2. **door label observation**

### 2.1 Door identity

Door identity is the harness-side entity used for:

- graph structure
- navigation
- room-to-room transition reasoning

### 2.2 Door label observation

Door label observation is the local surface form seen by the agent, such
as:

- `red door`
- `blue door`
- `green door`

Labels are useful for:

- prompt context
- local execution
- `JumpTo(label)` anchoring

Labels are **not** sufficient for:

- graph identity
- route semantics

---

## 3. Ontology

The intended ontology is:

- one door instance connects **at most two rooms**

So a resolved door should mean:

```text
door:d17 connects room 2 <-> room 4
```

and not:

```text
"blue door" connects rooms 1, 2, and 4
```

If one observed label appears across more than two rooms, the correct
interpretation is usually:

- multiple same-label door instances exist

not:

- one door has more than two endpoints

---

## 4. Runtime Reality

At runtime the harness usually does **not** know both endpoints
immediately.

So door state should be allowed to progress through:

1. partial
2. resolved
3. ambiguous

Meaning:

- `partial`: only one endpoint is known so far
- `resolved`: both endpoints are known and consistent
- `ambiguous`: current evidence is insufficient or inconsistent and may
  need splitting

This is why BeliefFlow should use **door hypotheses** before full
resolution.

---

## 5. Proposed Structures

## 5.1 Raw observation record

```python
class DoorLabelObservation(BaseModel):
    observed_label: str
    observed_from_room: int
    step: int
    visible_in_fov: bool = True
```

Purpose:

- preserve what the agent literally saw
- keep label history separate from graph identity

## 5.2 Door hypothesis

```python
DoorStatus = Literal["partial", "resolved", "ambiguous"]


class DoorHypothesis(BaseModel):
    door_id: str
    observed_labels: list[str] = Field(default_factory=list)
    seen_from_rooms: list[int] = Field(default_factory=list)

    room_a: int
    room_b: int | None = None

    status: DoorStatus = "partial"
    confidence: float = 0.0
```

Semantics:

- `room_a` is the first known endpoint
- `room_b` is filled when the second endpoint is confirmed
- `seen_from_rooms` records all rooms from which the label was observed
- `observed_labels` allows the same door instance to accumulate multiple
  surface labels if needed

## 5.3 Resolved door instance

```python
class DoorInstance(BaseModel):
    door_id: str
    room_a: int
    room_b: int
    canonical_label: str | None = None
```

This is the stable graph/navigation entity.

---

## 6. Graph Target

The long-term graph should move from:

```text
room <-> gate_label
```

to:

```text
room <-> door_id <-> room
```

Example:

```text
room:2 <-> door:d17 <-> room:4
room:1 <-> door:d23 <-> room:2
```

This allows:

- room-to-room adjacency
- route planning
- ambiguity detection
- multiple same-color doors without identity collapse

---

## 7. Execution Layer Mapping

Navigation should use `door_id`.

Primitive execution may still need a visible label.

So the intended mapping is:

1. harness navigation chooses `door_id`
2. local planner or harness resolves the current visible execution anchor
3. action uses the local label

Example:

```text
navigation target = door:d17
current visible anchor = "red door"
action = JumpTo(red door)
```

So:

- upper layer = semantic door identity
- lower layer = visible local label

---

## 8. Ambiguity Handling

The system should detect suspicious cases such as:

```json
{
  "blue door": [1, 2, 4]
}
```

This should be treated as a signal that:

- current label-keyed graph is collapsing multiple door instances

The immediate response does **not** need full splitting logic yet.

First-pass acceptable behavior:

1. mark the relevant door hypothesis as `ambiguous`
2. stop promoting raw label as trusted graph identity
3. avoid using that label alone as a routing fact

---

## 9. Minimal Migration Path

### Stage 1

Keep current raw gate labels for observation and prompt context, but add:

- `door_id`
- `status`
- endpoint slots

### Stage 2

Use `door_id` in graph storage and navigation outputs.

### Stage 3

Allow one raw label to map to multiple door hypotheses.

### Stage 4

Upgrade room-to-room navigation to use resolved door instances as bridge
edges.

---

## 10. Practical Rule

The rule BeliefFlow should follow from now on is:

- **door label is not door identity**
- **one door instance connects at most two rooms**
- **before full resolution, the harness maintains door hypotheses**

This should be the semantic basis for future graph and navigation work.
