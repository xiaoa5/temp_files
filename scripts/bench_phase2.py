"""
Phase 2 Benchmark: Rule vs LLM agents across multiple seeds / env sizes.

Runs demo_fsm.py's pipeline in-process (no subprocess) so we can collect
per-episode numbers directly into a small table and persist it to
`benchmarks/phase2_<timestamp>.json` and a markdown summary.

Usage:
    python scripts/bench_phase2.py
    python scripts/bench_phase2.py --seeds 42 7 13 --sizes small
    python scripts/bench_phase2.py --modes rule llm  --sizes small medium
    python scripts/bench_phase2.py --llm-only --seeds 42 7
    python scripts/bench_phase2.py --dry-run   # print config, do nothing

The LLM mode hits whatever backbone is default in config/models.yaml.
"""

from __future__ import annotations
import sys
import os
import json
import time
import argparse
import traceback
from pathlib import Path
from dataclasses import dataclass, field, asdict

# Project path bootstrap (mirror demo_fsm.py)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from beliefflow.env.tos_paths import install_tos_sys_path  # noqa: E402

install_tos_sys_path(__file__)

from beliefflow.core.state import SharedState  # noqa: E402
from beliefflow.env.adapter import TextWorldEnv  # noqa: E402
from beliefflow.fsm.controller import FSMController  # noqa: E402
from beliefflow.logging.trace import EpisodeTrace  # noqa: E402

# Reuse the exact agent factory from demo_fsm so rule vs llm is identical to CLI runs
sys.path.insert(0, str(ROOT))
from demo_fsm import build_agents, ExecutorAdapter  # noqa: E402


# ── Env size presets ──────────────────────────────────────────

SIZE_PRESETS = {
    "small":  {"rooms": 2, "objects": 4,  "room_size": 8,  "max_steps": 20},
    "medium": {"rooms": 3, "objects": 6,  "room_size": 10, "max_steps": 30},
    "large":  {"rooms": 4, "objects": 5,  "room_size": 12, "max_steps": 50},
}


# ── Per-episode result record ─────────────────────────────────

@dataclass
class EpisodeResult:
    mode: str                 # "rule" | "llm"
    planner_mode: str         # "legacy" | "split"
    backbone: str | None
    size: str                 # preset name
    seed: int
    steps_used: int
    node_coverage: float
    edge_coverage: float
    avg_pos_error: float
    facing_correct: int
    facing_total: int
    wall_time_s: float
    terminated_reason: str    # "coverage" | "budget" | "error"
    error: str | None = None

    def facing_accuracy(self) -> float:
        return (self.facing_correct / self.facing_total) if self.facing_total else 0.0


# ── Single episode runner ─────────────────────────────────────

