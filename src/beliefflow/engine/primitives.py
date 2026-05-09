"""
Primitive layer (CaP-Agent0 Figure 7: 'Coding Primitives' + 'API Documentation' boxes).

Each Primitive is a typed, self-describing wrapper around a tos_base action:
  - `name`: stable identifier used by Planner / LLM tool calling
  - `args_schema`: Pydantic model describing arguments (auto-generates JSON schema)
  - `description`: human-readable docstring rendered into 'API Documentation'
  - `execute(env, state, args)`: actually run it via the env adapter
  - `verify(before, after)`: optional post-condition check (can be overridden)

The 5 BeliefFlow primitives mirror tos_base's action set:
  Rotate, JumpTo, Observe, Query, Term.

Phase 1.5 keeps backwards compatibility: TextWorldEnv.execute(action_string) still works,
but it now routes through the registry under the hood.

Phase 2: LLM Planner will receive `registry.tool_specs()` (OpenAI tool format)
and `registry.api_documentation()` (markdown signatures), then emit either
tool_calls or a structured PlannerOutput referencing primitive names.
"""

from __future__ import annotations
from typing import Optional, ClassVar, Type
from pydantic import BaseModel, Field

from ..core.state import SharedState
from ..core.schemas import ExecuteResult


# ── Argument schemas ────────────────────────────────────────

class RotateArgs(BaseModel):
    """Rotate the agent in place by a multiple of 90 degrees (clockwise positive)."""
    degrees: int = Field(description="Rotation in degrees, must be one of {-180, -90, 90, 180}")


class JumpToArgs(BaseModel):
    """Teleport the agent to a target object that is currently in the field of view."""
    target: str = Field(description="Object name to jump to. Must be in current FOV (see PlannerInput.available_jump_targets).")


class ObserveArgs(BaseModel):
    """Look at the current FOV and produce a textual observation. Free of charge — no movement, no cost."""
    pass


class QueryArgs(BaseModel):
    """Ask the environment about a specific object's relative position from the current pose."""
    target: str = Field(description="Object name to query")


class MoveForwardArgs(BaseModel):
    """Walk forward to the midpoint between current position and the wall ahead."""
    pass


class TermArgs(BaseModel):
    """Terminate the episode. Use this when the goal in TaskSpec is reached or the budget is exhausted."""
    pass


# ── Primitive base ──────────────────────────────────────────

class Primitive:
    """
    Base class for a BeliefFlow primitive.

    Subclasses must set:
      - name: stable identifier (e.g. "Rotate")
      - args_schema: Pydantic class for arguments
      - description: short docstring shown in API Documentation
      - to_action_string(args): convert validated args to tos_base action string

    Optionally override `verify(before, after, args)` for post-action checks.
    """
    name: ClassVar[str] = ""
    args_schema: ClassVar[Type[BaseModel]] = BaseModel
    description: ClassVar[str] = ""

    def to_action_string(self, args: BaseModel) -> str:
        raise NotImplementedError

    def verify(self, before: SharedState, after: SharedState, args: BaseModel) -> bool:
        """Default verifier: action did not crash and step counter advanced."""
        return after.step > before.step


class RotatePrimitive(Primitive):
    name = "Rotate"
    args_schema = RotateArgs
    description = "Rotate the agent in place by N degrees (clockwise positive). Auto-followed by Observe()."

    def to_action_string(self, args: RotateArgs) -> str:
        return f"Rotate({args.degrees})"

    def verify(self, before: SharedState, after: SharedState, args: RotateArgs) -> bool:
        # Facing must have changed
        return tuple(after.agent.facing) != tuple(before.agent.facing)


class JumpToPrimitive(Primitive):
    name = "JumpTo"
    args_schema = JumpToArgs
    description = (
        "Teleport the agent to a target object currently in FOV. "
        "FAILS if target is not in PlannerInput.available_jump_targets. "
        "Auto-followed by Observe()."
    )

    def to_action_string(self, args: JumpToArgs) -> str:
        return f"JumpTo({args.target})"

    def verify(self, before: SharedState, after: SharedState, args: JumpToArgs) -> bool:
        # Position must have changed
        return tuple(after.agent.position) != tuple(before.agent.position)


class ObservePrimitive(Primitive):
    name = "Observe"
    args_schema = ObserveArgs
    description = "Look at the current FOV. Returns a textual observation listing visible objects."

    def to_action_string(self, args: ObserveArgs) -> str:
        return "Observe()"

    def verify(self, before: SharedState, after: SharedState, args: ObserveArgs) -> bool:
        return True  # Observe always succeeds


class QueryPrimitive(Primitive):
    name = "Query"
    args_schema = QueryArgs
    description = "Ask the environment about a specific object's relative position. Useful for sanity checks."

    def to_action_string(self, args: QueryArgs) -> str:
        return f"Query({args.target})"


class MoveForwardPrimitive(Primitive):
    name = "MoveForward"
    args_schema = MoveForwardArgs
    description = (
        "Walk forward to the midpoint between your current position and "
        "the wall ahead. Use this AFTER Rotate to reach room corners that "
        "JumpTo cannot reach (objects there are not yet in FOV). "
        "Auto-followed by Observe(). You only choose the direction (via "
        "Rotate first); the distance is calculated automatically."
    )

    def to_action_string(self, args: MoveForwardArgs) -> str:
        return "MoveForward()"

    def verify(self, before: SharedState, after: SharedState, args: MoveForwardArgs) -> bool:
        return True


class TermPrimitive(Primitive):
    name = "Term"
    args_schema = TermArgs
    description = "Terminate the episode. Use when the task goal is reached or the budget is exhausted."

    def to_action_string(self, args: TermArgs) -> str:
        return "Term()"


# Default primitive set used by the registry
DEFAULT_PRIMITIVES: list[Primitive] = [
    RotatePrimitive(),
    JumpToPrimitive(),
    MoveForwardPrimitive(),
    ObservePrimitive(),
    QueryPrimitive(),
    TermPrimitive(),
]
