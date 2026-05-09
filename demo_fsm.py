"""
BeliefFlow FSM Demo
====================
Runs a full episode using rule-based agents (no LLM needed).

Demonstrates the complete FSM pipeline:
  INIT → PLAN → EXECUTE → PARSE → UPDATE → CHECK → [REVISE] → PLAN → ... → DONE

All schemas are enforced at every step.
"""

import sys
import os
import json

# Add project paths
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'src'))

from beliefflow.env.tos_paths import install_tos_sys_path

install_tos_sys_path(__file__)

from beliefflow.core.state import SharedState
from beliefflow.core.schemas import ParserInput, ExecuteResult
from beliefflow.env.adapter import TextWorldEnv
from beliefflow.fsm.controller import FSMController
from beliefflow.logging.trace import EpisodeTrace
from beliefflow.rules.parser import RuleParser
from beliefflow.rules.map_updater import RuleMapUpdater
from beliefflow.rules.conflict_detector import RuleConflictChecker
from beliefflow.rules.planner import RulePlanner
from beliefflow.rules.reviser import RuleReviser
from beliefflow.rules.waypoint_planner import RuleWaypointPlanner
from beliefflow.rules.action_planner import RuleActionPlanner

# Phase 2: LLM agents (lazy-imported below only when --agents != rule)


class ExecutorAdapter:
    """Adapts TextWorldEnv for FSM controller protocol."""

    def __init__(self, env: TextWorldEnv):
        self.env = env

    def execute(self, action_string: str, state: SharedState) -> ExecuteResult:
        return self.env.execute(action_string, state)


def print_results(state: SharedState, env: TextWorldEnv):
    """Print final results with ground truth comparison."""
    gt = env.ground_truth()

    print("\n" + "=" * 60)
    print("FINAL RESULTS")
    print("=" * 60)

    print(f"\nSteps used: {state.step}/{state.max_steps}")
    print(f"Node coverage: {state.node_coverage:.0%}")
    print(f"Edge coverage: {state.edge_coverage:.0%}")

    print(f"\n{'Object':<20} {'Believed Pos':>14} {'True Pos':>10} {'Error':>7} {'Facing':>10} {'True':>8} {'OK?':>5}")
    print("-" * 80)

    total_error = 0
    count = 0
    facing_correct = 0
    facing_total = 0

    for name, obj in sorted(state.objects.items()):
        true = gt.get(name, {})
        true_pos = true.get('position', [None, None])
        true_facing = true.get('facing', '')

        if obj.observed and obj.position:
            dx = abs(obj.position[0] - true_pos[0]) if true_pos[0] is not None else 0
            dy = abs(obj.position[1] - true_pos[1]) if true_pos[1] is not None else 0
            error = dx + dy
            total_error += error
            count += 1

            pos_str = f"({obj.position[0]:2d},{obj.position[1]:2d})"
            true_str = f"({true_pos[0]:2d},{true_pos[1]:2d})"
            err_str = f"{error}"

            facing_str = obj.facing or ""
            true_f_str = true_facing or ""
            facing_ok = ""
            if true_facing and obj.facing:
                facing_total += 1
                if obj.facing == true_facing:
                    facing_correct += 1
                    facing_ok = "Y"
                else:
                    facing_ok = "N"

            print(f"  {name:<18} {pos_str:>14} {true_str:>10} {err_str:>7} {facing_str:>10} {true_f_str:>8} {facing_ok:>5}")
        else:
            print(f"  {name:<18} {'(unobserved)':>14} {f'({true_pos[0]},{true_pos[1]})':>10}")

    print("-" * 80)
    if count > 0:
        print(f"  Average position error: {total_error / count:.1f} cells")
    if facing_total > 0:
        print(f"  Facing accuracy: {facing_correct}/{facing_total} ({facing_correct/facing_total:.0%})")

    # Dump final state as JSON
    print("\n\nFinal SharedState (JSON):")
    print("-" * 40)
    state_dict = json.loads(state.model_dump_json())
    # Only show objects summary, not full history
    compact = {
        "step": state_dict["step"],
        "agent": state_dict["agent"],
        "objects": {
            name: {
                "position": obj["position"],
                "facing": obj["facing"],
                "confidence": round(obj["confidence"], 2),
                "observed": obj["observed"],
            }
            for name, obj in state_dict["objects"].items()
        },
        "node_coverage": round(state_dict["node_coverage"], 3),
        "edge_coverage": round(state_dict["edge_coverage"], 3),
    }
    print(json.dumps(compact, indent=2))