def run_episode(mode: str, backbone: str | None, size: str, seed: int,
                verbose: bool = False, ensemble_n: int = 3,
                planner_mode: str = "legacy") -> EpisodeResult:
    preset = SIZE_PRESETS[size]
    env = TextWorldEnv(
        n_rooms=preset["rooms"],
        n_objects=preset["objects"],
        room_size=preset["room_size"],
        seed=seed,
        max_steps=preset["max_steps"],
    )
    state = env.reset()
    state.planner_mode = planner_mode

    t0 = time.monotonic()
    term = "budget"
    err = None
    steps_used = 0
    node_cov = 0.0
    edge_cov = 0.0
    avg_err = 0.0
    facing_c = 0
    facing_t = 0

    try:
        agents = build_agents(
            mode,
            backbone,
            registry=env.registry,
            planner_mode=planner_mode,
            ensemble_n=ensemble_n,
        )
        executor = ExecutorAdapter(env)

        trace = EpisodeTrace(root=str(ROOT / "traces"),
                             tag=f"bench_{mode}_{planner_mode}_{size}_seed{seed}")
        controller = FSMController(
            planner=agents["planner"],
            executor=executor,
            parser=agents["parser"],
            updater=agents["updater"],
            checker=agents["checker"],
            reviser=agents["reviser"],
            waypoint_planner=agents.get("waypoint_planner"),
            action_planner=agents.get("action_planner"),
            verbose=verbose,
            trace=trace,
        )
        final_state = controller.run(state)

        steps_used = final_state.step
        node_cov = final_state.node_coverage
        edge_cov = final_state.edge_coverage
        if node_cov >= 0.999:
            term = "coverage"
        elif steps_used >= preset["max_steps"]:
            term = "budget"
        else:
            term = "other"

        # Position / facing accuracy vs ground truth
        gt = env.ground_truth()
        total_err = 0.0
        count = 0
        for name, obj in final_state.objects.items():
            truth = gt.get(name, {})
            tpos = truth.get("position")
            tface = truth.get("facing", "")
            if obj.observed and obj.position and tpos:
                total_err += abs(obj.position[0] - tpos[0]) + abs(obj.position[1] - tpos[1])
                count += 1
            if tface and obj.facing:
                facing_t += 1
                if obj.facing == tface:
                    facing_c += 1
        avg_err = (total_err / count) if count else 0.0

    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        term = "error"
        traceback.print_exc()

    wall = time.monotonic() - t0

    return EpisodeResult(
        mode=mode, planner_mode=planner_mode, backbone=backbone, size=size, seed=seed,
        steps_used=steps_used, node_coverage=node_cov, edge_coverage=edge_cov,
        avg_pos_error=avg_err, facing_correct=facing_c, facing_total=facing_t,
        wall_time_s=wall, terminated_reason=term, error=err,
    )


# ── Reporting ─────────────────────────────────────────────────

def summarize(results: list[EpisodeResult]) -> dict:
    """Group by (mode, planner_mode, size) and compute means."""
    groups: dict[tuple[str, str, str], list[EpisodeResult]] = {}
    for r in results:
        if r.error:
            continue
        groups.setdefault((r.mode, r.planner_mode, r.size), []).append(r)

    summary = {}
    for (mode, planner_mode, size), eps in groups.items():
        n = len(eps)
        summary[f"{mode}/{planner_mode}/{size}"] = {
            "n": n,
            "mean_steps": sum(e.steps_used for e in eps) / n,
            "mean_node_cov": sum(e.node_coverage for e in eps) / n,
            "mean_edge_cov": sum(e.edge_coverage for e in eps) / n,
            "mean_pos_err": sum(e.avg_pos_error for e in eps) / n,
            "mean_wall_s": sum(e.wall_time_s for e in eps) / n,
            "coverage_100pct_rate": sum(1 for e in eps if e.node_coverage >= 0.999) / n,
            "facing_acc": (
                sum(e.facing_correct for e in eps) / max(1, sum(e.facing_total for e in eps))
            ),
        }
    return summary


