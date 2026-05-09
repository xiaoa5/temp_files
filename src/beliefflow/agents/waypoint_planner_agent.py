"""
LLM-backed low-frequency waypoint planner for split planner mode.

Ownership:
  - Decide whether to keep or replace the active waypoint.
  - Do NOT emit primitive actions.
  - Let the harness derive navigation from the chosen waypoint.
"""

from __future__ import annotations

import json
import logging

from ..core.schemas import (
    NAVIGATION_WAYPOINT_TYPES,
    WaypointPlannerInput,
    WaypointPlannerOutput,
)
from ..engine.client import ChatMessage, LLMClientProtocol

logger = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are the low-frequency WAYPOINT planner for a belief-driven spatial explorer.

Your job is to decide whether to KEEP the current waypoint or REPLACE it with a better one.

Ownership:
- You choose the multi-step subgoal only.
- You do NOT choose the next primitive action.
- The harness will convert your waypoint into a room-level navigation plan.
- A separate action planner will choose the immediate action.

Waypoint types:
- door: approach or retry a specific harness door_id. Door ids are structural
  graph identities, not raw visible labels.
- room: navigate toward a specific room id.
- object: use a specific object as a vantage anchor.
- scan: bootstrap or search the current room.

Decision policy:
- Prefer KEEP when the current waypoint is still productive.
- Prefer REPLACE when there is no active waypoint, the harness signals replanning,
  the current room-state changed materially, or a higher-value bridge is obvious.
- In bootstrap_room or search_hidden_frontier, scan/current_room is often the right default.
- When unseen rooms remain and a strong uncrossed bridge exists, prefer a door waypoint.
- If a waypoint is on cooldown, do NOT immediately re-select it unless genuinely new
  evidence appears.

