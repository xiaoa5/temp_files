"""
Environment adapter: wraps tos_base into BeliefFlow's interface.
"""

from __future__ import annotations
import sys
import os
import numpy as np

from .tos_paths import install_tos_sys_path

_base = install_tos_sys_path(__file__)

try:
    from tos_base import RoomGenerator, ExplorationManager, BaseAction
    from tos_base.actions.actions import (
        ObserveAction, RotateAction, MoveAction, QueryAction, TermAction,
        ActionSequence,
    )
    from tos_base.core.object import Agent as TosAgent
except ModuleNotFoundError as exc:
    raise ModuleNotFoundError(
        f"Failed to import Theory-of-Space from {_base}. "
        "Ensure the upstream repo is present and installed correctly."
    ) from exc

from ..core.state import SharedState, AgentPose, ObjectBelief
from ..core.schemas import ExecuteResult
from ..engine.registry import PrimitiveRegistry, PrimitiveCall


class TextWorldEnv:
    """
    Wraps tos_base's room + ExplorationManager for BeliefFlow.

    Provides:
      - reset(): create a new room, return initial SharedState
      - execute(action_str): execute action, return ExecuteResult
      - ground_truth(): return ground truth object positions (for evaluation)
    """

    def __init__(
        self,
        n_rooms: int = 2,
        n_objects: int = 4,
        room_size: int = 8,
        seed: int = 42,
        max_steps: int = 20,
        fov: int = 90,
        registry: PrimitiveRegistry | None = None,
    ):
        self.n_rooms = n_rooms
        self.n_objects = n_objects
        self.room_size = room_size
        self.seed = seed
        self.max_steps = max_steps
        self.fov = fov

        # Phase 1.5: every env carries a PrimitiveRegistry. Default = the 5 standard primitives.
        # LLM agents in Phase 2 will read registry.tool_specs() / api_documentation().
        self.registry: PrimitiveRegistry = registry or PrimitiveRegistry()

        self.room = None
        self.agent = None
        self.mgr: ExplorationManager | None = None

    def reset(self) -> SharedState:
        """Generate room and return initial SharedState."""
        rng = np.random.default_rng(self.seed)
        self.room, self.agent = RoomGenerator.generate_multi_room(
            n_objects=self.n_objects,
            room_num=self.n_rooms,
            topology=1,
            room_size=[self.room_size, self.room_size],
            np_random=rng,
        )
        BaseAction.set_field_of_view(self.fov)
        self.mgr = ExplorationManager(self.room, self.agent, seed=self.seed)

        # Build initial SharedState
        state = SharedState(
            step=0,
            max_steps=self.max_steps,
            total_rooms=self.n_rooms,
            agent=AgentPose(
                position=self.agent.pos.tolist(),
                facing=self.agent.ori.tolist(),
                room_id=int(self.agent.room_id),
            ),
        )

        # Register all objects as unobserved
        for obj in self.room.all_objects:
            is_gate = hasattr(obj, 'ori_by_room')  # Gate has ori_by_room
            state.objects[obj.name] = ObjectBelief(
                name=obj.name,
                has_orientation=obj.has_orientation,
                is_gate=is_gate,
            )

        return state

    def execute(self, action_str: str, state: SharedState) -> ExecuteResult:
        """
        Execute an action and return structured result.

        action_str: e.g. "Rotate(90)" or "JumpTo(chair)" or "Observe()" or "Term()"

        Phase 1.5: routes through PrimitiveRegistry for validation. The string is
        parsed into a typed PrimitiveCall, which both validates schema and serves
        as the canonical interface for Phase 2 LLM tool calling.
        Behavior is preserved: if parsing fails we still try the raw string
        (so any non-registered legacy actions remain functional).
        """
        full_action = action_str.strip()

        # Validate via the registry (no behavior change on success)
        try:
            call = self.registry.parse_action_string(full_action)
            full_action = self.registry.to_action_string(call)
        except (ValueError, KeyError):
            # Unknown / unparsable: fall back to passing the raw string through.
            pass

        # ── MoveForward: custom primitive not in tos_base ──────────
        # Walk the agent forward N cells along its facing direction,
        # stopping early at walls / room boundaries. Then auto-Observe.
        if full_action.startswith('MoveForward('):
            return self._execute_move_forward(full_action, state)

        # After MoveForward the agent may be on an empty cell where tos_base's
        # anchor resolution crashes. In that case we execute the motion action
        # directly (bypassing ActionSequence) and observe with free_position.
        if not self._agent_on_object():
            if full_action.startswith('Rotate('):
                return self._execute_off_object_rotate(full_action, state)
            elif full_action.startswith('JumpTo('):
                return self._execute_off_object_jumpto(full_action, state)
            elif full_action.startswith('Observe('):
                return self._observe_free_position(state)
            # Term / Query fall through to normal path (no anchor needed)

        # If it's a movement action, append Observe() automatically
        if full_action.startswith(('Rotate(', 'JumpTo(')):
            seq_str = f'[{full_action}, Observe()]'
        elif full_action.startswith('Observe('):
            seq_str = f'[{full_action}]'
        elif full_action.startswith('Term('):
            seq_str = f'[{full_action}]'
        elif full_action.startswith('Query('):
            seq_str = f'[{full_action}]'
        else:
            seq_str = f'[{full_action}]'

        action_seq = ActionSequence.parse(seq_str)
        if action_seq is None:
            return ExecuteResult(
                success=False,
                action_type="invalid",
                feedback=f"Invalid action: {action_str}",
            )

        results = self.mgr.execute_action_sequence(action_seq)

        # Aggregate results
        success = all(r.success for r in results)
        feedback_parts = []
        raw_observation = None
        terminated = False

        for r in results:
            feedback_parts.append(r.message)
            if r.action_type == 'observe' and r.success:
                raw_observation = r.message
            if r.data.get('terminated', False):
                terminated = True

        # Determine action type
        if action_seq.final_action and action_seq.final_action.is_term():
            action_type = "term"
        elif any(isinstance(a, RotateAction) for a in action_seq.motion_actions):
            action_type = "rotate"
        elif any(isinstance(a, MoveAction) for a in action_seq.motion_actions):
            action_type = "move"
        elif isinstance(action_seq.final_action, ObserveAction):
            action_type = "observe"
        elif isinstance(action_seq.final_action, QueryAction):
            action_type = "query"
        else:
            action_type = "unknown"

        # Get updated agent pose from manager
        new_pos = self.mgr.agent.pos.tolist()
        new_facing = self.mgr.agent.ori.tolist()

        # Update room_id in state
        normalized_room_id = self._normalize_state_room_id(
            self.mgr.agent.room_id,
            state.agent.room_id,
        )
        if normalized_room_id is not None:
            state.agent.room_id = normalized_room_id

        # Update coverage
        state.node_coverage = len(self.mgr.observed_nodes) / len(self.mgr.node_names)
        state.edge_coverage = len(self.mgr.known_edges) / len(self.mgr.target_edges)

        return ExecuteResult(
            success=success,
            action_type=action_type,
            feedback="\n".join(feedback_parts),
            raw_observation=raw_observation,
            new_position=new_pos,
            new_facing=new_facing,
            terminated=terminated,
        )

    def execute_call(self, call: PrimitiveCall, state: SharedState) -> ExecuteResult:
        """
        Phase 1.5: execute a structured PrimitiveCall directly (no string parsing).
        Phase 2 LLM Planner will use this entry point.
        """
        action_str = self.registry.to_action_string(call)
        return self.execute(action_str, state)

    # ── Off-object handlers (agent on empty cell after MoveForward) ──

    def _execute_off_object_rotate(self, action_str: str, state: SharedState) -> ExecuteResult:
        """Rotate when agent is on an empty cell — call RotateAction directly."""
        import re
        m = re.match(r'Rotate\(([0-9-]+)\)', action_str)
        if not m:
            return ExecuteResult(success=False, action_type="rotate",
                                feedback=f"Invalid Rotate syntax: {action_str}")
        degrees = int(m.group(1))
        rot = RotateAction(degrees)
        result = rot.execute(self.room, self.mgr.agent)
        # Free observe after rotation
        obs_result = self._run_free_observe()
        feedback = result.message + "\n" + obs_result.message
        raw_obs = obs_result.message if obs_result.success else None
        new_pos = self.mgr.agent.pos.tolist()
        new_facing = self.mgr.agent.ori.tolist()
        # Update room_id + coverage
        self._sync_room_and_coverage(state)
        return ExecuteResult(
            success=result.success, action_type="rotate",
            feedback=feedback, raw_observation=raw_obs,
            new_position=new_pos, new_facing=new_facing,
            terminated=False,
        )

    def _execute_off_object_jumpto(self, action_str: str, state: SharedState) -> ExecuteResult:
        """JumpTo when agent is on an empty cell — call MoveAction directly."""
        import re
        m = re.match(r'JumpTo\((.+)\)', action_str)
        if not m:
            return ExecuteResult(success=False, action_type="move",
                                feedback=f"Invalid JumpTo syntax: {action_str}")
        target = m.group(1).strip()
        move = MoveAction(target)
        result = move.execute(
            self.room, self.mgr.agent,
            observed_items=self.mgr.observed_items,
            move_anyway=False,
        )
        # Update observed_items for the target if jump succeeded
        if result.success:
            self.mgr.observed_items.add(target)
        # Observe (may now be on an object — check)
        if self._agent_on_object():
            # Back on an object — can use normal observe
            obs_seq = ActionSequence.parse('[Observe()]')
            obs_results = self.mgr.execute_action_sequence(obs_seq)
            obs_feedback = " ".join(r.message for r in obs_results)
            raw_obs = next((r.message for r in obs_results if r.action_type == 'observe' and r.success), None)
        else:
            obs_result = self._run_free_observe()
            obs_feedback = obs_result.message
            raw_obs = obs_result.message if obs_result.success else None
        feedback = result.message + "\n" + obs_feedback
        new_pos = self.mgr.agent.pos.tolist()
        new_facing = self.mgr.agent.ori.tolist()
        self._sync_room_and_coverage(state)
        return ExecuteResult(
            success=result.success, action_type="move",
            feedback=feedback, raw_observation=raw_obs,
            new_position=new_pos, new_facing=new_facing,
            terminated=False,
        )

    def _sync_room_and_coverage(self, state: SharedState):
        """Sync room_id and coverage from tos_base agent to state."""
        normalized_room_id = self._normalize_state_room_id(
            self.mgr.agent.room_id,
            state.agent.room_id,
        )
        if normalized_room_id is not None:
            state.agent.room_id = normalized_room_id
        state.node_coverage = len(self.mgr.observed_nodes) / len(self.mgr.node_names)
        state.edge_coverage = len(self.mgr.known_edges) / len(self.mgr.target_edges)

    def _agent_on_object(self) -> bool:
        """Check if the tos_base agent is standing on any object's position."""
        for obj in self.room.all_objects:
            if np.allclose(obj.pos, self.mgr.agent.pos):
                return True
        # Also check initial position
        if np.allclose(self.mgr.agent.pos, self.mgr.init_pos):
            return True
        return False

    def _run_free_observe(self):
        """Run ObserveAction with free_position=True and update coverage."""
        obs_action = ObserveAction()
        obs_result = obs_action.execute(
            self.room, self.mgr.agent, free_position=True,
            neglect_objects=[],
        )
        if obs_result.success:
            for name in obs_result.data.get('visible_objects', []):
                self.mgr.observed_items.add(name)
                if name in self.mgr.node_names:
                    self.mgr.observed_nodes.add(name)
        return obs_result

    def _observe_free_position(self, state: SharedState) -> ExecuteResult:
        """Standalone Observe when agent is on an empty cell."""
        obs_result = self._run_free_observe()
        raw_obs = obs_result.message if obs_result.success else None
        state.node_coverage = len(self.mgr.observed_nodes) / len(self.mgr.node_names)
        state.edge_coverage = len(self.mgr.known_edges) / len(self.mgr.target_edges)
        return ExecuteResult(
            success=True,
            action_type="observe",
            feedback=obs_result.message,
            raw_observation=raw_obs,
            new_position=self.mgr.agent.pos.tolist(),
            new_facing=self.mgr.agent.ori.tolist(),
            terminated=False,
        )

    def _execute_move_forward(self, action_str: str, state: SharedState) -> ExecuteResult:
        """Walk agent forward to the midpoint between current pos and the wall
        ahead, then Observe.

        Not a tos_base native action — we manipulate agent.pos directly.
        The planner only chooses the direction (via Rotate); the distance is
        computed automatically as floor(wall_distance / 2), giving the agent
        a vantage in the middle of the open space ahead.
        """
        agent = self.mgr.agent
        ori = agent.ori  # e.g. [0,1] for north
        mask = self.room.mask
        original_room_id = agent.room_id

        # 1) Scan forward to find wall distance
        wall_dist = 0
        scan_pos = agent.pos.copy()
        while True:
            next_pos = scan_pos + ori
            x, y = int(next_pos[0]), int(next_pos[1])
            if x < 0 or y < 0 or x >= mask.shape[0] or y >= mask.shape[1]:
                break
            if mask[x, y] <= 0:
                break
            wall_dist += 1
            scan_pos = next_pos

        # 2) Move to midpoint
        target_steps = max(wall_dist // 2, 1) if wall_dist > 0 else 0
        actual_steps = 0
        for _ in range(target_steps):
            next_pos = agent.pos + ori
            x, y = int(next_pos[0]), int(next_pos[1])
            if x < 0 or y < 0 or x >= mask.shape[0] or y >= mask.shape[1]:
                break
            if mask[x, y] <= 0:
                break
            agent.pos = next_pos
            actual_steps += 1

        # Update room_id from mask (mask value = room_id for walkable cells)
        cell_val = int(mask[int(agent.pos[0]), int(agent.pos[1])])
        if actual_steps > 0 and cell_val > 0:
            agent.room_id = cell_val

        # Auto-observe at the new position (always free_position since
        # MoveForward may land on an empty cell).
        obs_result = self._run_free_observe()
        raw_obs = obs_result.message if obs_result.success else None
        obs_feedback = obs_result.message

        # Build feedback
        if actual_steps == 0:
            agent.room_id = original_room_id
            feedback = f"MoveForward(): blocked — wall immediately ahead. {obs_feedback}"
            success = False
        else:
            feedback = (
                f"MoveForward(): walked {actual_steps} cells to midpoint "
                f"(wall was {wall_dist} cells ahead). {obs_feedback}"
            )
            success = True

        new_pos = agent.pos.tolist()
        new_facing = agent.ori.tolist()

        # Update room_id on state
        room_id = agent.room_id
        normalized_room_id = self._normalize_state_room_id(
            room_id,
            state.agent.room_id,
        )
        if normalized_room_id is not None:
            state.agent.room_id = normalized_room_id

        # Update coverage
        state.node_coverage = len(self.mgr.observed_nodes) / len(self.mgr.node_names)
        state.edge_coverage = len(self.mgr.known_edges) / len(self.mgr.target_edges)

        return ExecuteResult(
            success=success,
            action_type="move",
            feedback=feedback,
            raw_observation=raw_obs,
            new_position=new_pos,
            new_facing=new_facing,
            terminated=False,
        )

    def ground_truth(self) -> dict:
        """Return ground truth object positions for evaluation."""
        gt = {}
        for obj in self.room.all_objects:
            ori_map = {(0,1): "north", (1,0): "east", (0,-1): "south", (-1,0): "west"}
            gt[obj.name] = {
                "position": obj.pos.tolist(),
                "facing": ori_map.get(tuple(obj.ori), "unknown"),
                "room_id": obj.room_id if not isinstance(obj.room_id, list) else obj.room_id,
                "has_orientation": obj.has_orientation,
            }
        return gt

    @staticmethod
    def _normalize_state_room_id(
        room_id: int | list[int] | None,
        previous_room_id: int | None,
    ) -> int | None:
        """Collapse tos_base's multi-room gate state into a stable harness room id.

        JumpTo(gate) places the agent on a shared gate cell and tos_base reports
        `agent.room_id` as a two-room list. For controller semantics we preserve
        the previous room context until the agent actually steps through the gate.
        """
        if isinstance(room_id, list):
            if previous_room_id is not None:
                normalized = int(previous_room_id)
                if normalized in {int(r) for r in room_id}:
                    return normalized
            return int(room_id[0]) if room_id else previous_room_id
        if room_id is None:
            return previous_room_id
        return int(room_id)