def render_markdown(summary: dict, results: list[EpisodeResult]) -> str:
    lines = ["# Phase 2 Benchmark", ""]
    lines.append(f"Ran at: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"Total episodes: {len(results)}")
    err_n = sum(1 for r in results if r.error)
    if err_n:
        lines.append(f"**Errors: {err_n}**")
    lines.append("")

    lines.append("## Aggregate (mean per group)")
    lines.append("")
    lines.append("| Group | n | steps | node cov | edge cov | pos err | wall(s) | 100% rate | facing acc |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for key in sorted(summary.keys()):
        s = summary[key]
        lines.append(
            f"| {key} | {s['n']} | "
            f"{s['mean_steps']:.1f} | "
            f"{s['mean_node_cov']:.0%} | "
            f"{s['mean_edge_cov']:.0%} | "
            f"{s['mean_pos_err']:.2f} | "
            f"{s['mean_wall_s']:.1f} | "
            f"{s['coverage_100pct_rate']:.0%} | "
            f"{s['facing_acc']:.0%} |"
        )
    lines.append("")

    lines.append("## Per-episode detail")
    lines.append("")
    lines.append("| mode | planner | size | seed | steps | node | edge | pos err | facing | wall(s) | term |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for r in results:
        if r.error:
            lines.append(f"| {r.mode} | {r.planner_mode} | {r.size} | {r.seed} | ERROR | | | | | {r.wall_time_s:.1f} | {r.error} |")
            continue
        lines.append(
            f"| {r.mode} | {r.planner_mode} | {r.size} | {r.seed} | "
            f"{r.steps_used} | "
            f"{r.node_coverage:.0%} | "
            f"{r.edge_coverage:.0%} | "
            f"{r.avg_pos_error:.1f} | "
            f"{r.facing_correct}/{r.facing_total} | "
            f"{r.wall_time_s:.1f} | "
            f"{r.terminated_reason} |"
        )
    return "\n".join(lines)


# ── CLI ───────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[42, 7, 13, 101])
    ap.add_argument("--sizes", nargs="+", default=["small"], choices=list(SIZE_PRESETS.keys()))
    ap.add_argument("--modes", nargs="+", default=["rule", "llm"], choices=["rule", "surrogate", "llm", "ensemble"])
    ap.add_argument("--ensemble-n", type=int, default=3, help="N planners for ensemble mode")
    ap.add_argument("--planner-mode", choices=["legacy", "split"], default="legacy")
    ap.add_argument("--backbone", type=str, default=None, help="override default backbone")
    ap.add_argument("--rule-only", action="store_true")
    ap.add_argument("--llm-only", action="store_true")
    ap.add_argument("--verbose", action="store_true", help="stream FSM logs (slow, for debugging)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out-dir", type=str, default=str(ROOT / "benchmarks"))
    args = ap.parse_args()

    if args.rule_only:
        args.modes = ["rule"]
    if args.llm_only:
        args.modes = ["llm"]

    # Build the run matrix
    runs: list[tuple[str, str, int]] = []
    for mode in args.modes:
        for size in args.sizes:
            for seed in args.seeds:
                runs.append((mode, size, seed))

    print(f"Phase 2 bench: {len(runs)} episodes")
    print(f"  modes: {args.modes}")
    print(f"  sizes: {args.sizes}")
    print(f"  seeds: {args.seeds}")
    print(f"  planner_mode: {args.planner_mode}")
    print(f"  backbone: {args.backbone or '(models.yaml default)'}")
    if args.dry_run:
        return

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    results: list[EpisodeResult] = []
    for i, (mode, size, seed) in enumerate(runs, start=1):
        print(f"\n[{i}/{len(runs)}] mode={mode} size={size} seed={seed}")
        r = run_episode(
            mode,
            args.backbone,
            size,
            seed,
            verbose=args.verbose,
            ensemble_n=args.ensemble_n,
            planner_mode=args.planner_mode,
        )
        tag = "ERR" if r.error else r.terminated_reason
        print(
            f"  -> steps={r.steps_used} node={r.node_coverage:.0%} "
            f"edge={r.edge_coverage:.0%} pos_err={r.avg_pos_error:.1f} "
            f"wall={r.wall_time_s:.1f}s [{tag}]"
        )
        if r.error:
            print(f"     ERROR: {r.error}")
        results.append(r)

    summary = summarize(results)

    ts = time.strftime("%Y%m%d_%H%M%S")
    json_path = out_dir / f"phase2_{ts}.json"
    md_path = out_dir / f"phase2_{ts}.md"

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "timestamp": ts,
                "args": vars(args),
                "summary": summary,
                "results": [asdict(r) for r in results],
            },
            f, indent=2,
        )
    md = render_markdown(summary, results)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md)

    print(f"\n{'='*60}")
    print(md)
    print(f"\nSaved: {json_path}")
    print(f"Saved: {md_path}")


if __name__ == "__main__":
    main()