def build_agents(
    mode: str,
    backbone: str | None,
    registry,
    *,
    planner_mode: str = "legacy",
    ensemble_n: int = 0,
):
    """
    Build the six FSM handlers according to `mode` and `planner_mode`:
      - "rule"     : all rule-based (Phase 1 baseline)
      - "llm"      : LLM parser + LLM planner (Phase 2)
      - "ensemble" : LLM parser + EnsemblePlannerAgent (Phase 2.5, N parallel
                     planners with majority vote; needs ensemble_n >= 2)
      - "surrogate": local surrogate split planners for controller debugging without a live endpoint
      - "hybrid"   : reserved for Phase 3
      - planner_mode="split": low-frequency waypoint planner + high-frequency action planner
    `backbone` is a name from config/models.yaml; ignored for "rule".
    Returns dict with keys: planner, parser, updater, checker, reviser.
    """
    # Rule-based bits are always needed for UPDATE / CHECK / REVISE (Phase 1.5 design:
    # these are deterministic thick-layer operations; LLM only owns semantic extraction
    # and high-level decision).
    updater = RuleMapUpdater()
    checker = RuleConflictChecker()
    reviser = RuleReviser()

    if mode == "rule":
        agents = {
            "planner": RulePlanner(),
            "parser":  RuleParser(),
            "updater": updater,
            "checker": checker,
            "reviser": reviser,
        }
        if planner_mode == "split":
            agents["waypoint_planner"] = RuleWaypointPlanner()
            agents["action_planner"] = RuleActionPlanner()
        return agents

    if mode == "surrogate":
        from beliefflow.rules.surrogate_action_planner import SurrogateActionPlanner
        from beliefflow.rules.surrogate_waypoint_planner import SurrogateWaypointPlanner

        agents = {
            "planner": RulePlanner(),
            "parser": RuleParser(),
            "updater": updater,
            "checker": checker,
            "reviser": reviser,
        }
        if planner_mode == "split":
            agents["waypoint_planner"] = SurrogateWaypointPlanner()
            agents["action_planner"] = SurrogateActionPlanner()
        return agents

    # LLM path
    from beliefflow.engine.client import make_client
    from beliefflow.agents.action_planner_agent import LLMActionPlannerAgent
    from beliefflow.agents.parser_agent import LLMParserAgent
    from beliefflow.agents.planner_agent import LLMPlannerAgent
    from beliefflow.agents.revision_agent import LLMRevisionAgent
    from beliefflow.agents.waypoint_planner_agent import LLMWaypointPlannerAgent

    client = make_client(backbone)   # None -> default from models.yaml
    print(f"[agents] LLM backbone: {client.config.name} @ {client.config.base_url}")
    print(f"[agents] capabilities: tool_calling={client.config.supports_tool_calling} "
          f"json_schema={client.config.supports_json_schema}")

    if planner_mode == "split" and mode == "ensemble":
        raise NotImplementedError("planner_mode=split does not support ensemble action planning yet.")

    if mode == "ensemble":
        from beliefflow.agents.ensemble_planner import EnsemblePlannerAgent
        n = max(2, ensemble_n or 3)
        planner = EnsemblePlannerAgent.from_client(client, n=n, registry=registry)
        print(f"[agents] ensemble planner: n={n} temps={[p.temperature for p in planner.planners]}")
    else:
        planner = LLMPlannerAgent(client, registry=registry)

    agents = {
        "planner": planner,
        "parser":  LLMParserAgent(client),
        "updater": updater,
        "checker": checker,
        # REVISE only runs when conflicts are detected; using LLM here is the
        # point where physical priors actually matter (see STAGE_REPORT 2.2 t3/t7).
        "reviser": LLMRevisionAgent(client),
    }
    if planner_mode == "split":
        agents["waypoint_planner"] = LLMWaypointPlannerAgent(client)
        agents["action_planner"] = LLMActionPlannerAgent(client, registry=registry)
    return agents


def main():
    import argparse
    parser = argparse.ArgumentParser(description='BeliefFlow FSM Demo')
    parser.add_argument('--rooms', type=int, default=2)
    parser.add_argument('--objects', type=int, default=4)
    parser.add_argument('--size', type=int, default=8)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--steps', type=int, default=20)
    parser.add_argument('--quiet', action='store_true', help='Suppress step-by-step output')
    parser.add_argument('--agents', choices=['rule', 'surrogate', 'llm', 'ensemble', 'hybrid'], default='rule',
                        help="Agent mode: rule, surrogate (local controller-debug stand-in), llm (Phase 2), ensemble (Phase 2.5), hybrid (Phase 3)")
    parser.add_argument('--backbone', type=str, default=None,
                        help="Backbone name from config/models.yaml (default: models.yaml default)")
    parser.add_argument('--ensemble-n', type=int, default=3,
                        help="Number of parallel planners for --agents ensemble (default: 3)")
    parser.add_argument('--planner-mode', choices=['legacy', 'split'], default='legacy',
                        help="Planner wiring mode: legacy single-step planner or split waypoint/action planners.")
    args = parser.parse_args()

    # Create environment
    env = TextWorldEnv(
        n_rooms=args.rooms,
        n_objects=args.objects,
        room_size=args.size,
        seed=args.seed,
        max_steps=args.steps,
    )

    # Initialize state
    state = env.reset()
    state.planner_mode = args.planner_mode

    # Build agents according to mode
    agents = build_agents(
        args.agents,
        args.backbone,
        registry=env.registry,
        planner_mode=args.planner_mode,
        ensemble_n=args.ensemble_n,
    )
    executor = ExecutorAdapter(env)

    # Create FSM controller (with first-class trace)
    trace_tag = f"seed{args.seed}_{args.agents}_{args.planner_mode}"
    trace = EpisodeTrace(root="traces", tag=trace_tag)
    controller = FSMController(
        planner=agents["planner"],
        executor=executor,
        parser=agents["parser"],
        updater=agents["updater"],
        checker=agents["checker"],
        reviser=agents["reviser"],
        waypoint_planner=agents.get("waypoint_planner"),
        action_planner=agents.get("action_planner"),
        verbose=not args.quiet,
        trace=trace,
    )

    # Run!
    final_state = controller.run(state)

    # Print results
    print_results(final_state, env)


if __name__ == '__main__':
    main()
