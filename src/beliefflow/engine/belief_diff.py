"""
BeliefDiff (CaP-Agent0 Figure 7: 'Visual Differencing Model' replacement).

CaP-Agent0 uses a VLM to look at before/after images and produce a textual
description of what changed. They MUST use a VLM because their state is pixels.

BeliefFlow has structured belief in SharedState. We can therefore replace VDM
with a deterministic pure function:

    belief_diff(before: SharedState, after: SharedState) -> BeliefDiffNarrative

The output contains both:
  - A structured diff (typed fields, machine-readable)
  - A natural-language narrative (a string drop-in replacement for the VDM
    'Env. Description', injected into the next PlannerInput)

This is BeliefFlow's first concrete differentiator over CaP-Agent0:
  zero token cost, deterministic, unit-testable, fully serializable.
"""

from __future__ import annotations
from typing import Optional
from pydantic import BaseModel, Field

from ..core.state import SharedState


class ObjectChange(BaseModel):
    """A single object's belief change between two SharedStates."""
    name: str
    old_position: Optional[list[int]] = None
    new_position: Optional[list[int]] = None
    old_facing: Optional[str] = None
    new_facing: Optional[str] = None
    position_delta: int = 0  # Manhattan distance


class BeliefDiffNarrative(BaseModel):
    """
    Structured + narrative diff between two SharedStates.

    Drop-in replacement for the CaP-Agent0 VDM 'Env. Description' textbox.
    Pass `narrative` into PlannerInput.belief_diff_narrative for the next turn.
    """
    # Agent pose changes
    agent_moved: Optional[tuple[list[int], list[int]]] = Field(
        None, description="(old_pos, new_pos) if the agent moved"
    )
    agent_rotated: Optional[tuple[str, str]] = Field(
        None, description="(old_facing_name, new_facing_name) if the agent rotated"
    )
    room_changed: Optional[tuple[int, int]] = Field(
        None, description="(old_room_id, new_room_id) if the agent crossed a gate"
    )

    # Object belief changes
    new_objects: list[str] = Field(
        default_factory=list,
        description="Objects observed for the first time this step",
    )
    reconfirmed: list[str] = Field(
        default_factory=list,
        description="Objects re-observed with consistent position",
    )
    position_changed: list[ObjectChange] = Field(
        default_factory=list,
        description="Objects re-observed but with shifted position estimate",
    )
    disappeared_from_fov: list[str] = Field(
        default_factory=list,
        description="Objects in the previous FOV no longer in the current FOV",
    )

    # Coverage
    coverage_delta: float = 0.0  # node_coverage delta
    edge_coverage_delta: float = 0.0

    # Natural-language summary (the actual VDM-equivalent text)
    narrative: str = ""

    # Convenience flags
    @property
    def is_meaningful(self) -> bool:
        """True if anything actually changed."""
        return bool(
            self.agent_moved
            or self.agent_rotated
            or self.room_changed
            or self.new_objects
            or self.position_changed
            or self.disappeared_from_fov
            or abs(self.coverage_delta) > 1e-6
        )


# ── Helpers ────────────────────────────────────────────────

_FACING_NAMES = {(0, 1): "north", (1, 0): "east", (0, -1): "south", (-1, 0): "west"}


def _facing_name(vec: list[int]) -> str:
    return _FACING_NAMES.get(tuple(vec), "unknown")


def _manhattan(a: list[int] | None, b: list[int] | None) -> int:
    if a is None or b is None:
        return 0
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


# ── Main entry point ──────────────────────────────────────

def belief_diff(before: SharedState, after: SharedState) -> BeliefDiffNarrative:
    """
    Compute a structured + narrative diff between two SharedStates.

    Pure function — no side effects, no LLM calls.
    """
    diff = BeliefDiffNarrative()

    # Agent pose
    if list(before.agent.position) != list(after.agent.position):
        diff.agent_moved = (list(before.agent.position), list(after.agent.position))
    if list(before.agent.facing) != list(after.agent.facing):
        diff.agent_rotated = (
            _facing_name(before.agent.facing),
            _facing_name(after.agent.facing),
        )
    if before.agent.room_id != after.agent.room_id:
        diff.room_changed = (before.agent.room_id, after.agent.room_id)

    # Object beliefs
    before_observed = {n for n, o in before.objects.items() if o.observed}
    after_observed = {n for n, o in after.objects.items() if o.observed}

    diff.new_objects = sorted(after_observed - before_observed)

    for name in sorted(after_observed & before_observed):
        b = before.objects[name]
        a = after.objects[name]
        # Did this object actually get re-observed this step?
        if a.last_seen_step != after.step:
            continue
        delta = _manhattan(b.position, a.position)
        if delta == 0 and b.facing == a.facing:
            diff.reconfirmed.append(name)
        else:
            diff.position_changed.append(
                ObjectChange(
                    name=name,
                    old_position=b.position,
                    new_position=a.position,
                    old_facing=b.facing,
                    new_facing=a.facing,
                    position_delta=delta,
                )
            )

    # FOV deltas
    before_fov = set(before.last_visible_objects)
    after_fov = set(after.last_visible_objects)
    diff.disappeared_from_fov = sorted(before_fov - after_fov)

    # Coverage
    diff.coverage_delta = round(after.node_coverage - before.node_coverage, 4)
    diff.edge_coverage_delta = round(after.edge_coverage - before.edge_coverage, 4)

    # Build the narrative (the drop-in VDM replacement)
    diff.narrative = _render_narrative(diff)

    return diff


def _render_narrative(diff: BeliefDiffNarrative) -> str:
    """Render a structured diff into a natural-language summary for prompt injection."""
    parts: list[str] = []

    if diff.agent_moved:
        old, new = diff.agent_moved
        parts.append(f"Agent moved from ({old[0]},{old[1]}) to ({new[0]},{new[1]}).")
    if diff.agent_rotated:
        old, new = diff.agent_rotated
        parts.append(f"Agent rotated from facing {old} to facing {new}.")
    if diff.room_changed:
        old, new = diff.room_changed
        parts.append(f"Agent crossed a gate: room {old} -> room {new}.")

    if diff.new_objects:
        parts.append(f"Newly observed: {', '.join(diff.new_objects)}.")
    if diff.reconfirmed:
        parts.append(f"Re-confirmed: {', '.join(diff.reconfirmed)}.")
    if diff.position_changed:
        for ch in diff.position_changed:
            parts.append(
                f"{ch.name} position estimate shifted "
                f"({ch.old_position}->{ch.new_position}, delta={ch.position_delta})."
            )
    if diff.disappeared_from_fov:
        parts.append(f"Lost from FOV: {', '.join(diff.disappeared_from_fov)}.")

    if abs(diff.coverage_delta) > 1e-6:
        sign = "+" if diff.coverage_delta > 0 else ""
        parts.append(f"Node coverage {sign}{diff.coverage_delta:.0%}.")

    if not parts:
        return "No belief change."
    return " ".join(parts)
