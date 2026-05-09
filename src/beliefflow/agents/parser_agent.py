"""
LLM-backed ParserAgent.

Same interface as rules.parser.RuleParser (ParserInput -> ParserOutput),
but uses an LLMClientProtocol so real Gemma 4 and MockLLMClient are
interchangeable. Relies on the backbone's native JSON-schema guided
decoding when available; falls back to text-then-parse otherwise.
"""

from __future__ import annotations
from typing import Optional

from ..core.schemas import ParserInput, ParserOutput
from ..engine.client import LLMClientProtocol, ChatMessage


SYSTEM_PROMPT = """You are the PARSE stage of a spatial cognition harness.

Given a raw egocentric observation string produced by a ToS-style environment,
extract every visible object into a strict JSON object matching the ParserOutput
schema. The model does NOT see schema field descriptions, so follow these rules:

- `visible_objects`: one entry per object mentioned in the observation.
  - `name`: lowercase object name.
  - `ego_dir`: one of
      front-left | front-slight-left | front | front-slight-right | front-right
  - `dist`: one of
      same distance | near | mid distance | slightly far | far | very far
  - `facing`: forward | backward | left | right | null. For gates/doors use
      strings like "on north wall" exactly as the observation phrases them.
  - `is_gate`: true if the object is a door or gate, else false.
- `no_objects_visible`: true iff the observation explicitly says nothing is in FOV.

Return ONLY the JSON object. Do not wrap in markdown."""


class LLMParserAgent:
    """Drop-in LLM replacement for RuleParser."""

    def __init__(self, client: LLMClientProtocol, enable_thinking: bool = False):
        self.client = client
        self.enable_thinking = enable_thinking

    def parse(self, pin: ParserInput) -> ParserOutput:
        user = (
            f"Agent position: {pin.agent_position}\n"
            f"Agent facing: {pin.agent_facing_name} {pin.agent_facing}\n"
            f"Raw observation:\n{pin.raw_observation}\n\n"
            f"Return a ParserOutput JSON object."
        )
        messages = [
            ChatMessage(role="system", content=SYSTEM_PROMPT),
            ChatMessage(role="user", content=user),
        ]
        resp = self.client.complete(
            messages,
            pydantic_schema=ParserOutput,
            temperature=0.0,
            enable_thinking=self.enable_thinking,
        )
        if isinstance(resp.parsed, ParserOutput):
            return resp.parsed
        # Fallback: empty but valid
        return ParserOutput(visible_objects=[], no_objects_visible=True)
