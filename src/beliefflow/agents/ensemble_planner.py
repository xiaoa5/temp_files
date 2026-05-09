"""
EnsemblePlannerAgent — N parallel LLMPlannerAgents + majority vote.

Rationale (Phase 2.5):
  A single LLMPlannerAgent at temperature=0 is deterministic but brittle: a
  single bad sample can derail the whole episode. Running N samplers at
  moderate temperature and majority-voting on the action string gives us
  self-consistency (Wang et al. 2022) without any training.

Interface: identical to LLMPlannerAgent.plan(PlannerInput) -> PlannerOutput,
so it drops into FSMController with zero controller changes.

Voting:
  key = registry action string (e.g. "JumpTo(red door)")
  tie-break = lowest planner index (stable, deterministic)
  returned reasoning = concatenation of vote tally + winner's reasoning

Parallelism:
  concurrent.futures.ThreadPoolExecutor — calls are network-bound (vLLM HTTP),
  so threads are fine. max_workers = len(planners).

Fallback:
  If ALL planners fail (return Observe() safe-default), we return Observe() too.
  If SOME fail, they contribute their Observe() vote to the tally like any
  other action — this is intentional: if 2/3 planners crash, Observe() is
  probably the safest choice anyway.
"""

from __future__ import annotations
import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Optional

from ..core.schemas import PlannerInput, PlannerOutput
from ..engine.client import LLMClientProtocol
from ..engine.registry import PrimitiveRegistry, PrimitiveCall
from .planner_agent import LLMPlannerAgent

logger = logging.getLogger(__name__)


@dataclass
class VoteRecord:
    planner_index: int
    action: str
    reasoning: Optional[str]
    primitive_call: Optional[PrimitiveCall]
    error: Optional[str] = None


class EnsemblePlannerAgent:
    """N parallel LLMPlannerAgents with majority vote."""

    def __init__(
        self,
        planners: list[LLMPlannerAgent],
        *,
        parallel: bool = True,
    ):
        if not planners:
            raise ValueError("EnsemblePlannerAgent requires at least 1 planner")
        self.planners = planners
        self.parallel = parallel
        self.last_votes: list[VoteRecord] = []
        self.last_primitive_call: Optional[PrimitiveCall] = None

    # ── Factory ─────────────────────────────────────────────

    @classmethod
    def from_client(
        cls,
        client: LLMClientProtocol,
        *,
        n: int = 3,
        registry: Optional[PrimitiveRegistry] = None,
        temperatures: Optional[list[float]] = None,
    ) -> "EnsemblePlannerAgent":
        """Quick factory: N planners sharing one client, with diverse temperatures.

        Default temperature schedule: [0.2, 0.5, 0.8, 0.3, 0.6, ...] cycling.
        Temperature > 0 is required for ensemble diversity — at temp=0 all
        planners would emit identical tool calls and the vote is degenerate.
        """
        registry = registry or PrimitiveRegistry()
        if temperatures is None:
            schedule = [0.2, 0.5, 0.8, 0.3, 0.6, 0.9]
            temperatures = [schedule[i % len(schedule)] for i in range(n)]
        if len(temperatures) != n:
            raise ValueError(f"temperatures length {len(temperatures)} != n {n}")
        planners = [
            LLMPlannerAgent(client, registry=registry, temperature=t)
            for t in temperatures
        ]
        return cls(planners)

    # ── Public interface ────────────────────────────────────

    def plan(self, pin: PlannerInput) -> PlannerOutput:
        votes = self._gather_votes(pin)
        self.last_votes = votes

        # Tally by action string
        tally: Counter[str] = Counter(v.action for v in votes)
        if not tally:
            logger.error("EnsemblePlannerAgent: no votes collected; defaulting to Observe()")
            self.last_primitive_call = PrimitiveCall(name="Observe", args={})
            return PlannerOutput(action="Observe()", reasoning="ensemble: no votes")

        # Winner = most votes, tie-break by earliest planner index
        max_count = max(tally.values())
        winners = [a for a, c in tally.items() if c == max_count]
        if len(winners) == 1:
            winning_action = winners[0]
        else:
            # Tie: pick the winner whose first voter has the lowest index
            def first_voter_index(action: str) -> int:
                for v in votes:
                    if v.action == action:
                        return v.planner_index
                return 10**9
            winning_action = min(winners, key=first_voter_index)

        # Take reasoning + primitive_call from the first voter that chose the winner
        winner_vote = next(v for v in votes if v.action == winning_action)
        self.last_primitive_call = winner_vote.primitive_call

        tally_str = ", ".join(f"{a}×{c}" for a, c in tally.most_common())
        reasoning = f"[ensemble n={len(votes)} vote={tally_str}] {winner_vote.reasoning or ''}".strip()

        return PlannerOutput(action=winning_action, reasoning=reasoning)

    # ── Internals ───────────────────────────────────────────

    def _gather_votes(self, pin: PlannerInput) -> list[VoteRecord]:
        if self.parallel and len(self.planners) > 1:
            return self._gather_parallel(pin)
        return self._gather_sequential(pin)

    def _gather_sequential(self, pin: PlannerInput) -> list[VoteRecord]:
        records: list[VoteRecord] = []
        for i, planner in enumerate(self.planners):
            records.append(self._run_one(i, planner, pin))
        return records

    def _gather_parallel(self, pin: PlannerInput) -> list[VoteRecord]:
        records: list[VoteRecord] = [None] * len(self.planners)  # type: ignore
        with ThreadPoolExecutor(max_workers=len(self.planners)) as pool:
            future_to_idx = {
                pool.submit(self._run_one, i, planner, pin): i
                for i, planner in enumerate(self.planners)
            }
            for fut in as_completed(future_to_idx):
                idx = future_to_idx[fut]
                try:
                    records[idx] = fut.result()
                except Exception as e:
                    logger.exception("Ensemble planner #%d crashed", idx)
                    records[idx] = VoteRecord(
                        planner_index=idx,
                        action="Observe()",
                        reasoning=None,
                        primitive_call=PrimitiveCall(name="Observe", args={}),
                        error=str(e),
                    )
        return records

    @staticmethod
    def _run_one(idx: int, planner: LLMPlannerAgent, pin: PlannerInput) -> VoteRecord:
        try:
            out = planner.plan(pin)
            return VoteRecord(
                planner_index=idx,
                action=out.action,
                reasoning=out.reasoning,
                primitive_call=planner.last_primitive_call,
            )
        except Exception as e:
            logger.exception("Ensemble planner #%d plan() raised", idx)
            return VoteRecord(
                planner_index=idx,
                action="Observe()",
                reasoning=None,
                primitive_call=PrimitiveCall(name="Observe", args={}),
                error=str(e),
            )
