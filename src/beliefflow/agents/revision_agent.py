"""
LLM-backed RevisionAgent.

Same interface as rules.reviser.RuleReviser (RevisionInput -> RevisionOutput).

The REVISE stage only runs when ConflictChecker reports conflicts between new
observations and current belief (see FSMController._step REVISE branch). Each
conflict needs a per-object decision in one of three classes:

    overwrite         - trust the new observation (e.g. movable furniture)
    keep              - trust the old belief (e.g. structural wall/door)
    reduce_confidence - ambiguous, lower confidence and re-observe later

Unlike Planner, we do NOT use tool calling here because:
  1. The output is a list of same-shape decisions, not a single action call.
  2. JSON schema with enum on `decision` gives us cleaner validation than
     N tool calls. (Smoke test t3/t7 already verified this path works.)
  3. Tool calling would force N round-trips per conflict batch; one schema
     call handles the whole batch in one shot.

Fallback on failure: emit `reduce_confidence` for every conflict. This is the
safest default — it never forgets knowledge and never trusts a potentially
bad new observation.
"""

from __future__ import annotations
import logging
from typing import Optional

from ..core.schemas import (
    RevisionInput,
    RevisionOutput,
    RevisionDecision,
    ConflictDetail,
)
from ..engine.client import LLMClientProtocol, ChatMessage

logger = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are the REVISE stage of a spatial cognition harness.

When a fresh observation conflicts with the existing belief, you decide per
conflicting object whether to trust the new data, the old data, or neither.

Decision classes (exactly one of):
  - "overwrite": trust the NEW observation (the old belief is stale).
  - "keep": trust the OLD belief (the new observation is wrong or transient).
  - "reduce_confidence": ambiguous; lower confidence and wait for another look.

Physical priors:
  - Small movable objects (chair, trash can, cup, book, bottle, bag):
      position changes are normal -> overwrite.
  - Heavy / large furniture (sofa, desk, fridge, bookshelf, bed):
      movement is rare but possible -> reduce_confidence.
  - Fixed structures (door, wall, pillar, window, gate):
      must NOT move -> keep. Flag as anomaly in reasoning.
  - Living entities or robots (person, pet, roomba, drone):
      movement is expected -> overwrite.
  - Unknown category -> reduce_confidence.

Return ONLY a RevisionOutput JSON object with field `decisions`.
Each decision must have object_name, decision (enum), reasoning (1 sentence).
No markdown, no prose outside the JSON."""


def _format_conflicts(conflicts: list[ConflictDetail]) -> str:
    lines = ["Conflicts:"]
    for i, c in enumerate(conflicts, start=1):
        lines.append(
            f"  {i}. {c.object_name}: {c.conflict_type} "
            f"old={c.old_value} -> new={c.new_value} (severity={c.severity})"
        )
    return "\n".join(lines)


class LLMRevisionAgent:
    """LLM reviser. Schema path with safe-default fallback."""

    def __init__(self, client: LLMClientProtocol):
        self.client = client

    def revise(self, rin: RevisionInput) -> RevisionOutput:
        if not rin.conflicts:
            return RevisionOutput(decisions=[])

        # Compact belief summary: only the conflicting objects, to stay under context.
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

        messages = [
            ChatMessage(role="system", content=SYSTEM_PROMPT),
            ChatMessage(role="user", content=user),
        ]
        resp = self.client.complete(
            messages,
            pydantic_schema=RevisionOutput,
            temperature=0.0,
        )
        if isinstance(resp.parsed, RevisionOutput):
            # Sanity: ensure every input conflict has a decision. If the LLM
            # dropped some, fill in with safe default.
            decided = {d.object_name for d in resp.parsed.decisions}
            missing = [c.object_name for c in rin.conflicts if c.object_name not in decided]
            if missing:
                logger.warning("LLMRevisionAgent missing decisions for: %s; defaulting to reduce_confidence", missing)
                resp.parsed.decisions.extend(
                    RevisionDecision(
                        object_name=name,
                        decision="reduce_confidence",
                        reasoning="No decision emitted by LLM; conservative default.",
                    )
                    for name in missing
                )
            return resp.parsed

        # Complete failure: safe default = reduce_confidence for every conflict.
        logger.error("LLMRevisionAgent schema parse failed after retries; defaulting all to reduce_confidence")
        return RevisionOutput(
            decisions=[
                RevisionDecision(
                    object_name=c.object_name,
                    decision="reduce_confidence",
                    reasoning="LLM revision failure safe-default.",
                )
                for c in rin.conflicts
            ]
        )
