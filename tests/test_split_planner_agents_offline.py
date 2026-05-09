from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from beliefflow.agents.action_planner_agent import (
    LLMActionPlannerAgent,
    SYSTEM_PROMPT as ACTION_SYSTEM_PROMPT,
)
from beliefflow.agents.waypoint_planner_agent import (
    LLMWaypointPlannerAgent,
    SYSTEM_PROMPT as WAYPOINT_SYSTEM_PROMPT,
)
from beliefflow.core.schemas import (
    ActionPlannerInput,
    ObservedObjectSummary,
    WaypointPlannerInput,
)
from beliefflow.core.state import NavigationPlan
from beliefflow.engine.client import BackboneConfig, ChatMessage
from beliefflow.engine.mock_client import MockLLMClient, _hash_messages
from beliefflow.engine.registry import PrimitiveRegistry


def _cfg(*, tool_calling: bool, json_schema: bool) -> BackboneConfig:
    return BackboneConfig(
        name="mock",
        provider="mock",
        base_url="mock://local",
        model_name="mock",
        supports_tool_calling=tool_calling,
        supports_json_schema=json_schema,
    )


def test_waypoint_planner_tool_calling_path():
    mock = MockLLMClient(_cfg(tool_calling=True, json_schema=True))
    agent = LLMWaypointPlannerAgent(mock)
    pin = WaypointPlannerInput(
        step=4,
        remaining_steps=16,
        agent_position=[4, 4],
        agent_facing="north",
        agent_room_id=1,
        room_state="navigate_to_room",
        room_state_reason="A bridge door should dominate.",
        visited_room_ids=[1],
        total_rooms=2,
        known_uncrossed_gates=["blue door"],
        gate_potentials={"blue door": 1.0},
    )
    msgs = [
        ChatMessage(role="system", content=WAYPOINT_SYSTEM_PROMPT),
        ChatMessage(role="user", content=agent._build_user_message(pin)),
    ]
    mock.register_tool_call(
        _hash_messages(msgs),
        "replace_waypoint",
        {"waypoint_type": "door", "waypoint_target": "blue door"},
    )

    out = agent.plan(pin)
    assert out.decision == "replace"
    assert out.waypoint_type == "door"
    assert out.waypoint_target == "blue door"


def test_action_planner_tool_calling_path():
    mock = MockLLMClient(_cfg(tool_calling=True, json_schema=True))
    registry = PrimitiveRegistry()
    agent = LLMActionPlannerAgent(mock, registry=registry)
    pin = ActionPlannerInput(
        step=5,
        remaining_steps=15,
        agent_position=[4, 4],
        agent_facing="east",
        agent_room_id=1,
        room_state="navigate_to_room",
        observed_objects=[
            ObservedObjectSummary(
                name="blue door",
                position=[5, 4],
                room_id=1,
                is_gate=True,
                confidence=0.95,
            )
        ],
        available_jump_targets=["blue door"],
        active_waypoint_type="door",
        active_waypoint_target="blue door",
        navigation_plan=NavigationPlan(
            mode="navigate_to_room",
            current_room_id=1,
            target_door_id="blue door",
            preferred_exit_door_id="blue door",
            status_summary="Follow the bridge door.",
        ),
    )
    msgs = [
        ChatMessage(role="system", content=ACTION_SYSTEM_PROMPT),
        ChatMessage(role="user", content=agent._build_user_message(pin)),
    ]
    mock.register_tool_call(
        _hash_messages(msgs),
        "JumpTo",
        {
            "target": "blue door",
            "expect_room_change": True,
            "expect_new_objects": True,
        },
    )

    out = agent.plan(pin)
    assert out.action == "JumpTo(blue door)"
    assert out.expected.room_change is True
    assert out.expected.new_objects is True
    assert agent.last_primitive_call is not None
    assert agent.last_primitive_call.name == "JumpTo"


def test_action_planner_user_message_includes_navigation_and_door_context():
    agent = LLMActionPlannerAgent(MockLLMClient(_cfg(tool_calling=True, json_schema=True)))
    pin = ActionPlannerInput(
        step=9,
        remaining_steps=11,
        agent_position=[6, 6],
        agent_facing="east",
        agent_room_id=2,
        room_state="navigate_to_room",
        observed_objects=[
            ObservedObjectSummary(
                name="green door",
                position=[7, 6],
                room_id=2,
                is_gate=True,
                confidence=0.9,
            )
        ],
        available_jump_targets=["green door"],
        active_waypoint_type="door",
        active_waypoint_target="door_2",
        active_waypoint_summary="Active waypoint: door:door_2 (age=5, progress=1, stalled=2)",
        navigation_plan=NavigationPlan(
            mode="navigate_to_room",
            current_room_id=2,
            target_room_id=4,
            target_door_id="door_2",
            target_door_label="green door",
            next_room_id=4,
            preferred_exit_door_id="door_2",
            preferred_exit_label="green door",
            status_summary="Room 2 should transition through green door toward room 4. Keep local bridge pursuit active.",
        ),
        door_catalog_lines=[
            "door_2: labels=[green door] rooms=[2,4] status=resolved visible_anchor=green door",
            "door_9: labels=[blue door] rooms=[1,3] status=resolved visible_anchor=blue door",
        ],
        belief_diff_narrative="Agent rotated from facing north to facing east. Newly observed: green door, chair. Node coverage +4%. Lost from FOV: lamp.",
    )

    msg = agent._build_user_message(pin)

    assert "Navigation plan:" in msg
    assert "Navigation summary:" in msg
    assert "Door catalog:" in msg
    assert "door_2: labels=[green door]" in msg
    assert "door_9: labels=[blue door]" in msg
    assert "Previous belief change:" in msg
    assert "Lost from FOV: lamp." in msg


def test_waypoint_planner_schema_fallback_path():
    mock = MockLLMClient(_cfg(tool_calling=False, json_schema=True))
    agent = LLMWaypointPlannerAgent(mock)
    pin = WaypointPlannerInput(
        step=0,
        remaining_steps=20,
        agent_position=[0, 0],
        agent_facing="north",
        agent_room_id=1,
        room_state="bootstrap_room",
    )
    msgs = [
        ChatMessage(role="system", content=WAYPOINT_SYSTEM_PROMPT),
        ChatMessage(role="user", content=agent._build_user_message(pin)),
        ChatMessage(
            role="system",
            content=(
                "Return a WaypointPlannerOutput JSON with fields decision, waypoint_type, "
                "waypoint_target, and reasoning. decision must be one of: keep, replace."
            ),
        ),
    ]
    mock.register(
        _hash_messages(msgs),
        '{"decision":"replace","waypoint_type":"scan","waypoint_target":"current_room","reasoning":"bootstrap"}',
    )

    out = agent.plan(pin)
    assert out.decision == "replace"
    assert out.waypoint_type == "scan"
    assert out.waypoint_target == "current_room"
