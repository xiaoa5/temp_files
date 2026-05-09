"""
LLM-backed high-frequency action planner for split planner mode.

Ownership:
  - Consume local observation + harness navigation plan.
  - Emit exactly one primitive action and honest expected-evidence flags.
  - Do NOT update the waypoint.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

from ..core.schemas import (
    ActionPlannerInput,
    ActionPlannerOutput,
    ExpectedEvidence,
    ObservedObjectSummary,
)
from ..engine.client import ChatMessage, LLMClientProtocol
from ..engine.registry import (
    EXPECT_NEW_OBJECTS_FIELD,
    EXPECT_ROOM_CHANGE_FIELD,
    PrimitiveCall,
    PrimitiveRegistry,
)

logger = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are the ACTION planner of a belief-driven spatial explorer.

Your job is to choose the ONE primitive action that best advances the current
waypoint under the harness-provided navigation plan.

Ownership:
- The waypoint is already chosen.
- The harness already derived the room-level navigation plan.
- You only choose the immediate primitive action.

How to use the navigation plan:
- status_summary explains the current harness mode.
- preferred_exit_door_id is the structural bridge target.
- preferred_exit_label is the visible local anchor to use in JumpTo(...) when available.
- target_room_id and room_path describe the room-level route, not the exact action.
- If the preferred exit label or target object is visible, JumpTo it.
- If the target is not visible, Rotate or MoveForward to reveal it.

Action primitives:
- Rotate(90/-90/180): re-orient to scan for the next local bridge.
- JumpTo(target): jump to a visible object or gate.
- MoveForward(): probe a blind spot or advance in current room.
- Observe(): re-observe without moving. Rarely useful alone.
- Term(): terminate only when the episode is effectively done or budget is gone.

Constraints:
- Call exactly ONE tool.
- Do NOT emit waypoint fields.
- Fill expect_room_change and expect_new_objects honestly."""

_FALLBACK_HINT = (
    "Return an ActionPlannerOutput JSON with fields action, expected "
    "(object with booleans room_change and new_objects), and reasoning. "
    "action must be one of: Rotate(90), Rotate(-90), Rotate(180), "
    "JumpTo(<target>), MoveForward(), Observe(), Query(<name>), Term()."
)


