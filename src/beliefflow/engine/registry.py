"""
PrimitiveRegistry (CaP-Agent0 Figure 7: 'API Documentation' source).

A registry that:
  - Holds the set of primitives available to the agent
  - Validates primitive calls (name + args)
  - Routes execution through the env adapter
  - Renders OpenAI tool specs (for Gemma 4 native tool calling, --tool-call-parser gemma4)
  - Renders markdown 'API Documentation' (Python-signature style) for prompt injection
  - Parses raw action strings (e.g. "JumpTo(chair)") into (primitive, args) — used by
    the existing RulePlanner so we stay backwards compatible

Phase 2: LLMPlanner will produce structured `PrimitiveCall` objects directly,
skipping the action-string parser entirely.
"""

from __future__ import annotations
import re
from typing import Optional
from pydantic import BaseModel, Field, ValidationError

from .primitives import (
    Primitive,
    DEFAULT_PRIMITIVES,
    RotateArgs,
    JumpToArgs,
    MoveForwardArgs,
    ObserveArgs,
    QueryArgs,
    TermArgs,
)

# EXPECTED_TAG_VALUES no longer used — tool specs inject bools, not tag enum

# Bayesian harness: every tool call carries two boolean predictions.
# The harness compares these against actual outcomes to update per-instance
# beliefs. Injected at tool-spec time so primitive schemas stay clean.
EXPECT_ROOM_CHANGE_FIELD = "expect_room_change"
EXPECT_NEW_OBJECTS_FIELD = "expect_new_objects"
WAYPOINT_TYPE_FIELD = "waypoint_type"
WAYPOINT_TARGET_FIELD = "waypoint_target"

# Legacy names kept for import compatibility
EXPECTED_TAG_FIELD_NAME = "expected_tag"  # no longer injected into tools
REASONING_FIELD_NAME = "reasoning"  # no longer injected into tools


class PrimitiveCall(BaseModel):
    """A validated call to a primitive: name + parsed args (as dict)."""
    name: str
    args: dict = Field(default_factory=dict)


