"""
Profile user-message load for BeliefFlow split planners during live episodes.

This script does not change controller behavior. It monkeypatches the
waypoint/action planner user-message builders, records per-call section sizes,
then runs one or more episodes and prints aggregate stats.

Examples:
    conda run -n py311 python scripts/profile_prompt_load.py --backbone gemma4-31b --preset large --seeds 42 13
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict
from dataclasses import dataclass

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "src"))

from beliefflow.env.tos_paths import install_tos_sys_path

install_tos_sys_path(__file__)

from demo_fsm import ExecutorAdapter, build_agents
from beliefflow.agents.action_planner_agent import LLMActionPlannerAgent
from beliefflow.agents.waypoint_planner_agent import LLMWaypointPlannerAgent
from beliefflow.core.schemas import ActionPlannerInput, NavigationPlan, WaypointPlannerInput
from beliefflow.env.adapter import TextWorldEnv
from beliefflow.fsm.controller import FSMController
from beliefflow.logging.trace import EpisodeTrace


SIZE_PRESETS = {
    "small": {"rooms": 2, "objects": 4, "room_size": 8, "max_steps": 20},
    "medium": {"rooms": 3, "objects": 6, "room_size": 10, "max_steps": 30},
    "large": {"rooms": 4, "objects": 5, "room_size": 12, "max_steps": 50},
}


@dataclass
class PromptRecord:
    planner: str
    seed: int
    step: int
    total_chars: int
    sections: dict[str, int]


def _format_nav(nav: NavigationPlan) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    out.append((
        "navigation_plan",
        "Navigation plan: "
        f"mode={nav.mode} current_room={nav.current_room_id} "
        f"target_room={nav.target_room_id} target_door={nav.target_door_id} "
        f"target_label={nav.target_door_label} next_room={nav.next_room_id} "
        f"preferred_exit={nav.preferred_exit_door_id} "
        f"preferred_exit_label={nav.preferred_exit_label}",
    ))
    if nav.room_path:
        out.append(("navigation_room_path", f"Navigation room path: {nav.room_path}"))
    if nav.status_summary:
        out.append(("navigation_status", f"Navigation summary: {nav.status_summary}"))
    if nav.invalid_reason:
        out.append(("navigation_invalid", f"Navigation invalid_reason: {nav.invalid_reason}"))
    return out


def _action_sections(agent: LLMActionPlannerAgent, pin: ActionPlannerInput) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    if pin.task_goal:
        sections.append(("goal", f"Goal: {pin.task_goal}"))
    sections.append((
        "step_header",
        f"step={pin.step} remaining={pin.remaining_steps} "
        f"pos={pin.agent_position} facing={pin.agent_facing} room={pin.agent_room_id}",
    ))
    sections.append(("room_state", f"room_state={pin.room_state}"))
    if pin.active_waypoint_type and pin.active_waypoint_target:
        sections.append((
            "active_waypoint",
            f"Active waypoint: {pin.active_waypoint_type}:{pin.active_waypoint_target}",
        ))
    if pin.active_waypoint_summary:
        sections.append(("active_waypoint_summary", pin.active_waypoint_summary))
    if pin.navigation_plan is not None:
        sections.extend(_format_nav(pin.navigation_plan))
    if pin.door_catalog_lines:
        sections.append(("door_catalog", "Door catalog:\n" + "\n".join(
            f"  - {line}" for line in pin.door_catalog_lines[:20]
        )))
    if pin.observed_objects:
        sections.append(("observed_objects", "Observed objects in current belief:\n" + "\n".join(
            f"  - {agent._summarize_object(obj)}" for obj in pin.observed_objects[:30]
        )))
    if pin.available_jump_targets:
        sections.append((
            "jump_targets",
            f"JumpTo targets currently in FOV: {', '.join(pin.available_jump_targets)}",
        ))
    else:
        sections.append(("jump_targets", "JumpTo targets currently in FOV: (none)"))
    if pin.known_uncrossed_doors:
        sections.append((
            "known_uncrossed",
            f"Known uncrossed doors: {', '.join(pin.known_uncrossed_doors)}",
        ))
    elif pin.known_uncrossed_gates:
        sections.append((
            "known_uncrossed",
            f"Known uncrossed gates: {', '.join(pin.known_uncrossed_gates)}",
        ))
    if pin.doors_on_cooldown:
        sections.append(("door_cooldown", "Doors on cooldown: " + ", ".join(pin.doors_on_cooldown)))
    elif pin.gates_on_cooldown:
        sections.append(("door_cooldown", "Gates on cooldown: " + ", ".join(pin.gates_on_cooldown)))
    if pin.waypoints_on_cooldown:
        sections.append(("waypoint_cooldown", "Waypoints on cooldown: " + ", ".join(pin.waypoints_on_cooldown)))
    if pin.loop_detected:
        sections.append(("loop_detected", "Loop detected: yes"))
    if pin.loop_summary:
        sections.append(("loop_summary", f"Loop summary: {pin.loop_summary}"))
    if pin.belief_diff_narrative:
        sections.append(("belief_diff", f"Previous belief change: {pin.belief_diff_narrative}"))
    if pin.runtime_outputs:
        sections.append(("runtime_outputs", f"Previous runtime feedback: {pin.runtime_outputs}"))
    sections.append(("instruction", "Choose ONE action and set honest expected evidence."))
    return sections


def _waypoint_sections(pin: WaypointPlannerInput) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    if pin.task_goal:
        sections.append(("goal", f"Goal: {pin.task_goal}"))
    sections.append((
        "step_header",
        f"step={pin.step} remaining={pin.remaining_steps} "
        f"pos={pin.agent_position} facing={pin.agent_facing} room={pin.agent_room_id}",
    ))
    sections.append(("room_state", f"room_state={pin.room_state}"))
    if pin.room_state_reason:
        sections.append(("room_state_reason", f"room_state_reason: {pin.room_state_reason}"))
    if pin.total_rooms is not None:
        sections.append((
            "room_progress",
            f"room_progress: visited={pin.visited_room_ids} / total={pin.total_rooms}",
        ))
    if pin.active_waypoint_type and pin.active_waypoint_target:
        sections.append((
            "current_waypoint",
            f"Current waypoint: {pin.active_waypoint_type}:{pin.active_waypoint_target}",
        ))
    else:
        sections.append(("current_waypoint", "Current waypoint: (none)"))
    if pin.active_waypoint_summary:
        sections.append(("active_waypoint_summary", pin.active_waypoint_summary))
    if pin.waypoint_replan_reason:
        sections.append(("replan_reason", f"Replan trigger: {pin.waypoint_replan_reason}"))
    if pin.known_uncrossed_doors:
        sections.append(("known_uncrossed", f"Known uncrossed doors: {', '.join(pin.known_uncrossed_doors)}"))
    elif pin.known_uncrossed_gates:
        sections.append(("known_uncrossed", f"Known uncrossed gates: {', '.join(pin.known_uncrossed_gates)}"))
    if pin.doors_on_cooldown:
        sections.append(("door_cooldown", "Doors on cooldown: " + ", ".join(pin.doors_on_cooldown)))
    elif pin.gates_on_cooldown:
        sections.append(("door_cooldown", "Gates on cooldown: " + ", ".join(pin.gates_on_cooldown)))
    if pin.waypoints_on_cooldown:
        sections.append(("waypoint_cooldown", "Waypoints on cooldown: " + ", ".join(pin.waypoints_on_cooldown)))
    if pin.room_door_graph:
        room_graph = "; ".join(
            f"room{k}<->[{','.join(v)}]" for k, v in sorted(pin.room_door_graph.items())
        )
        sections.append(("room_door_graph", f"Connectivity graph (room->door_id): {room_graph}"))
    if pin.door_room_graph:
        door_graph = "; ".join(
            f"{door_id}<->[{','.join(str(r) for r in rooms)}]"
            for door_id, rooms in sorted(pin.door_room_graph.items())
        )
        sections.append(("door_room_graph", f"Connectivity graph (door_id->room): {door_graph}"))
    if pin.door_catalog_lines:
        sections.append(("door_catalog", "Door catalog:\n" + "\n".join(
            f"  - {line}" for line in pin.door_catalog_lines[:20]
        )))
    if pin.room_gate_graph:
        room_graph = "; ".join(
            f"room{k}<->[{','.join(v)}]" for k, v in sorted(pin.room_gate_graph.items())
        )
        sections.append(("room_gate_graph", f"Connectivity graph (room->gate): {room_graph}"))
    if pin.gate_room_graph:
        gate_graph = "; ".join(
            f"{g}<->[{','.join(str(r) for r in rooms)}]"
            for g, rooms in sorted(pin.gate_room_graph.items())
        )
        sections.append(("gate_room_graph", f"Connectivity graph (gate->room): {gate_graph}"))
    if pin.room_potentials:
        rp = ", ".join(
            f"{('unseen_rooms' if rid == -1 else f'room{rid}')}={pot:.2f}"
            for rid, pot in sorted(pin.room_potentials.items())
        )
        sections.append(("room_potentials", f"Room potentials: {rp}"))
    if pin.door_potentials:
        dp = ", ".join(f"{door_id}={pot:.2f}" for door_id, pot in sorted(pin.door_potentials.items()))
        sections.append(("door_potentials", f"Door potentials: {dp}"))
    elif pin.gate_potentials:
        gp = ", ".join(f"{g}={pot:.2f}" for g, pot in sorted(pin.gate_potentials.items()))
        sections.append(("gate_potentials", f"Gate potentials: {gp}"))
    if pin.frontier_hidden:
        sections.append((
            "frontier_hidden",
            "Frontier hidden: unseen rooms remain but no uncrossed bridge is known.",
        ))
    if pin.belief_diff_narrative:
        sections.append(("belief_diff", f"Previous belief change: {pin.belief_diff_narrative}"))
    if pin.runtime_outputs:
        sections.append(("runtime_outputs", f"Previous runtime feedback: {pin.runtime_outputs}"))
    sections.append(("instruction", "Choose keep_waypoint or replace_waypoint."))
    return sections


def _aggregate(records: list[PromptRecord], planner: str) -> None:
    subset = [r for r in records if r.planner == planner]
    if not subset:
        print(f"\n{planner.upper()} PROMPT PROFILE\n(no calls)")
        return

    total_chars = sum(r.total_chars for r in subset)
    totals_by_section: dict[str, int] = defaultdict(int)
    present_count: dict[str, int] = defaultdict(int)
    for rec in subset:
        for key, chars in rec.sections.items():
            totals_by_section[key] += chars
            if chars > 0:
                present_count[key] += 1

    print(f"\n{planner.upper()} PROMPT PROFILE")
    print("=" * (len(planner) + 15))
    print(f"calls: {len(subset)}")
    print(f"total_user_chars: {total_chars}")
    print(f"avg_user_chars_per_call: {total_chars / len(subset):.1f}")
    print("")
    print("top sections by char share:")
    for key, chars in sorted(totals_by_section.items(), key=lambda kv: kv[1], reverse=True)[:12]:
        pct = 100.0 * chars / max(total_chars, 1)
        hit_rate = 100.0 * present_count[key] / len(subset)
        avg_when_present = chars / max(present_count[key], 1)
        print(
            f"  {key:22s} total={chars:6d} share={pct:5.1f}% "
            f"present={hit_rate:5.1f}% avg_when_present={avg_when_present:.1f}"
        )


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
    records: list[PromptRecord] = []

    original_action_build = LLMActionPlannerAgent._build_user_message
    original_waypoint_build = LLMWaypointPlannerAgent._build_user_message
    current_seed = {"value": -1}

    def wrapped_action_build(self: LLMActionPlannerAgent, pin: ActionPlannerInput) -> str:
        msg = original_action_build(self, pin)
        sections = {key: len(text) for key, text in _action_sections(self, pin)}
        records.append(PromptRecord(
            planner="action",
            seed=current_seed["value"],
            step=pin.step,
            total_chars=len(msg),
            sections=sections,
        ))
        return msg

    def wrapped_waypoint_build(self: LLMWaypointPlannerAgent, pin: WaypointPlannerInput) -> str:
        msg = original_waypoint_build(self, pin)
        sections = {key: len(text) for key, text in _waypoint_sections(pin)}
        records.append(PromptRecord(
            planner="waypoint",
            seed=current_seed["value"],
            step=pin.step,
            total_chars=len(msg),
            sections=sections,
        ))
        return msg

    LLMActionPlannerAgent._build_user_message = wrapped_action_build
    LLMWaypointPlannerAgent._build_user_message = wrapped_waypoint_build

    try:
        for seed in seed_list:
            current_seed["value"] = seed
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
                trace=EpisodeTrace(
                    root="traces",
                    tag=f"prompt_profile_seed{seed}_{args.agents}_{args.planner_mode}_{args.backbone}",
                ),
            )
            final_state = controller.run(state)
            print(
                f"seed={seed} steps={final_state.step}/{final_state.max_steps} "
                f"node={final_state.node_coverage:.0%} edge={final_state.edge_coverage:.0%}"
            )
    finally:
        LLMActionPlannerAgent._build_user_message = original_action_build
        LLMWaypointPlannerAgent._build_user_message = original_waypoint_build

    _aggregate(records, "waypoint")
    _aggregate(records, "action")


if __name__ == "__main__":
    main()