class LLMActionPlannerAgent:
    """LLM action planner for split planner mode."""

    def __init__(
        self,
        client: LLMClientProtocol,
        registry: Optional[PrimitiveRegistry] = None,
        temperature: float = 0.0,
    ):
        self.client = client
        self.registry = registry or PrimitiveRegistry()
        self.temperature = temperature
        self.last_primitive_call: Optional[PrimitiveCall] = None

    @staticmethod
    def _summarize_object(obj: ObservedObjectSummary) -> str:
        parts = [obj.name]
        if obj.is_gate:
            parts.append("[gate]")
        if obj.position:
            parts.append(f"@{obj.position}")
        if obj.room_id is not None:
            parts.append(f"room={obj.room_id}")
        parts.append(f"conf={obj.confidence:.2f}")
        return " ".join(parts)

    def _build_user_message(self, pin: ActionPlannerInput) -> str:
        lines = []
        if pin.task_goal:
            lines.append(f"Goal: {pin.task_goal}")
        lines.append(
            f"step={pin.step} remaining={pin.remaining_steps} "
            f"pos={pin.agent_position} facing={pin.agent_facing} room={pin.agent_room_id}"
        )
        lines.append(f"room_state={pin.room_state}")
        if pin.active_waypoint_type and pin.active_waypoint_target:
            lines.append(
                f"Active waypoint: {pin.active_waypoint_type}:{pin.active_waypoint_target}"
            )
        if pin.active_waypoint_summary:
            lines.append(pin.active_waypoint_summary)
        if pin.navigation_plan is not None:
            nav = pin.navigation_plan
            lines.append(
                "Navigation plan: "
                f"mode={nav.mode} current_room={nav.current_room_id} "
                f"target_room={nav.target_room_id} target_door={nav.target_door_id} "
                f"target_label={nav.target_door_label} next_room={nav.next_room_id} "
                f"preferred_exit={nav.preferred_exit_door_id} "
                f"preferred_exit_label={nav.preferred_exit_label}"
            )
            if nav.room_path:
                lines.append(f"Navigation room path: {nav.room_path}")
            if nav.status_summary:
                lines.append(f"Navigation summary: {nav.status_summary}")
            if nav.invalid_reason:
                lines.append(f"Navigation invalid_reason: {nav.invalid_reason}")
        if pin.door_catalog_lines:
            lines.append("Door catalog:")
            for line in pin.door_catalog_lines[:20]:
                lines.append(f"  - {line}")
        if pin.observed_objects:
            lines.append("Observed objects in current belief:")
            for obj in pin.observed_objects[:30]:
                lines.append(f"  - {self._summarize_object(obj)}")
        if pin.available_jump_targets:
            lines.append(f"JumpTo targets currently in FOV: {', '.join(pin.available_jump_targets)}")
        else:
            lines.append("JumpTo targets currently in FOV: (none)")
        if pin.known_uncrossed_doors:
            lines.append(f"Known uncrossed doors: {', '.join(pin.known_uncrossed_doors)}")
        elif pin.known_uncrossed_gates:
            lines.append(f"Known uncrossed gates: {', '.join(pin.known_uncrossed_gates)}")
        if pin.doors_on_cooldown:
            lines.append("Doors on cooldown: " + ", ".join(pin.doors_on_cooldown))
        elif pin.gates_on_cooldown:
            lines.append("Gates on cooldown: " + ", ".join(pin.gates_on_cooldown))
        if pin.waypoints_on_cooldown:
            lines.append("Waypoints on cooldown: " + ", ".join(pin.waypoints_on_cooldown))
        if pin.loop_detected:
            lines.append("Loop detected: yes")
        if pin.loop_summary:
            lines.append(f"Loop summary: {pin.loop_summary}")
        if pin.belief_diff_narrative:
            lines.append(f"Previous belief change: {pin.belief_diff_narrative}")
        if pin.runtime_outputs:
            lines.append(f"Previous runtime feedback: {pin.runtime_outputs}")
        lines.append("Choose ONE action and set honest expected evidence.")
        return "\n".join(lines)

    def plan(self, pin: ActionPlannerInput) -> ActionPlannerOutput:
        messages = [
            ChatMessage(role="system", content=SYSTEM_PROMPT),
            ChatMessage(role="user", content=self._build_user_message(pin)),
        ]

        if self.client.config.supports_tool_calling:
            resp = self.client.complete(
                messages,
                tools=self.registry.tool_specs(
                    include_expected_fields=True,
                    include_waypoint_fields=False,
                ),
                temperature=self.temperature,
            )
            call, expected = self._interpret_tool_calls(resp.tool_calls)
            if call is not None:
                self.last_primitive_call = call
                return ActionPlannerOutput(
                    action=self.registry.to_action_string(call),
                    expected=expected,
                    reasoning=(resp.text or None),
                )
            logger.warning(
                "Action planner tool-calling response had no usable tool call; falling back to schema."
            )

        resp = self.client.complete(
            messages + [ChatMessage(role="system", content=_FALLBACK_HINT)],
            pydantic_schema=ActionPlannerOutput,
            temperature=self.temperature,
        )
        if isinstance(resp.parsed, ActionPlannerOutput):
            try:
                self.last_primitive_call = self.registry.parse_action_string(resp.parsed.action)
            except Exception as e:
                logger.warning("Action planner emitted unparseable action %r: %s", resp.parsed.action, e)
                self.last_primitive_call = None
            return resp.parsed

        logger.error("LLMActionPlannerAgent failed; defaulting to Observe().")
        self.last_primitive_call = PrimitiveCall(name="Observe", args={})
        return ActionPlannerOutput(action="Observe()", reasoning="LLM action planner failure fallback")

    def _interpret_tool_calls(
        self,
        tool_calls: list[dict] | None,
    ) -> tuple[Optional[PrimitiveCall], ExpectedEvidence]:
        default_expected = ExpectedEvidence()
        if not tool_calls:
            return None, default_expected
        tc = tool_calls[0]
        name = tc.get("name")
        raw_args = tc.get("arguments") or "{}"
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                logger.warning("Action tool args not valid JSON: %r", raw_args)
                return None, default_expected
        else:
            args = dict(raw_args)
        room_change = bool(args.pop(EXPECT_ROOM_CHANGE_FIELD, False))
        new_objects = bool(args.pop(EXPECT_NEW_OBJECTS_FIELD, False))
        expected = ExpectedEvidence(room_change=room_change, new_objects=new_objects)
        if name not in self.registry.names():
            logger.warning("Action planner called unknown primitive %r", name)
            return None, expected
        try:
            prim = self.registry.get(name)
            prim.args_schema.model_validate(args)
        except Exception as e:
            logger.warning("Action tool call %s has invalid args %r: %s", name, args, e)
            return None, expected
        return PrimitiveCall(name=name, args=args), expected