class PrimitiveRegistry:
    """Registry of available primitives for an episode."""

    def __init__(self, primitives: Optional[list[Primitive]] = None):
        self._prims: dict[str, Primitive] = {}
        for p in (primitives if primitives is not None else DEFAULT_PRIMITIVES):
            self.register(p)

    def register(self, primitive: Primitive):
        if not primitive.name:
            raise ValueError(f"Primitive {primitive!r} has no name")
        self._prims[primitive.name] = primitive

    def get(self, name: str) -> Primitive:
        if name not in self._prims:
            raise KeyError(f"Unknown primitive: {name!r}. Available: {list(self._prims)}")
        return self._prims[name]

    def names(self) -> list[str]:
        return list(self._prims.keys())

    # ── OpenAI tool spec rendering (for Gemma 4 tool calling) ──

    def tool_specs(
        self,
        *,
        include_expected_fields: bool = True,
        include_waypoint_fields: bool = True,
    ) -> list[dict]:
        """
        Render the registry as a list of OpenAI-format tools.
        Pass this directly to client.chat.completions.create(tools=...).
        """
        specs = []
        for prim in self._prims.values():
            schema = prim.args_schema.model_json_schema()
            # Strip $defs/title noise that OpenAI tools don't need
            schema.pop("title", None)
            # Inject the plan-belief expected_tag enum into every tool's params.
            # The actual primitive args_schema is NOT touched — _interpret_tool_calls
            # pops this field before validating against the primitive schema.
            props = schema.setdefault("properties", {})
            if include_expected_fields:
                props[EXPECT_ROOM_CHANGE_FIELD] = {
                    "type": "boolean",
                    "description": (
                        "Do you expect this action to move you into a DIFFERENT room? "
                        "true only for gate jumps you believe will actually transition."
                    ),
                }
                props[EXPECT_NEW_OBJECTS_FIELD] = {
                    "type": "boolean",
                    "description": (
                        "Do you expect this action to reveal at least one previously "
                        "UNSEEN object? true if you believe new information is likely."
                    ),
                }
            if include_waypoint_fields:
                props[WAYPOINT_TYPE_FIELD] = {
                    "type": "string",
                    "enum": ["gate", "room", "object", "scan"],
                    "description": (
                        "Your current subgoal type. 'gate' = reach/retry a gate. "
                        "'room' = return to or enter a specific room. "
                        "'object' = use an object as vantage anchor. "
                        "'scan' = locally scan current area."
                    ),
                }
                props[WAYPOINT_TARGET_FIELD] = {
                    "type": "string",
                    "description": (
                        "The concrete target for your waypoint. Examples: "
                        "'red door' (gate), '2' (room id), 'cabinet' (object), "
                        "'current_room' (scan)."
                    ),
                }
            required = schema.setdefault("required", [])
            if include_expected_fields and EXPECT_ROOM_CHANGE_FIELD not in required:
                required.append(EXPECT_ROOM_CHANGE_FIELD)
            if include_expected_fields and EXPECT_NEW_OBJECTS_FIELD not in required:
                required.append(EXPECT_NEW_OBJECTS_FIELD)
            if include_waypoint_fields and WAYPOINT_TYPE_FIELD not in required:
                required.append(WAYPOINT_TYPE_FIELD)
            if include_waypoint_fields and WAYPOINT_TARGET_FIELD not in required:
                required.append(WAYPOINT_TARGET_FIELD)
            specs.append({
                "type": "function",
                "function": {
                    "name": prim.name,
                    "description": prim.description,
                    "parameters": schema,
                },
            })
        return specs

    # ── Markdown API documentation (for prompt injection) ──

    def api_documentation(self) -> str:
        """
        Render the registry as Python-signature-style markdown.
        Mirrors CaP-Agent0 'API Documentation' box (Figure 7).
        """
        lines = ["# Available primitives", ""]
        for prim in self._prims.values():
            schema = prim.args_schema.model_json_schema()
            props = schema.get("properties", {}) or {}
            required = set(schema.get("required", []) or [])
            sig_parts = []
            for arg_name, arg_info in props.items():
                arg_type = arg_info.get("type", "any")
                marker = "" if arg_name in required else "?"
                sig_parts.append(f"{arg_name}{marker}: {arg_type}")
            sig = ", ".join(sig_parts)
            lines.append(f"## `{prim.name}({sig})`")
            lines.append(f"{prim.description}")
            for arg_name, arg_info in props.items():
                desc = arg_info.get("description", "")
                if desc:
                    lines.append(f"  - **{arg_name}**: {desc}")
            lines.append("")
        return "\n".join(lines)

    # ── Action-string parser (backwards compat with RulePlanner) ──

    _PATTERN = re.compile(r"^\s*([A-Za-z]+)\s*\((.*)\)\s*$")

    def parse_action_string(self, action_string: str) -> PrimitiveCall:
        """
        Parse a tos_base-style action string into a validated PrimitiveCall.
        E.g.:
          "Rotate(90)"        -> PrimitiveCall(name='Rotate', args={'degrees': 90})
          "JumpTo(chair)"     -> PrimitiveCall(name='JumpTo', args={'target': 'chair'})
          "Observe()"         -> PrimitiveCall(name='Observe', args={})
        """
        m = self._PATTERN.match(action_string)
        if not m:
            raise ValueError(f"Cannot parse action string: {action_string!r}")
        name, raw_args = m.group(1), m.group(2).strip()
        prim = self.get(name)

        # Map raw single-positional args to the schema's first field
        args_dict: dict = {}
        if raw_args:
            schema_fields = list(prim.args_schema.model_fields.keys())
            if len(schema_fields) == 1:
                field_name = schema_fields[0]
                # Try int conversion first, then string
                try:
                    args_dict[field_name] = int(raw_args)
                except ValueError:
                    args_dict[field_name] = raw_args
            else:
                # Multiple args: expect "k=v, k=v" syntax (not used by tos_base today)
                for part in raw_args.split(","):
                    if "=" in part:
                        k, v = part.split("=", 1)
                        args_dict[k.strip()] = v.strip()

        # Validate against schema (raises ValidationError on bad args)
        try:
            prim.args_schema.model_validate(args_dict)
        except ValidationError as e:
            raise ValueError(f"Invalid args for {name}: {e}") from e

        return PrimitiveCall(name=name, args=args_dict)

    def to_action_string(self, call: PrimitiveCall) -> str:
        """Convert a structured call back into a tos_base-style action string."""
        prim = self.get(call.name)
        args_obj = prim.args_schema.model_validate(call.args)
        return prim.to_action_string(args_obj)
