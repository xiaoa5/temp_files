"""
LLM-backed PlannerAgent.

Same interface as rules.planner.RulePlanner (PlannerInput -> PlannerOutput).

PRIMARY path: native tool calling via OpenAI-style `tools=[...]`.
  - CaP-Agent0 Figure 7 'Parallel Query' → 'Candidate Code' equivalent
  - Gemma 4's --tool-call-parser gemma4 handles the response natively
  - Phase 2 smoke test t4 proved this uses ~3× fewer tokens than JSON schema
    (16 completion tok vs 46), and sidesteps the known vLLM+Gemma4 bug where
    `enable_thinking` pollutes `content` when combined with response_format.

FALLBACK path: response_format=json_schema with PlannerOutput.
  - Used when the backbone reports `supports_tool_calling=False` (e.g. GLM-4.7-Flash).
  - Also used when tool calling returns no tool_calls block (some models emit
    a text-only reply). LLMClient retry loop will catch parse failures.

The agent emits a tos_base-style action string in PlannerOutput.action
(e.g. "JumpTo(blue door)") so downstream Executor + RulePlanner logs stay
format-compatible. The structured PrimitiveCall is available on
`last_primitive_call` for callers that want to skip the string roundtrip.
"""

from __future__ import annotations
import json
import logging
from typing import Optional

from ..core.schemas import (
    PlannerInput,
    PlannerOutput,
    ExpectedEvidence,
    ObservedObjectSummary,
)
from ..engine.client import LLMClientProtocol, ChatMessage
from ..engine.registry import (
    PrimitiveRegistry,
    PrimitiveCall,
    EXPECT_ROOM_CHANGE_FIELD,
    EXPECT_NEW_OBJECTS_FIELD,
    WAYPOINT_TYPE_FIELD,
    WAYPOINT_TARGET_FIELD,
)

logger = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are the PLAN stage of a belief-driven spatial explorer.

Choose the ONE action most likely to improve belief coverage in a partially
observed 2D environment.

How to decide:
1. Read the exploration potentials. Higher numbers = more worth exploring.
2. Pick the action that moves toward the highest-potential room or gate.
3. Fill two bools honestly: expect_room_change and expect_new_objects.
   The harness compares your prediction against reality to update beliefs.

Reading the numbers:
- Room potentials [0-1]: higher = more undiscovered content. 0 = fully explored.
  "unseen_rooms=1.0" means rooms you have never visited still exist.
- Gate potentials [0-1]: 1.0 = never tried (pure frontier). 0.0 = crossed.
  Mid values = tried but unresolved. Prefer higher-potential gates.
- The room-gate graph is an undirected connectivity sketch:
  room r <-> gate g means the harness has evidence that gate g is connected
  to room r. Use it to reason about backtracking and bridge rooms.
- Object confidence in observed list: lower confidence = less certain position.

Action primitives:
- Rotate(90/-90/180): turn to scan a new direction. Cheap.
- JumpTo(target): teleport to a visible object/gate. Use for gates with high potential.
- MoveForward(): walk to midpoint toward wall ahead. Use to probe blind spots.
- Observe(): re-observe without moving. Rarely useful alone.
- Term(): terminate episode. Use when coverage is high or budget is nearly gone.

Waypoint (subgoal):
- Every action must declare a waypoint: your current multi-step subgoal.
- waypoint_type: gate (reach a gate), room (enter a room), object (reach an object), scan (local scan).
- waypoint_target: the specific target name/id (e.g. "red door", "2", "cabinet", "current_room").
- The primitive and waypoint are allowed to differ: e.g. JumpTo(red door) can serve waypoint room 2.
- Waypoint progress is strict:
  - room waypoints progress only when you actually enter the target room.
  - gate waypoints progress only when that gate is actually crossed, or the attempt reveals new evidence.
  - rotating in place without new evidence does not advance a scan waypoint.
- The harness tracks whether you are making progress toward your declared waypoint.
  If you stall for 3+ steps, the harness will force you to pick a new waypoint.
- Waypoints on cooldown recently failed. Do not immediately re-select them
  unless there is genuinely new evidence that changes the situation.
- If the harness provides a recommended waypoint, treat it as the default
  high-priority subgoal unless current local evidence clearly contradicts it.
- If the harness provides a recommended next hop, treat it as the immediate
  bridge toward the higher-level waypoint. Prefer primitives that directly
  advance that next hop.

