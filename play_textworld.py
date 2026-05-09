"""
BeliefFlow - Interactive Text World Explorer
=============================================
A game-like interactive controller for the ToS Text World environment.

Controls:
  observe / o        : Observe current FOV
  rotate <deg> / r <deg> : Rotate (90, 180, 270, -90, -180, -270)
  jump <obj> / j <obj>   : Jump to an observed object
  query <obj> / q <obj>  : Query object coordinates (high cost)
  map / m            : Show current cognitive map (known objects)
  status / s         : Show agent status
  help / h           : Show help
  quit / x           : Quit

Usage:
  python play_textworld.py [--rooms N] [--objects N] [--size N] [--seed N] [--steps N]
"""

import sys
import os
import argparse
import numpy as np

# Add paths for tos_base imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'Theory-of-Space'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'Theory-of-Space', 'vagen', 'env', 'spatial', 'Base'))

from tos_base import RoomGenerator, ExplorationManager, BaseAction
from tos_base.actions.actions import (
    ObserveAction, RotateAction, MoveAction, QueryAction, TermAction,
    ActionSequence
)


# ── ANSI colors ──────────────────────────────────────────────────────────

class C:
    RESET   = '\033[0m'
    BOLD    = '\033[1m'
    DIM     = '\033[2m'
    RED     = '\033[91m'
    GREEN   = '\033[92m'
    YELLOW  = '\033[93m'
    BLUE    = '\033[94m'
    MAGENTA = '\033[95m'
    CYAN    = '\033[96m'
    WHITE   = '\033[97m'


ORI_NAMES = {
    (0, 1): 'North',
    (1, 0): 'East',
    (0, -1): 'South',
    (-1, 0): 'West',
}


def ori_to_name(ori):
    return ORI_NAMES.get(tuple(ori), f'({ori[0]},{ori[1]})')


def print_banner():
    print(f"""
{C.CYAN}{C.BOLD}{'='*60}
   BeliefFlow - Text World Explorer
{'='*60}{C.RESET}
""")


def print_help():
    print(f"""
{C.BOLD}Commands:{C.RESET}
  {C.GREEN}observe{C.RESET} / {C.GREEN}o{C.RESET}              Observe current field of view
  {C.GREEN}rotate <deg>{C.RESET} / {C.GREEN}r <deg>{C.RESET}   Rotate (90, 180, 270, -90, -180, -270)
  {C.GREEN}jump <obj>{C.RESET} / {C.GREEN}j <obj>{C.RESET}     Jump to an observed object
  {C.GREEN}query <obj>{C.RESET} / {C.GREEN}q <obj>{C.RESET}    Query object coordinates (cost: 2)
  {C.GREEN}map{C.RESET} / {C.GREEN}m{C.RESET}                  Show known objects map
  {C.GREEN}status{C.RESET} / {C.GREEN}s{C.RESET}               Show agent status & coverage
  {C.GREEN}room{C.RESET}                     Show room layout (ground truth - cheat!)
  {C.GREEN}help{C.RESET} / {C.GREEN}h{C.RESET}                 Show this help
  {C.GREEN}quit{C.RESET} / {C.GREEN}x{C.RESET}                 Quit

{C.DIM}Actions can also be typed in raw format: [Rotate(90), Observe()]{C.RESET}
""")


def print_status(mgr, step, max_steps):
    agent = mgr.agent
    pos = agent.pos.tolist()
    facing = ori_to_name(agent.ori)
    room_id = agent.room_id

    n_observed = len(mgr.observed_nodes)
    n_total = len(mgr.node_names)
    n_edges = len(mgr.known_edges)
    n_target = len(mgr.target_edges)

    print(f"""
{C.BOLD}Agent Status:{C.RESET}
  Position:  ({pos[0]}, {pos[1]})
  Facing:    {C.YELLOW}{facing}{C.RESET}
  Room:      {room_id}
  Step:      {step}/{max_steps}
  Cost:      {mgr.action_cost}

{C.BOLD}Coverage:{C.RESET}
  Nodes:     {n_observed}/{n_total} ({100*n_observed/n_total:.0f}%)
  Edges:     {n_edges}/{n_target} ({100*n_edges/n_target:.0f}%)
  Observed:  {', '.join(sorted(mgr.observed_items)) or 'none'}
""")


