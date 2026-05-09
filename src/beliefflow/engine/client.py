"""
Backbone-agnostic LLM client for BeliefFlow.

Design goals:
  1. Never hard-code a specific model. All config comes from config/models.yaml.
  2. Feature-flag the backbone. A call-site asks for 'json schema' or
     'tool calling'; the client decides whether to use native support or
     fall back to text-then-parse based on capability flags.
  3. Same call signature whether backbone is Gemma 4, GLM-4.7-Flash, or mock.

The client is intentionally thin: retry / schema verification / ensemble are
built as separate layers on top (engine/verifier.py, engine/ensemble.py).
"""

from __future__ import annotations
import os
import json
import logging
from pathlib import Path
from typing import Any, Optional, Type
from dataclasses import dataclass, field

import yaml
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

# Max attempts for schema-constrained calls. Attempt 1 is the initial try;
# attempts 2..N re-issue with an appended "your previous response was invalid"
# nudge to the user message. See tests t5/t8 in Phase 2 smoke for why.
SCHEMA_MAX_ATTEMPTS = 3


@dataclass
class BackboneConfig:
    """Runtime-resolved configuration for a single LLM backbone."""
    name: str
    provider: str
    base_url: str
    model_name: str
    api_key: str = "EMPTY"
    default_temperature: float = 0.0
    default_max_tokens: int = 2048
    supports_tool_calling: bool = False
    supports_json_schema: bool = False
    supports_thinking: bool = False
    supports_vision: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, name: str, d: dict) -> "BackboneConfig":
        known = {
            "provider", "base_url", "model_name", "api_key",
            "default_temperature", "default_max_tokens",
            "supports_tool_calling", "supports_json_schema",
            "supports_thinking", "supports_vision",
        }
        return cls(
            name=name,
            provider=d.get("provider", "vllm"),
            base_url=d.get("base_url", "http://localhost:8000/v1"),
            model_name=d.get("model_name", name),
            api_key=d.get("api_key", "EMPTY"),
            default_temperature=float(d.get("default_temperature", 0.0)),
            default_max_tokens=int(d.get("default_max_tokens", 2048)),
            supports_tool_calling=bool(d.get("supports_tool_calling", False)),
            supports_json_schema=bool(d.get("supports_json_schema", False)),
            supports_thinking=bool(d.get("supports_thinking", False)),
            supports_vision=bool(d.get("supports_vision", False)),
            extra={k: v for k, v in d.items() if k not in known},
        )


def load_models_yaml(path: str | os.PathLike = "config/models.yaml") -> dict[str, BackboneConfig]:
    """Parse models.yaml and return {backbone_name: BackboneConfig}.
    Also returns the default under key '__default__'.
    """
    p = Path(path)
    with open(p, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)

    backbones = {
        name: BackboneConfig.from_dict(name, d)
        for name, d in (data.get("backbones") or {}).items()
    }
    default_name = data.get("default")
    if default_name and default_name in backbones:
        backbones["__default__"] = backbones[default_name]
    return backbones


# ── Structured request/response shapes ────────────────────

@dataclass
class ChatMessage:
    role: str   # "system" | "user" | "assistant" | "tool"
    content: Any   # str or list[content_block] for multimodal


@dataclass
class LLMResponse:
    text: str
    parsed: Optional[BaseModel] = None  # filled when a pydantic_schema was requested
    tool_calls: Optional[list[dict]] = None
    reasoning_content: Optional[str] = None  # Gemma 4 thinking mode
    raw: Any = None                     # raw provider response
    usage: Optional[dict] = None
    retries: int = 0


# ── Client protocol (for mock/real interchangeability) ────

class LLMClientProtocol:
    """Abstract interface. Real + mock clients both implement this."""
    config: BackboneConfig

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        pydantic_schema: Optional[Type[BaseModel]] = None,
        tools: Optional[list[dict]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        enable_thinking: bool = False,
    ) -> LLMResponse:
        raise NotImplementedError


# ── Real OpenAI-compatible client ──────────────────────────

