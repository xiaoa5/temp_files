"""
Offline end-to-end test for LLMParserAgent using MockLLMClient.

Verifies:
  1. The mock client receives the ParserOutput pydantic schema (native
     json-schema path would be exercised on a real backbone).
  2. A scripted JSON response is correctly parsed into a ParserOutput.
  3. Fallback (no script, echo_schema) returns a valid empty ParserOutput.
"""

from __future__ import annotations
import json
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from beliefflow.core.schemas import ParserInput, ParserOutput, VisibleObject
from beliefflow.engine.client import BackboneConfig
from beliefflow.engine.mock_client import MockLLMClient
from beliefflow.agents.parser_agent import LLMParserAgent


def _cfg() -> BackboneConfig:
    return BackboneConfig(
        name="mock",
        provider="mock",
        base_url="mock://local",
        model_name="mock",
        supports_json_schema=True,
        supports_tool_calling=True,
    )


def _sample_input() -> ParserInput:
    return ParserInput(
        raw_observation=(
            "You see a chair at near distance on your front-left. "
            "You see a red door on north wall at mid distance on your front."
        ),
        agent_position=[5, 5],
        agent_facing=[0, 1],
        agent_facing_name="north",
    )


def test_scripted_response_parses():
    mock = MockLLMClient(_cfg())
    canned = ParserOutput(
        visible_objects=[
            VisibleObject(name="chair", ego_dir="front-left", dist="near",
                          facing=None, is_gate=False),
            VisibleObject(name="red door", ego_dir="front", dist="mid distance",
                          facing="on north wall", is_gate=True),
        ],
        no_objects_visible=False,
    )
    # Register by content hash: easiest path is to register as the default
    # fallback by matching the actual hash. Simpler: use echo_schema with a
    # pre-seeded instance via register_pydantic keyed on an explicit probe.
    # The agent doesn't pass probe, so instead we monkey-patch the script to
    # match the hash that will be computed.
    from beliefflow.engine.mock_client import _hash_messages
    from beliefflow.engine.client import ChatMessage
    from beliefflow.agents.parser_agent import SYSTEM_PROMPT

    pin = _sample_input()
    user = (
        f"Agent position: {pin.agent_position}\n"
        f"Agent facing: {pin.agent_facing_name} {pin.agent_facing}\n"
        f"Raw observation:\n{pin.raw_observation}\n\n"
        f"Return a ParserOutput JSON object."
    )
    msgs = [ChatMessage("system", SYSTEM_PROMPT), ChatMessage("user", user)]
    hk = _hash_messages(msgs)
    mock.register(hk, canned.model_dump_json())

    agent = LLMParserAgent(mock)
    out = agent.parse(pin)

    assert isinstance(out, ParserOutput)
    assert len(out.visible_objects) == 2
    assert out.visible_objects[0].name == "chair"
    assert out.visible_objects[1].is_gate is True
    assert mock.call_log[-1]["pydantic_schema"] == "ParserOutput"
    print("[OK] scripted response parses into ParserOutput")


def test_echo_schema_fallback():
    mock = MockLLMClient(_cfg())
    agent = LLMParserAgent(mock)
    out = agent.parse(_sample_input())
    assert isinstance(out, ParserOutput)
    # Default instance: empty list, no_objects_visible=False (schema default)
    assert out.visible_objects == []
    print("[OK] echo_schema fallback returns empty ParserOutput")


if __name__ == "__main__":
    test_scripted_response_parses()
    test_echo_schema_fallback()
    print("\nAll offline ParserAgent tests passed.")