def print_map(mgr):
    """Show known objects as a cognitive map."""
    if not mgr.observed_items:
        print(f"\n  {C.DIM}No objects observed yet. Use 'observe' first.{C.RESET}\n")
        return

    print(f"\n{C.BOLD}Cognitive Map (observed objects):{C.RESET}")
    print(f"  {C.DIM}Agent at ({mgr.agent.pos[0]}, {mgr.agent.pos[1]}) facing {ori_to_name(mgr.agent.ori)}{C.RESET}")
    print()

    for obj in mgr.exploration_room.all_objects:
        if obj.name in mgr.observed_items:
            room_id = obj.room_id
            if isinstance(room_id, list):
                room_str = f"rooms {room_id}"
            else:
                room_str = f"room {room_id}"
            ori_str = ori_to_name(obj.ori) if hasattr(obj, 'has_orientation') and obj.has_orientation else ''
            print(f"  {C.GREEN}{obj.name:20s}{C.RESET} pos=({obj.pos[0]:2d}, {obj.pos[1]:2d})  {ori_str:6s}  {C.DIM}{room_str}{C.RESET}")

    unobserved = set(mgr.node_names) - mgr.observed_nodes
    if unobserved:
        print(f"\n  {C.RED}Unobserved: {', '.join(sorted(unobserved))}{C.RESET}")
    print()


def print_room_layout(room, agent):
    """Print the ground truth room layout (cheat view)."""
    mask = room.mask
    h, w = mask.shape

    # Build display grid
    obj_positions = {}
    for obj in room.all_objects:
        obj_positions[(int(obj.pos[0]), int(obj.pos[1]))] = obj.name[0].upper()

    agent_pos = (int(agent.pos[0]), int(agent.pos[1]))

    print(f"\n{C.BOLD}Room Layout (ground truth):{C.RESET}")
    print(f"  {C.DIM}Rows=X (top=0), Cols=Y (left=0){C.RESET}")
    print()

    # Header: column numbers
    print(f"     ", end='')
    for y in range(w):
        print(f"{y%10}", end='')
    print()

    for x in range(h):
        print(f"  {x:2d} ", end='')
        for y in range(w):
            cell = mask[x, y]
            pos = (x, y)

            if pos == agent_pos:
                # Agent with direction arrow
                arrows = {(0,1): '^', (1,0): '>', (0,-1): 'v', (-1,0): '<'}
                arrow = arrows.get(tuple(agent.ori), '@')
                print(f"{C.MAGENTA}{C.BOLD}{arrow}{C.RESET}", end='')
            elif pos in obj_positions:
                print(f"{C.GREEN}{C.BOLD}{obj_positions[pos]}{C.RESET}", end='')
            elif cell == 0:
                print(f"{C.DIM}#{C.RESET}", end='')
            elif cell == -1:
                print(' ', end='')
            elif cell == 100 or cell == 101:
                print(f"{C.YELLOW}D{C.RESET}", end='')
            elif 1 <= cell < 100:
                print(f"{C.DIM}.{C.RESET}", end='')
            else:
                print('?', end='')
        print()

    print()
    print(f"  {C.DIM}Legend: # wall, . floor, D door, @ agent, UPPERCASE = object initial{C.RESET}")
    print(f"  {C.DIM}Objects:{C.RESET}")
    for obj in room.all_objects:
        ori_str = ori_to_name(obj.ori) if obj.has_orientation else 'N/A'
        print(f"    {C.GREEN}{obj.name[0].upper()}{C.RESET} = {obj.name} ({obj.pos[0]},{obj.pos[1]}) facing {ori_str}")
    print()


def parse_command(raw_input, mgr):
    """Parse user input and return an action or command string."""
    cmd = raw_input.strip()
    if not cmd:
        return None, None

    parts = cmd.split(None, 1)
    verb = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else None

    # Meta commands
    if verb in ('help', 'h'):
        return 'help', None
    if verb in ('quit', 'x', 'exit'):
        return 'quit', None
    if verb in ('status', 's'):
        return 'status', None
    if verb in ('map', 'm'):
        return 'map', None
    if verb in ('room',):
        return 'room', None

    # Actions
    if verb in ('observe', 'o'):
        return 'action', '[Observe()]'
    if verb in ('rotate', 'r'):
        if arg is None:
            print(f"  {C.RED}Usage: rotate <degrees> (90, 180, 270, -90, -180, -270){C.RESET}")
            return None, None
        return 'action', f'[Rotate({arg}), Observe()]'
    if verb in ('jump', 'j'):
        if arg is None:
            print(f"  {C.RED}Usage: jump <object_name>{C.RESET}")
            return None, None
        return 'action', f'[JumpTo({arg}), Observe()]'
    if verb in ('query', 'q'):
        if arg is None:
            print(f"  {C.RED}Usage: query <object_name>{C.RESET}")
            return None, None
        return 'action', f'[Query({arg})]'
    if verb in ('term', 'done', 't'):
        return 'action', '[Term()]'

    # Try raw action format
    if cmd.startswith('['):
        return 'action', cmd

    print(f"  {C.RED}Unknown command: {verb}. Type 'help' for commands.{C.RESET}")
    return None, None