class LLMClient(LLMClientProtocol):
    """
    Thin wrapper around the OpenAI SDK targeting a vLLM endpoint.

    Feature-aware:
      - If config.supports_json_schema and pydantic_schema is given,
        use response_format={"type":"json_schema",...} and return parsed output.
      - Else fall back to text completion + json.loads on the response text
        (text-then-parse). The caller's verifier decides what to do on failure.
    """

    def __init__(self, config: BackboneConfig):
        self.config = config
        # Lazy import so tests that only use MockLLMClient don't need openai installed
        from openai import OpenAI
        # ngrok-skip-browser-warning: bypasses ngrok's HTML interstitial on free tier.
        # Harmless on direct endpoints.
        self._openai = OpenAI(
            base_url=config.base_url,
            api_key=config.api_key,
            default_headers={"ngrok-skip-browser-warning": "true"},
        )

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        pydantic_schema: Optional[Type[BaseModel]] = None,
        tools: Optional[list[dict]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        enable_thinking: bool = False,
    ) -> LLMResponse:
        # ── Safety: enable_thinking + pydantic_schema is currently broken on
        #    vLLM nightly + Gemma 4 (thought leaks into content, schema
        #    constraint degrades). See Phase 2 smoke test t5. Disable thinking
        #    when a schema is requested. If the caller really wants reasoning
        #    alongside structure, they should use tool calling instead.
        if enable_thinking and pydantic_schema is not None:
            logger.warning(
                "enable_thinking + pydantic_schema is known-broken on vLLM+Gemma4; "
                "ignoring enable_thinking for this call (use tool calling for reasoning)."
            )
            enable_thinking = False

        base_kwargs: dict[str, Any] = {
            "model": self.config.model_name,
            "temperature": temperature if temperature is not None else self.config.default_temperature,
        }
        token_budget = max_tokens or self.config.default_max_tokens
        if self.config.provider == "openai":
            # Official OpenAI GPT-5.x chat completions expect max_completion_tokens.
            base_kwargs["max_completion_tokens"] = token_budget
        else:
            base_kwargs["max_tokens"] = token_budget

        # Native JSON schema (Gemma 4)
        if pydantic_schema is not None and self.config.supports_json_schema:
            schema = pydantic_schema.model_json_schema()
            schema.pop("title", None)
            base_kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": pydantic_schema.__name__.lower(),
                    "schema": schema,
                },
            }

        # Native tool calling
        if tools is not None and self.config.supports_tool_calling:
            base_kwargs["tools"] = tools

        # Thinking mode (Gemma 4) — only when NOT schema-constrained (see guard above)
        if enable_thinking and self.config.supports_thinking:
            base_kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": True}}

        # ── Schema retry loop ───────────────────────────────────────────────
        # xgrammar on this vLLM build does not strictly enforce `required` in
        # every case (see smoke test t8: Chinese input → unclosed JSON). We
        # retry up to SCHEMA_MAX_ATTEMPTS, appending a nudge on subsequent
        # attempts. For non-schema calls, attempt count is always 1.
        attempts = SCHEMA_MAX_ATTEMPTS if pydantic_schema is not None else 1
        working_messages = list(messages)
        last_err: Optional[Exception] = None
        resp = None
        msg = None
        text = ""
        parsed: Optional[BaseModel] = None

        for attempt in range(attempts):
            kwargs = dict(base_kwargs)
            kwargs["messages"] = [
                {"role": m.role, "content": m.content} for m in working_messages
            ]
            resp = self._openai.chat.completions.create(**kwargs)
            msg = resp.choices[0].message
            text = msg.content or ""

            if pydantic_schema is None:
                break  # free-form, done

            # Try strict parse, then best-effort brace extraction
            try:
                parsed = pydantic_schema.model_validate_json(text)
                break  # success
            except (ValidationError, ValueError) as e:
                last_err = e
                try:
                    start = text.find("{")
                    end = text.rfind("}")
                    if start >= 0 and end > start:
                        parsed = pydantic_schema.model_validate_json(text[start : end + 1])
                        break
                except Exception as e2:
                    last_err = e2

            # Parse failed. If we have retries left, append a nudge and loop.
            if attempt < attempts - 1:
                logger.warning(
                    "Schema parse failed on attempt %d/%d (%s); retrying with nudge.",
                    attempt + 1, attempts, type(last_err).__name__,
                )
                working_messages = list(messages) + [
                    ChatMessage(
                        role="user",
                        content=(
                            f"Your previous response was invalid JSON for the requested schema: "
                            f"{last_err}\nReturn ONLY a single valid JSON object matching the "
                            f"schema. No prose, no markdown fences."
                        ),
                    )
                ]

        tool_calls = None
        if msg is not None and getattr(msg, "tool_calls", None):
            tool_calls = [
                {"id": tc.id, "name": tc.function.name, "arguments": tc.function.arguments}
                for tc in msg.tool_calls
            ]

        reasoning = getattr(msg, "reasoning_content", None) if msg is not None else None

        return LLMResponse(
            text=text,
            parsed=parsed,
            tool_calls=tool_calls,
            reasoning_content=reasoning,
            raw=resp,
            usage=(getattr(resp, "usage", None) and resp.usage.model_dump()) if resp is not None else None,
            retries=(attempt if pydantic_schema is not None else 0),
        )


def make_client(
    backbone: Optional[str] = None,
    config_path: str | os.PathLike = "config/models.yaml",
) -> LLMClientProtocol:
    """
    Factory: load models.yaml, pick a backbone (default if None), instantiate
    the matching client. Provider='mock' returns a MockLLMClient.
    """
    backbones = load_models_yaml(config_path)
    cfg = backbones[backbone] if backbone else backbones["__default__"]
    if cfg.provider == "mock":
        from .mock_client import MockLLMClient
        return MockLLMClient(cfg)
    return LLMClient(cfg)
