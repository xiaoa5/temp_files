"""
Rule-based planner: systematic exploration strategy.

Simulates what an LLM planner would output, with same schema.

Strategy:
  1. Rotate to scan. When an interesting target appears in FOV, jump immediately.
  2. If full scan done and no jump happened, pick a target and rotate until it's in FOV.
  3. Prioritize gates to reach new rooms.
  4. Terminate when coverage is high or budget exhausted.
"""

from __future__ import annotations
from ..core.schemas import PlannerInput, PlannerOutput, ExpectedEvidence


class RulePlanner:
    """Systematic exploration planner (mock LLM output)."""

    def __init__(self):
        self._visited_positions: set[tuple[int, int]] = set()
        self._move_attempted_positions: set[tuple[int, int]] = set()
        self._rotation_count = 0   # rotations done at current position
        self._total_rotations = 0  # total rotations without progress (safety valve)
        self._last_position: tuple[int, int] | None = None

    def plan(self, input: PlannerInput) -> PlannerOutput:
        pos = tuple(input.agent_position)

        if pos != self._last_position:
            self._rotation_count = 0
            self._last_position = pos

        # Budget check
        if input.remaining_steps <= 1:
            return PlannerOutput(action="Term()", reasoning="budget exhausted")

        # Coverage check
        if input.node_coverage >= 0.95:
            return PlannerOutput(action="Term()", reasoning=f"coverage {input.node_coverage:.0%}")

        # Safety: if we've rotated too many times total, stop
        if self._total_rotations > 16:
            return PlannerOutput(action="Term()", reasoning="too many rotations, giving up")

        # ---- CAN WE JUMP RIGHT NOW? ----
        # If something useful is in current FOV, jump to it
        fov = set(input.available_jump_targets)
        if fov:
            target = self._pick_jump_target(input, fov)
            if target:
                self._visited_positions.add(pos)
                self._rotation_count = 0
                self._total_rotations = 0
                is_gate = any(
                    obj.name == target and obj.is_gate for obj in input.observed_objects
                )
                # Derive waypoint from target type
                if is_gate:
                    wp_type, wp_target = "gate", target
                else:
                    wp_type, wp_target = "object", target
                return PlannerOutput(
                    action=f"JumpTo({target})",
                    reasoning=f"{target} is in FOV, jumping",
                    expected=ExpectedEvidence(
                        room_change=is_gate,
                        new_objects=True,
                    ),
                    waypoint_type=wp_type,
                    waypoint_target=wp_target,
                )

        # ---- SCAN / ROTATE ----
        self._visited_positions.add(pos)
        self._rotation_count += 1
        self._total_rotations += 1

        # After a couple of unproductive scans, walk into the open space once
        # before giving up. This gives the rule baseline access to the same
        # room-interior coverage primitive as the LLM planner.
        if self._rotation_count >= 2 and pos not in self._move_attempted_positions:
            self._move_attempted_positions.add(pos)
            return PlannerOutput(
                action="MoveForward()",
                reasoning=f"no useful target after {self._rotation_count} scans, probing deeper",
                expected=ExpectedEvidence(room_change=False, new_objects=True),
                waypoint_type="scan",
                waypoint_target="current_room",
            )

        # After 4 rotations at same position and no jump, we're stuck here
        if self._rotation_count > 4:
            return PlannerOutput(action="Term()", reasoning="full scan done, no reachable targets")

        return PlannerOutput(
            action="Rotate(90)",
            reasoning=f"scanning {self._rotation_count}/4 from ({pos[0]},{pos[1]})",
            expected=ExpectedEvidence(room_change=False, new_objects=True),
            waypoint_type="scan",
            waypoint_target="current_room",
        )

    def _pick_jump_target(self, input: PlannerInput, fov: set[str]) -> str | None:
        """Pick best target from current FOV."""
        # Priority 1: gates at unvisited positions (to explore new rooms)
        for obj in input.observed_objects:
            if obj.is_gate and obj.name in fov:
                obj_pos = tuple(obj.position) if obj.position else None
                if obj_pos and obj_pos not in self._visited_positions:
                    return obj.name

        # Priority 2: objects at unvisited positions
        for obj in input.observed_objects:
            if not obj.is_gate and obj.name in fov:
                obj_pos = tuple(obj.position) if obj.position else None
                if obj_pos and obj_pos not in self._visited_positions:
                    return obj.name

        # Priority 3: any gate in FOV (even if position was "visited" -
        # estimated pos may differ from actual, so try anyway)
        for obj in input.observed_objects:
            if obj.is_gate and obj.name in fov:
                return obj.name

        return None