Constraints:
- Call exactly ONE tool.
- If you choose replace_waypoint, set both waypoint_type and waypoint_target.
- Be conservative. Waypoints should change at room-state boundaries, not every step."""

_FALLBACK_HINT = (
    "Return a WaypointPlannerOutput JSON with fields decision, waypoint_type, "
    "waypoint_target, and reasoning. decision must be one of: keep, replace."
)

_WAYPOINT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "keep_waypoint",
            "description": "Keep the current active waypoint because it is still valid.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reasoning": {
                        "type": "string",
                        "description": "Brief reason for keeping the current waypoint.",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "replace_waypoint",
            "description": "Replace the active waypoint with a new low-frequency subgoal.",
            "parameters": {
                "type": "object",
                "properties": {
                    "waypoint_type": {
                        "type": "string",
                        "enum": list(NAVIGATION_WAYPOINT_TYPES),
                        "description": "The new waypoint type: door, room, object, or scan.",
                    },
                    "waypoint_target": {
                        "type": "string",
                        "description": "Concrete waypoint target such as 'door_1', '2', or 'current_room'.",
                    },
                    "reasoning": {
                        "type": "string",
                        "description": "Brief reason for replacing the waypoint.",
                    },
                },
                "required": ["waypoint_type", "waypoint_target"],
            },
        },
    },
]


class LLMWaypointPlannerAgent:
    """LLM waypoint planner. Tool calling primary, schema fallback."""

    def __init__(self, client: LLMClientProtocol, temperature: float = 0.0):
        self.client = client
        self.temperature = temperature

    def _build_user_message(self, pin: WaypointPlannerInput) -> str:
        lines = []
        if pin.task_goal:
            lines.append(f"Goal: {pin.task_goal}")
        lines.append(
            f"step={pin.step} remaining={pin.remaining_steps} "
            f"pos={pin.agent_position} facing={pin.agent_facing} room={pin.agent_room_id}"
        )
        lines.append(f"room_state={pin.room_state}")
        if pin.room_state_reason:
            lines.append(f"room_state_reason: {pin.room_state_reason}")
        if pin.total_rooms is not None:
            lines.append(
                f"room_progress: visited={pin.visited_room_ids} / total={pin.total_rooms}"
            )
        if pin.active_waypoint_type and pin.active_waypoint_target:
            lines.append(
                f"Current waypoint: {pin.active_waypoint_type}:{pin.active_waypoint_target}"
            )
        else:
            lines.append("Current waypoint: (none)")
        if pin.active_waypoint_summary:
            lines.append(pin.active_waypoint_summary)
        if pin.waypoint_replan_reason:
            lines.append(f"Replan trigger: {pin.waypoint_replan_reason}")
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
        if pin.room_door_graph:
            room_graph = "; ".join(
                f"room{k}<->[{','.join(v)}]"
                for k, v in sorted(pin.room_door_graph.items())
            )
            lines.append(f"Connectivity graph (room->door_id): {room_graph}")
        if pin.door_room_graph:
            door_graph = "; ".join(
                f"{door_id}<->[{','.join(str(r) for r in rooms)}]"
                for door_id, rooms in sorted(pin.door_room_graph.items())
            )
            lines.append(f"Connectivity graph (door_id->room): {door_graph}")
        if pin.door_catalog_lines:
            lines.append("Door catalog:")
            for line in pin.door_catalog_lines[:20]:
                lines.append(f"  - {line}")
        if pin.room_gate_graph:
            room_graph = "; ".join(
                f"room{k}<->[{','.join(v)}]"
                for k, v in sorted(pin.room_gate_graph.items())
            )
            lines.append(f"Connectivity graph (room->gate): {room_graph}")
        if pin.gate_room_graph:
            gate_graph = "; ".join(
                f"{g}<->[{','.join(str(r) for r in rooms)}]"
                for g, rooms in sorted(pin.gate_room_graph.items())
            )
            lines.append(f"Connectivity graph (gate->room): {gate_graph}")
        if pin.room_potentials:
            rp = ", ".join(
                f"{('unseen_rooms' if rid == -1 else f'room{rid}')}={pot:.2f}"
                for rid, pot in sorted(pin.room_potentials.items())
            )
            lines.append(f"Room potentials: {rp}")
        if pin.door_potentials:
            dp = ", ".join(f"{door_id}={pot:.2f}" for door_id, pot in sorted(pin.door_potentials.items()))
            lines.append(f"Door potentials: {dp}")
        elif pin.gate_potentials:
            gp = ", ".join(f"{g}={pot:.2f}" for g, pot in sorted(pin.gate_potentials.items()))
            lines.append(f"Gate potentials: {gp}")
        if pin.frontier_hidden:
            lines.append(
                "Frontier hidden: unseen rooms remain but no uncrossed bridge is known."
            )
        if pin.belief_diff_narrative:
            lines.append(f"Previous belief change: {pin.belief_diff_narrative}")
        if pin.runtime_outputs:
            lines.append(f"Previous runtime feedback: {pin.runtime_outputs}")
        lines.append("Choose keep_waypoint or replace_waypoint.")
        return "\n".join(lines)

    def plan(self, pin: WaypointPlannerInput) -> WaypointPlannerOutput:
        messages = [
            ChatMessage(role="system", content=SYSTEM_PROMPT),
            ChatMessage(role="user", content=self._build_user_message(pin)),
        ]

        if self.client.config.supports_tool_calling:
            resp = self.client.complete(
                messages,
                tools=_WAYPOINT_TOOLS,
                temperature=self.temperature,
            )
            out = self._interpret_tool_calls(resp.tool_calls, resp.text or None)
            if out is not None:
                return out
            logger.warning(
                "Waypoint planner tool-calling response had no usable tool call; falling back to schema."
            )

        resp = self.client.complete(
            messages + [ChatMessage(role="system", content=_FALLBACK_HINT)],
            pydantic_schema=WaypointPlannerOutput,
            temperature=self.temperature,
        )
        if isinstance(resp.parsed, WaypointPlannerOutput):
            return self._sanitize_output(resp.parsed, pin)

        logger.error("LLMWaypointPlannerAgent failed; defaulting to keep current waypoint.")
        return self._default_output(pin)

    def _interpret_tool_calls(
        self,
        tool_calls: list[dict] | None,
        fallback_reasoning: str | None,
    ) -> WaypointPlannerOutput | None:
        if not tool_calls:
            return None
        tc = tool_calls[0]
        name = tc.get("name")
        raw_args = tc.get("arguments") or "{}"
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                logger.warning("Waypoint tool args not valid JSON: %r", raw_args)
                return None
        else:
            args = dict(raw_args)
        reasoning = args.get("reasoning") or fallback_reasoning
        if name == "keep_waypoint":
            return WaypointPlannerOutput(decision="keep", reasoning=reasoning)
        if name != "replace_waypoint":
            logger.warning("Unknown waypoint tool %r", name)
            return None
        waypoint_type = str(args.get("waypoint_type") or "")
        waypoint_target = str(args.get("waypoint_target") or "")
        if waypoint_type not in NAVIGATION_WAYPOINT_TYPES or not waypoint_target:
            logger.warning(
                "Invalid waypoint replacement args type=%r target=%r",
                waypoint_type,
                waypoint_target,
            )
            return None
        return WaypointPlannerOutput(
            decision="replace",
            waypoint_type=waypoint_type,
            waypoint_target=waypoint_target,
            reasoning=reasoning,
        )

    def _sanitize_output(
        self,
        out: WaypointPlannerOutput,
        pin: WaypointPlannerInput,
    ) -> WaypointPlannerOutput:
        if out.decision == "replace":
            if out.waypoint_type not in NAVIGATION_WAYPOINT_TYPES or not out.waypoint_target:
                logger.warning("Schema waypoint output invalid; using default waypoint.")
                return self._default_output(pin)
            return out
        return WaypointPlannerOutput(decision="keep", reasoning=out.reasoning)

    @staticmethod
    def _default_output(pin: WaypointPlannerInput) -> WaypointPlannerOutput:
        if pin.active_waypoint_type and pin.active_waypoint_target:
            return WaypointPlannerOutput(decision="keep", reasoning="fallback keep")
        return WaypointPlannerOutput(
            decision="replace",
            waypoint_type="scan",
            waypoint_target="current_room",
            reasoning="fallback scan",
        )
