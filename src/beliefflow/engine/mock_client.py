"""
Offline mock LLM client for CI / regression tests.

Two modes:
  1. `script` mode: caller pre-registers {probe_key -> response_text}; each
     complete() call looks up a deterministic response keyed by
     either an explicit `probe` keyword in the last user message OR the sha1
     of the full user content.
  2. `echo_schema` mode: when a pydantic_schema is provided and no scripted
     response matches, returns the schema's default instance (useful to smoke
     test the wiring without writing any fixtures).

This lets us test agents end-to-end without touching Gemma 4 or GLM.
"""

from __future__ import annotations
import hashlib
import json
from typing import Any, Optional, Type

from pydantic import BaseModel

from .client import (
    LLMClientProtocol,
    BackboneConfig,
    ChatMessage,
    LLMResponse,
)


def _hash_messages(messages: list[ChatMessage]) -> str:
    h = hashlib.sha1()
    for m in messages:
        h.update(m.role.encode())
        h.update(b"\x00")
        content = m.content if isinstance(m.content, str) else json.dumps(m.content, sort_keys=True)
        h.update(content.encode())
        h.update(b"\x01")
    return h.hexdigest()[:16]


class MockLLMClient(LLMClientProtocol):
    """
    Scripted responses for offline tests.

    Usage:
        mock = MockLLMClient(cfg)
        mock.register("parser/empty", '{"visible_objects": [], "no_objects_visible": true}')
        # ... then have the agent call client.complete(..., extra={"probe": "parser/empty"})
    """

    def __init__(self, config: BackboneConfig):
        self.config = config
        self._script: dict[str, str] = {}
        self._tool_script: dict[str, list[dict]] = {}
        self.call_log: list[dict[str, Any]] = []

    def register(self, key: str, response_text: str):
        self._script[key] = response_text

    def register_pydantic(self, key: str, instance: BaseModel):
        self._script[key] = instance.model_dump_json()

    def register_tool_call(self, key: str, name: str, args: dict):
        """Script a native tool-calling response. `key` is probe or message hash."""
        self._tool_script[key] = [{
            "id": f"mock-tc-{name}",
            "name": name,
            "arguments": json.dumps(args),
        }]

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        pydantic_schema: Optional[Type[BaseModel]] = None,
        tools: Optional[list[dict]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        enable_thinking: bool = False,
        probe: Optional[str] = None,  # explicit script key
    ) -> LLMResponse:
        # Record the call for later assertion
        self.call_log.append({
            "probe": probe,
            "num_messages": len(messages),
            "pydantic_schema": pydantic_schema.__name__ if pydantic_schema else None,
            "has_tools": bool(tools),
        })

        # Resolve response text AND/OR tool_calls
        text: Optional[str] = None
        tool_calls: Optional[list[dict]] = None
        hk = _hash_messages(messages)
        # Tool calls take priority when present (tool-calling path)
        if probe and probe in self._tool_script:
            tool_calls = self._tool_script[probe]
        elif hk in self._tool_script:
            tool_calls = self._tool_script[hk]
        if probe and probe in self._script:
            text = self._script[probe]
        elif hk in self._script:
            text = self._script[hk]

        if text is None and pydantic_schema is not None:
            # echo_schema fallback: instantiate the schema with its defaults
            try:
                text = pydantic_schema().model_dump_json()
            except Exception:
                text = "{}"
        elif text is None:
            text = ""

        parsed = None
        if pydantic_schema is not None and text:
            try:
                parsed = pydantic_schema.model_validate_json(text)
            except Exception:
                parsed = None

        return LLMResponse(
            text=text,
            parsed=parsed,
            tool_calls=tool_calls,
            reasoning_content=None,
            raw={"mock": True, "probe": probe},
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            retries=0,
        )
