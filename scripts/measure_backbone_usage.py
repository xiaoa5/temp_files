"""
Measure per-call token usage and estimated cost for one or more BeliefFlow episodes.

Examples:
    conda run -n py311 python scripts/measure_backbone_usage.py --backbone gpt-5.4-nano --seed 42
    conda run -n py311 python scripts/measure_backbone_usage.py --backbone gpt-5.4-nano --preset large --seeds 42 1 7 3 13
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "src"))

from beliefflow.env.tos_paths import install_tos_sys_path

install_tos_sys_path(__file__)

from demo_fsm import ExecutorAdapter, build_agents
from beliefflow.env.adapter import TextWorldEnv
from beliefflow.fsm.controller import FSMController
from beliefflow.logging.trace import EpisodeTrace
from beliefflow.engine.client import LLMClient, LLMResponse


@dataclass
class UsageTotals:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


SIZE_PRESETS = {
    "small": {"rooms": 2, "objects": 4, "room_size": 8, "max_steps": 20},
    "medium": {"rooms": 3, "objects": 6, "room_size": 10, "max_steps": 30},
    "large": {"rooms": 4, "objects": 5, "room_size": 12, "max_steps": 50},
}


PRICING_PER_1M = {
    # User-verified GPT-5.4 nano short-context pricing:
    # input $0.20 / 1M, cached input $0.02 / 1M, output $1.25 / 1M.
    # We use the standard short-context rate for local cost estimates.
    "gpt-5.4-nano": {"input": 0.20, "output": 1.25},
    "gpt-5-nano": {"input": 0.05, "output": 0.40},
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backbone", required=True)
    ap.add_argument("--planner-mode", choices=["legacy", "split"], default="split")
    ap.add_argument("--agents", choices=["llm", "ensemble"], default="llm")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--seeds", nargs="+", type=int, default=None)
    ap.add_argument("--preset", choices=list(SIZE_PRESETS.keys()), default=None)
    ap.add_argument("--rooms", type=int, default=2)
    ap.add_argument("--objects", type=int, default=4)
    ap.add_argument("--size", type=int, default=8)
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    if args.preset is not None:
        preset = SIZE_PRESETS[args.preset]
        args.rooms = preset["rooms"]
        args.objects = preset["objects"]
        args.size = preset["room_size"]
        args.steps = preset["max_steps"]

    seed_list = args.seeds or [args.seed]
    pricing = PRICING_PER_1M.get(args.backbone)
    grand = UsageTotals()
    episode_rows: list[dict[str, object]] = []

    original_complete = LLMClient.complete

    def run_one(seed: int) -> tuple[UsageTotals, object]:
        totals = UsageTotals()

        def wrapped_complete(self, *c_args, **c_kwargs) -> LLMResponse:
            resp = original_complete(self, *c_args, **c_kwargs)
            usage = resp.usage or {}
            totals.calls += 1
            totals.prompt_tokens += int(usage.get("prompt_tokens") or 0)
            totals.completion_tokens += int(usage.get("completion_tokens") or 0)
            totals.total_tokens += int(usage.get("total_tokens") or 0)
            return resp

        LLMClient.complete = wrapped_complete
        env = TextWorldEnv(
            n_rooms=args.rooms,
            n_objects=args.objects,
            room_size=args.size,
            seed=seed,
            max_steps=args.steps,
        )
        state = env.reset()
        state.planner_mode = args.planner_mode

        agents = build_agents(
            args.agents,
            args.backbone,
            registry=env.registry,
            planner_mode=args.planner_mode,
            ensemble_n=3,
        )

        controller = FSMController(
            planner=agents["planner"],
            executor=ExecutorAdapter(env),
            parser=agents["parser"],
            updater=agents["updater"],
            checker=agents["checker"],
            reviser=agents["reviser"],
            waypoint_planner=agents.get("waypoint_planner"),
            action_planner=agents.get("action_planner"),
            verbose=not args.quiet,
            trace=EpisodeTrace(root="traces", tag=f"usage_seed{seed}_{args.agents}_{args.planner_mode}_{args.backbone}"),
        )

        final_state = controller.run(state)
        return totals, final_state

    try:
        for seed in seed_list:
            totals, final_state = run_one(seed)
            grand.calls += totals.calls
            grand.prompt_tokens += totals.prompt_tokens
            grand.completion_tokens += totals.completion_tokens
            grand.total_tokens += totals.total_tokens

            estimated_cost = None
            if pricing is not None:
                estimated_cost = (
                    totals.prompt_tokens * pricing["input"] / 1_000_000
                    + totals.completion_tokens * pricing["output"] / 1_000_000
                )
            episode_rows.append(
                {
                    "seed": seed,
                    "calls": totals.calls,
                    "prompt_tokens": totals.prompt_tokens,
                    "completion_tokens": totals.completion_tokens,
                    "total_tokens": totals.total_tokens,
                    "steps_used": final_state.step,
                    "max_steps": final_state.max_steps,
                    "node_coverage": final_state.node_coverage,
                    "edge_coverage": final_state.edge_coverage,
                    "estimated_cost_usd": estimated_cost,
                }
            )
    finally:
        LLMClient.complete = original_complete

    print("\nUSAGE SUMMARY")
    print("=============")
    print(f"backbone: {args.backbone}")
    print(f"preset: {args.preset or 'custom'}")
    print(f"seeds: {seed_list}")
    print("")
    for row in episode_rows:
        cost_str = f"{row['estimated_cost_usd']:.6f}" if row["estimated_cost_usd"] is not None else "unavailable"
        print(
            "seed={seed} calls={calls} prompt={prompt_tokens} completion={completion_tokens} "
            "total={total_tokens} steps={steps_used}/{max_steps} node={node:.0%} edge={edge:.0%} cost_usd={cost}".format(
                seed=row["seed"],
                calls=row["calls"],
                prompt_tokens=row["prompt_tokens"],
                completion_tokens=row["completion_tokens"],
                total_tokens=row["total_tokens"],
                steps_used=row["steps_used"],
                max_steps=row["max_steps"],
                node=row["node_coverage"],
                edge=row["edge_coverage"],
                cost=cost_str,
            )
        )

    grand_cost = None
    if pricing is not None:
        grand_cost = (
            grand.prompt_tokens * pricing["input"] / 1_000_000
            + grand.completion_tokens * pricing["output"] / 1_000_000
        )

    print("")
    print("TOTAL")
    print("-----")
    print(f"calls: {grand.calls}")
    print(f"prompt_tokens: {grand.prompt_tokens}")
    print(f"completion_tokens: {grand.completion_tokens}")
    print(f"total_tokens: {grand.total_tokens}")
    if grand_cost is not None:
        print(f"estimated_cost_usd: {grand_cost:.6f}")
    else:
        print("estimated_cost_usd: unavailable")


if __name__ == "__main__":
    main()