def run_game(args):
    print_banner()

    # Generate room
    rng = np.random.default_rng(args.seed)
    room, agent = RoomGenerator.generate_multi_room(
        n_objects=args.objects,
        room_num=args.rooms,
        topology=1,
        room_size=[args.size, args.size],
        np_random=rng
    )

    BaseAction.set_field_of_view(90)
    mgr = ExplorationManager(room, agent, seed=args.seed)

    max_steps = args.steps
    step = 0

    print(f"  {C.BOLD}Environment:{C.RESET} {args.rooms} rooms, {args.objects} objects per room, {args.size}x{args.size} grid")
    print(f"  {C.BOLD}Budget:{C.RESET} {max_steps} steps")
    print(f"  {C.BOLD}Agent starts at:{C.RESET} ({agent.pos[0]}, {agent.pos[1]}) facing {ori_to_name(agent.ori)}")
    print(f"  {C.DIM}Type 'help' for commands, 'room' to see layout (cheat){C.RESET}")
    print()

    # Auto observe at start
    print(f"{C.CYAN}--- Initial Observation ---{C.RESET}")
    result = mgr.execute_action(ObserveAction())
    print(f"  {result.message}")
    step += 1
    print()

    while step < max_steps:
        # Prompt
        pos = mgr.agent.pos.tolist()
        facing = ori_to_name(mgr.agent.ori)
        prompt = f"{C.BOLD}[Step {step}/{max_steps}] ({pos[0]},{pos[1]}) {facing}{C.RESET} > "

        try:
            raw = input(prompt)
        except (EOFError, KeyboardInterrupt):
            print(f"\n{C.YELLOW}Goodbye!{C.RESET}")
            break

        cmd_type, cmd_data = parse_command(raw, mgr)

        if cmd_type is None:
            continue
        elif cmd_type == 'help':
            print_help()
        elif cmd_type == 'quit':
            print(f"\n{C.YELLOW}Goodbye!{C.RESET}")
            break
        elif cmd_type == 'status':
            print_status(mgr, step, max_steps)
        elif cmd_type == 'map':
            print_map(mgr)
        elif cmd_type == 'room':
            print_room_layout(room, agent)
        elif cmd_type == 'action':
            action_seq = ActionSequence.parse(cmd_data)
            if action_seq is None:
                print(f"  {C.RED}Invalid action: {cmd_data}{C.RESET}")
                continue

            results = mgr.execute_action_sequence(action_seq)
            step += 1

            for r in results:
                if r.success:
                    print(f"  {C.GREEN}{r.message}{C.RESET}")
                else:
                    print(f"  {C.RED}{r.message}{C.RESET}")

            # Check termination
            if action_seq.final_action and action_seq.final_action.is_term():
                print(f"\n{C.CYAN}{'='*60}{C.RESET}")
                print(f"{C.BOLD}  Exploration terminated!{C.RESET}")
                print_status(mgr, step, max_steps)
                print_map(mgr)
                break

            print()

    # Final summary
    if step >= max_steps:
        print(f"\n{C.YELLOW}Step budget exhausted!{C.RESET}")
        print_status(mgr, step, max_steps)
        print_map(mgr)

    # Show summary
    summary = mgr.get_exp_summary()
    print(f"{C.BOLD}Exploration Summary:{C.RESET}")
    print(f"  Node coverage: {summary['node_coverage']:.1%}")
    print(f"  Edge coverage: {summary['edge_coverage']:.1%}")
    print(f"  Total steps:   {summary['n_exploration_steps']}")
    print(f"  Action cost:   {summary['action_cost']}")
    print()


def main():
    parser = argparse.ArgumentParser(description='BeliefFlow Text World Explorer')
    parser.add_argument('--rooms', type=int, default=2, help='Number of rooms (default: 2)')
    parser.add_argument('--objects', type=int, default=4, help='Objects per room (default: 4)')
    parser.add_argument('--size', type=int, default=8, help='Room grid size (default: 8)')
    parser.add_argument('--seed', type=int, default=42, help='Random seed (default: 42)')
    parser.add_argument('--steps', type=int, default=20, help='Max exploration steps (default: 20)')
    args = parser.parse_args()
    run_game(args)


if __name__ == '__main__':
    main()