Constraints:
- Call exactly ONE tool per turn.
- If last_gate_crossed is X, do NOT JumpTo(X) this turn.
- Be honest with expect_room_change and expect_new_objects.
  Wrong predictions update beliefs — which is fine if honest.
  Systematically wrong predictions cause the harness to lower potentials faster."""


# Structured fallback schema (when backbone has no tool calling).
# Kept minimal to stay under the Chinese-unclosed-JSON bug threshold.
_FALLBACK_ACTION_ENUM_HINT = (
    "action must be one of: Rotate(90), Rotate(-90), Rotate(180), "
    "JumpTo(<target>), MoveForward(), Observe(), Query(<name>), Term()."
)


class LLMPlannerAgent:
    """LLM planner. Tool calling primary, schema fallback."""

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

    # ── Prompt assembly ─────────────────────────────────────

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

    def _build_user_message(self, pin: PlannerInput) -> str:
        lines = []
        if pin.task_goal:
            lines.append(f"Goal: {pin.task_goal}")
        lines.append(
            f"step={pin.step} remaining={pin.remaining_steps} "
            f"pos={pin.agent_position} facing={pin.agent_facing} "
            f"room={pin.agent_room_id}"
        )
        if pin.total_rooms is not None:
            lines.append(
                f"room_progress: visited={pin.visited_room_ids} / total={pin.total_rooms}"
            )
        lines.append(
            f"node_coverage={pin.node_coverage:.2f} "
            f"unobserved_count={pin.unobserved_count}"
        )
        if pin.observed_objects:
            lines.append("Observed objects in current belief:")
            for obj in pin.observed_objects[:30]:  # cap to keep prompt bounded
                lines.append(f"  - {self._summarize_object(obj)}")
        if pin.available_jump_targets:
            lines.append(f"JumpTo targets currently in FOV: {', '.join(pin.available_jump_targets)}")
        else:
            lines.append("JumpTo targets currently in FOV: (none)")
        if pin.last_gate_crossed:
            lines.append(
                f"ANTI-OSCILLATION: do NOT JumpTo('{pin.last_gate_crossed}') this "
                f"turn (you just crossed it). Any OTHER action is allowed, "
                f"including JumpTo on a different gate in the current FOV."
            )
        if pin.known_uncrossed_gates:
            lines.append(
                f"KNOWN UNCROSSED GATES (high priority backtrack targets): "
                f"{', '.join(pin.known_uncrossed_gates)}"
            )
        if pin.gates_on_cooldown:
            lines.append(
                "Gates on cooldown (temporarily avoid immediate re-try unless strongly justified): "
                + ", ".join(pin.gates_on_cooldown)
            )
        if pin.gates_seen_per_room:
            rg = "; ".join(
                f"room{k}=[{','.join(v)}]" for k, v in sorted(pin.gates_seen_per_room.items())
            )
            lines.append(f"Gates observed per visited room: {rg}")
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
        if pin.recent_actions:
            lines.append(f"Recent actions: {' -> '.join(pin.recent_actions)}")
        if pin.recent_positions:
            rp = " -> ".join(f"({p[0]},{p[1]})" for p in pin.recent_positions)
            lines.append(f"Recent positions: {rp}")
        if pin.loop_detected:
            lines.append("LOOP DETECTED: yes")
            if pin.loop_summary:
                lines.append(f"Loop summary: {pin.loop_summary}")
        if pin.rooms_step_counts:
            rs = ", ".join(f"room{k}={v}" for k, v in sorted(pin.rooms_step_counts.items()))
            lines.append(f"Rooms step budget spent: {rs}")
        if pin.belief_diff_narrative:
            lines.append(f"Previous step belief change: {pin.belief_diff_narrative}")
        if pin.runtime_outputs:
            lines.append(f"Previous step runtime feedback: {pin.runtime_outputs}")
        # ── Exploration potential (intuition field) ──
        # Compact per-instance potentials: higher = more worth exploring.
        if pin.room_potentials:
            rp_parts = []
            for rid, pot in sorted(pin.room_potentials.items()):
                if rid == -1:
                    rp_parts.append(f"unseen_rooms={pot:.1f}")
                else:
                    rp_parts.append(f"room{rid}={pot:.2f}")
            lines.append(f"Exploration potential (rooms): {', '.join(rp_parts)}")
        if pin.gate_potentials:
            gp_parts = [f"{g}={p:.2f}" for g, p in sorted(pin.gate_potentials.items())]
            lines.append(f"Exploration potential (gates): {', '.join(gp_parts)}")

        if pin.frontier_hidden:
            lines.append(
                "FRONTIER HIDDEN: unseen rooms exist but ALL known gates are "
                "already crossed. The gate to the unseen room has NOT been found "
                "yet. Do NOT keep retrying known gates. Instead explore room "
                "interiors with Rotate and MoveForward to discover the hidden gate."
            )
        # ── Waypoint state ──
        if pin.recommended_waypoint_type and pin.recommended_waypoint_target:
            rec = (
                f"HARNESS WAYPOINT RECOMMENDATION: "
                f"{pin.recommended_waypoint_type}:{pin.recommended_waypoint_target}"
            )
            if pin.recommended_waypoint_reason:
                rec += f" - {pin.recommended_waypoint_reason}"
            lines.append(rec)
        if pin.recommended_next_hop_type and pin.recommended_next_hop_target:
            hop = (
                f"HARNESS NEXT-HOP RECOMMENDATION: "
                f"{pin.recommended_next_hop_type}:{pin.recommended_next_hop_target}"
            )
            if pin.recommended_next_hop_reason:
                hop += f" - {pin.recommended_next_hop_reason}"
            lines.append(hop)
        if pin.active_waypoint_summary:
            lines.append(pin.active_waypoint_summary)
        if pin.waypoint_stall_warning:
            lines.append(pin.waypoint_stall_warning)
        if pin.waypoints_on_cooldown:
            lines.append(
                "Waypoints on cooldown (recently failed; avoid immediate re-selection): "
                + ", ".join(pin.waypoints_on_cooldown)
            )
        lines.append(
            "Choose ONE action. Set expect_room_change, expect_new_objects, waypoint_type, and waypoint_target."
        )
        return "\n".join(lines)

    # ── Public interface ────────────────────────────────────

    def plan(self, pin: PlannerInput) -> PlannerOutput:
        messages = [
            ChatMessage(role="system", content=SYSTEM_PROMPT),
            ChatMessage(role="user", content=self._build_user_message(pin)),
        ]

        # ── Path A: native tool calling ──
        if self.client.config.supports_tool_calling:
            tools = self.registry.tool_specs()
            resp = self.client.complete(
                messages,
                tools=tools,
                temperature=self.temperature,
            )
            call, expected, wp_type, wp_target = self._interpret_tool_calls(resp.tool_calls)
            if call is not None:
                self.last_primitive_call = call
                action_str = self.registry.to_action_string(call)
                return PlannerOutput(
                    action=action_str,
                    reasoning=(resp.text or None),
                    expected=expected,
                    waypoint_type=wp_type,
                    waypoint_target=wp_target,
                )
            logger.warning(
                "Tool-calling backbone returned no tool_calls; falling back to schema path. "
                "text=%r", (resp.text or "")[:200],
            )

        # ── Path B: structured PlannerOutput via response_format (with retry) ──
        # Append an API hint so a schema-only backbone still knows the action grammar.
        messages_fallback = messages + [
            ChatMessage(
                role="system",
                content=(
                    "Return a PlannerOutput JSON with fields `action` and `expected` "
                    "(object with booleans `room_change` and `new_objects`). "
                    + _FALLBACK_ACTION_ENUM_HINT
                ),
            )
        ]
        resp = self.client.complete(
            messages_fallback,
            pydantic_schema=PlannerOutput,
            temperature=self.temperature,
        )
        if isinstance(resp.parsed, PlannerOutput):
            # Try to validate the action string against the registry so the
            # verifier layer can reject hallucinated actions early.
            try:
                self.last_primitive_call = self.registry.parse_action_string(resp.parsed.action)
            except Exception as e:
                logger.warning("Planner emitted unparseable action %r: %s", resp.parsed.action, e)
                self.last_primitive_call = None
            return resp.parsed

        # Complete failure: emit a safe default (Observe) so FSM can continue.
        logger.error("LLMPlannerAgent: both tool calling and schema paths failed; defaulting to Observe()")
        self.last_primitive_call = PrimitiveCall(name="Observe", args={})
        return PlannerOutput(action="Observe()", reasoning="LLM planner failure fallback")

    # ── Helpers ─────────────────────────────────────────────

    def _interpret_tool_calls(
        self, tool_calls: Optional[list[dict]]
    ) -> tuple[Optional[PrimitiveCall], ExpectedEvidence, str, str]:
        """Returns (call, expected_evidence, waypoint_type, waypoint_target)."""
        default_expected = ExpectedEvidence()
        if not tool_calls:
            return None, default_expected, "scan", "current_room"
        tc = tool_calls[0]
        name = tc.get("name")
        raw_args = tc.get("arguments") or "{}"
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                logger.warning("Tool call arguments not valid JSON: %r", raw_args)
                return None, default_expected, "scan", "current_room"
        else:
            args = dict(raw_args)
        # Pop the two Bayesian prediction bools before primitive validation.
        room_change = bool(args.pop(EXPECT_ROOM_CHANGE_FIELD, False))
        new_objects = bool(args.pop(EXPECT_NEW_OBJECTS_FIELD, False))
        expected = ExpectedEvidence(room_change=room_change, new_objects=new_objects)
        # Pop waypoint fields before primitive validation.
        wp_type = args.pop(WAYPOINT_TYPE_FIELD, "scan")
        if wp_type not in ("gate", "room", "object", "scan"):
            wp_type = "scan"
        wp_target = str(args.pop(WAYPOINT_TARGET_FIELD, "current_room"))
        if name not in self.registry.names():
            logger.warning("LLM called unknown primitive %r; known: %s", name, self.registry.names())
            return None, expected, wp_type, wp_target
        # Validate args against primitive schema
        try:
            prim = self.registry.get(name)
            prim.args_schema.model_validate(args)
        except Exception as e:
            logger.warning("Tool call %s has invalid args %r: %s", name, args, e)
            return None, expected, wp_type, wp_target
        return PrimitiveCall(name=name, args=args), expected, wp_type, wp_target
