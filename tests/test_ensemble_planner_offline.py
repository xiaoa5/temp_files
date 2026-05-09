"""
Offline tests for EnsemblePlannerAgent using MockLLMClient.

Each planner has its own MockLLMClient so we can script different votes per
planner and exercise majority, tie-break, and all-fail paths.
"""

from __future__ import annotations
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from beliefflow.core.schemas import PlannerInput, PlannerOutput, ObservedObjectSummary
from beliefflow.engine.client import BackboneConfig, ChatMessage
from beliefflow.engine.mock_client import MockLLMClient, _hash_messages
from beliefflow.engine.registry import PrimitiveRegistry
from beliefflow.agents.planner_agent import LLMPlannerAgent, SYSTEM_PROMPT
from beliefflow.agents.ensemble_planner import EnsemblePlannerAgent


def _sample_input() -> PlannerInput:
    return PlannerInput(
        task_goal="Reach 100% node coverage",
        agent_position=[9, 5],
        agent_facing="east",
        agent_room_id=2,
        step=6,
        remaining_steps=14,
        observed_objects=[
            ObservedObjectSummary(name="sofa", position=[8, 4], room_id=2, is_gate=False, confidence=0.9),
            ObservedObjectSummary(name="blue door", position=[10, 5], room_id=2, is_gate=True, confidence=0.95),
        ],
        unobserved_count=6,
        node_coverage=0.55,
        available_jump_targets=["sofa", "blue door"],
        belief_diff_narrative="Entered room 2.",
        runtime_outputs=None,
    )


def _cfg() -> BackboneConfig:
    return BackboneConfig(
        name="mock", provider="mock", base_url="mock://local", model_name="mock",
        supports_tool_calling=True, supports_json_schema=True,
    )


def _make_planner(tool_name: str, tool_args: dict) -> LLMPlannerAgent:
    mock = MockLLMClient(_cfg())
    registry = PrimitiveRegistry()
    agent = LLMPlannerAgent(mock, registry=registry, temperature=0.5)
    pin = _sample_input()
    msgs = [
        ChatMessage(role="system", content=SYSTEM_PROMPT),
        ChatMessage(role="user", content=agent._build_user_message(pin)),
    ]
    hk = _hash_messages(msgs)
    mock.register_tool_call(hk, tool_name, tool_args)
    return agent


def test_majority_vote():
    # 2 vote JumpTo(blue door), 1 votes JumpTo(sofa) -> winner = blue door
    p1 = _make_planner("JumpTo", {"target": "blue door"})
    p2 = _make_planner("JumpTo", {"target": "blue door"})
    p3 = _make_planner("JumpTo", {"target": "sofa"})
    ensemble = EnsemblePlannerAgent([p1, p2, p3], parallel=False)

    out = ensemble.plan(_sample_input())
    assert out.action == "JumpTo(blue door)", f"got {out.action}"
    assert "vote=" in (out.reasoning or "")
    assert ensemble.last_primitive_call is not None
    assert ensemble.last_primitive_call.name == "JumpTo"
    assert ensemble.last_primitive_call.args == {"target": "blue door"}
    assert len(ensemble.last_votes) == 3
    print(f"[OK] majority: {out.action} | reasoning={out.reasoning}")


def test_tie_break_by_earliest_index():
    # 1:Rotate(90) 2:JumpTo(sofa) 3:Rotate(90) 4:JumpTo(sofa) -> 2-2 tie
    # Earliest voter for Rotate(90) is index 0; for JumpTo(sofa) is index 1
    # -> winner should be Rotate(90)
    p1 = _make_planner("Rotate", {"degrees": 90})
    p2 = _make_planner("JumpTo", {"target": "sofa"})
    p3 = _make_planner("Rotate", {"degrees": 90})
    p4 = _make_planner("JumpTo", {"target": "sofa"})
    ensemble = EnsemblePlannerAgent([p1, p2, p3, p4], parallel=False)

    out = ensemble.plan(_sample_input())
    assert out.action == "Rotate(90)", f"tie-break failed: {out.action}"
    print(f"[OK] tie-break by earliest index: {out.action}")


def test_parallel_execution_matches_sequential():
    p1 = _make_planner("JumpTo", {"target": "blue door"})
    p2 = _make_planner("JumpTo", {"target": "blue door"})
    p3 = _make_planner("JumpTo", {"target": "sofa"})
    ensemble = EnsemblePlannerAgent([p1, p2, p3], parallel=True)

    out = ensemble.plan(_sample_input())
    assert out.action == "JumpTo(blue door)"
    assert len(ensemble.last_votes) == 3
    # Every vote should have been recorded
    assert all(v is not None for v in ensemble.last_votes)
    print(f"[OK] parallel execution: {out.action}")


def test_from_client_factory():
    mock = MockLLMClient(_cfg())
    registry = PrimitiveRegistry()
    ensemble = EnsemblePlannerAgent.from_client(mock, n=3, registry=registry)
    assert len(ensemble.planners) == 3
    # Diverse temperatures required for ensemble diversity
    temps = [p.temperature for p in ensemble.planners]
    assert len(set(temps)) > 1, f"temperatures must be diverse: {temps}"
    assert all(t > 0 for t in temps), f"temps must be > 0: {temps}"
    print(f"[OK] from_client factory: n=3 temps={temps}")


if __name__ == "__main__":
    test_majority_vote()
    test_tie_break_by_earliest_index()
    test_parallel_execution_matches_sequential()
    test_from_client_factory()
    print("\nAll offline EnsemblePlannerAgent tests passed.")
