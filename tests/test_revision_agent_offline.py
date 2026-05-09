"""
Offline end-to-end test for LLMRevisionAgent using MockLLMClient.

Covers:
  1. Scripted RevisionOutput round-trip
  2. Missing-decision autofill (LLM dropped a conflict -> safe default)
  3. Empty conflicts -> empty decisions, zero LLM call
  4. Complete failure -> all-reduce_confidence safe default
"""

from __future__ import annotations
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from beliefflow.core.schemas import (
    RevisionInput,
    RevisionOutput,
    RevisionDecision,
    ConflictDetail,
    ObjectBeliefSummary,
)
from beliefflow.engine.client import BackboneConfig, ChatMessage
from beliefflow.engine.mock_client import MockLLMClient, _hash_messages
from beliefflow.agents.revision_agent import LLMRevisionAgent, SYSTEM_PROMPT, _format_conflicts


def _cfg() -> BackboneConfig:
    return BackboneConfig(
        name="mock", provider="mock", base_url="mock://local", model_name="mock",
        supports_json_schema=True, supports_tool_calling=True,
    )


def _sample_input() -> RevisionInput:
    return RevisionInput(
        conflicts=[
            ConflictDetail(object_name="chair", conflict_type="position",
                           old_value="[3,4]", new_value="[5,4]", severity="low"),
            ConflictDetail(object_name="red door", conflict_type="position",
                           old_value="[0,5]", new_value="[0,7]", severity="high"),
            ConflictDetail(object_name="sofa", conflict_type="position",
                           old_value="[8,2]", new_value="[8,5]", severity="medium"),
        ],
        current_belief={
            "chair":    ObjectBeliefSummary(position=[3, 4], confidence=0.9, last_seen_step=2),
            "red door": ObjectBeliefSummary(position=[0, 5], confidence=0.95, last_seen_step=3),
            "sofa":     ObjectBeliefSummary(position=[8, 2], confidence=0.8, last_seen_step=1),
        },
        new_observation_summary="Re-scanned room 1; chair and sofa appear moved; red door position also disagrees.",
    )


def _build_hash(rin: RevisionInput) -> str:
    # Replicate LLMRevisionAgent.revise() message construction
    belief_lines = ["Current belief (conflicting objects only):"]
    for c in rin.conflicts:
        b = rin.current_belief.get(c.object_name)
        if b is None:
            belief_lines.append(f"  - {c.object_name}: (not in belief)")
        else:
            belief_lines.append(
                f"  - {c.object_name}: pos={b.position} facing={b.facing} "
                f"conf={b.confidence:.2f} last_seen_step={b.last_seen_step}"
            )
    user = "\n".join([
        _format_conflicts(rin.conflicts),
        "",
        *belief_lines,
        "",
        f"New observation summary: {rin.new_observation_summary}",
    ])
    return _hash_messages([
        ChatMessage(role="system", content=SYSTEM_PROMPT),
        ChatMessage(role="user", content=user),
    ])


def test_scripted_response():
    mock = MockLLMClient(_cfg())
    rin = _sample_input()
    canned = RevisionOutput(decisions=[
        RevisionDecision(object_name="chair",    decision="overwrite",         reasoning="Movable furniture."),
        RevisionDecision(object_name="red door", decision="keep",              reasoning="Structural."),
        RevisionDecision(object_name="sofa",     decision="reduce_confidence", reasoning="Heavy; ambiguous."),
    ])
    mock.register(_build_hash(rin), canned.model_dump_json())

    agent = LLMRevisionAgent(mock)
    out = agent.revise(rin)
    assert len(out.decisions) == 3
    by_name = {d.object_name: d for d in out.decisions}
    assert by_name["chair"].decision == "overwrite"
    assert by_name["red door"].decision == "keep"
    assert by_name["sofa"].decision == "reduce_confidence"
    print("[OK] scripted response: all three decisions correct")


def test_missing_decision_autofill():
    mock = MockLLMClient(_cfg())
    rin = _sample_input()
    # LLM only returns 2 of 3 decisions; the third should be auto-defaulted
    partial = RevisionOutput(decisions=[
        RevisionDecision(object_name="chair",    decision="overwrite", reasoning="Movable."),
        RevisionDecision(object_name="red door", decision="keep",      reasoning="Structural."),
    ])
    mock.register(_build_hash(rin), partial.model_dump_json())

    agent = LLMRevisionAgent(mock)
    out = agent.revise(rin)
    assert len(out.decisions) == 3
    by_name = {d.object_name: d for d in out.decisions}
    assert by_name["sofa"].decision == "reduce_confidence"
    assert "conservative default" in by_name["sofa"].reasoning.lower()
    print("[OK] missing-decision autofill: sofa defaulted to reduce_confidence")


def test_empty_conflicts_noop():
    mock = MockLLMClient(_cfg())
    rin = RevisionInput(conflicts=[], current_belief={}, new_observation_summary="nothing new")
    agent = LLMRevisionAgent(mock)
    out = agent.revise(rin)
    assert out.decisions == []
    # Verify no LLM call was made
    assert len(mock.call_log) == 0
    print("[OK] empty conflicts: no LLM call, empty decisions")


def test_complete_failure_safe_default():
    mock = MockLLMClient(_cfg())
    # Script no response, echo_schema fallback will produce RevisionOutput(decisions=[])
    # -> autofill branch will add reduce_confidence for all 3 inputs.
    rin = _sample_input()
    agent = LLMRevisionAgent(mock)
    out = agent.revise(rin)
    assert len(out.decisions) == 3
    for d in out.decisions:
        assert d.decision == "reduce_confidence"
    print("[OK] complete failure: all three defaulted to reduce_confidence")


if __name__ == "__main__":
    test_scripted_response()
    test_missing_decision_autofill()
    test_empty_conflicts_noop()
    test_complete_failure_safe_default()
    print("\nAll offline RevisionAgent tests passed.")
