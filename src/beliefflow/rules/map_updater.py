"""
Rule-based map updater: write parsed observations into SharedState.

Handles:
  - Egocentric → allocentric position estimation
  - Object belief creation and update
  - Confidence scoring
"""

from __future__ import annotations
import math
from ..core.state import GateCandidate, SharedState, ObjectBelief
from ..core.schemas import ParserOutput, MapUpdateResult, ObjectUpdate, PreUpdateSnapshot


# Distance bin → approximate euclidean distance
DIST_BIN_TO_VALUE = {
    'same distance': 0.0,
    'near': 1.0,
    'mid distance': 3.0,
    'slightly far': 6.0,
    'far': 12.0,
    'very far': 24.0,
}

# Egocentric direction → angle offset from agent facing (degrees, clockwise positive)
EGO_DIR_TO_ANGLE = {
    'front-left': -35.0,
    'front-slight-left': -15.0,
    'front': 0.0,
    'front-slight-right': 15.0,
    'front-right': 35.0,
}

# Facing label → orientation vector (relative to agent facing)
FACING_TO_ORI = {
    'forward': 'same_as_agent',
    'backward': 'opposite_to_agent',
    'left': 'left_of_agent',
    'right': 'right_of_agent',
}

# Agent facing vector → absolute direction name
ORI_VEC_TO_NAME = {
    (0, 1): 'north',
    (1, 0): 'east',
    (0, -1): 'south',
    (-1, 0): 'west',
}


def _gate_candidate_id(room_id: int, label: str) -> str:
    safe_label = "".join(ch if ch.isalnum() else "_" for ch in label).strip("_").lower()
    return f"gatecand_r{room_id}_{safe_label or 'unknown'}"


def _updated_label_posterior(
    current: dict[str, float],
    seen_count: int,
    observed_label: str,
) -> dict[str, float]:
    weights = {
        label: probability * max(seen_count, 0)
        for label, probability in current.items()
    }
    weights[observed_label] = weights.get(observed_label, 0.0) + 1.0
    total = sum(weights.values()) or 1.0
    return {
        label: round(weight / total, 3)
        for label, weight in sorted(weights.items())
        if weight > 0
    }


def _rotate_vector(vx: float, vy: float, angle_deg: float) -> tuple[float, float]:
    """Rotate vector by angle (clockwise positive)."""
    rad = math.radians(-angle_deg)  # negative because math convention is CCW
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    return vx * cos_a - vy * sin_a, vx * sin_a + vy * cos_a


def _resolve_facing(ego_facing: str | None, agent_facing: list[int]) -> str | None:
    """Convert egocentric facing to allocentric facing name."""
    if ego_facing is None:
        return None
    if 'wall' in ego_facing:
        # Gate facing like "on left wall" — store as-is for now
        return ego_facing

    af = tuple(agent_facing)
    agent_dir_name = ORI_VEC_TO_NAME.get(af, 'north')

    if ego_facing == 'forward':
        return agent_dir_name
    elif ego_facing == 'backward':
        opposites = {'north': 'south', 'south': 'north', 'east': 'west', 'west': 'east'}
        return opposites.get(agent_dir_name, agent_dir_name)
    elif ego_facing == 'right':
        rights = {'north': 'east', 'east': 'south', 'south': 'west', 'west': 'north'}
        return rights.get(agent_dir_name, agent_dir_name)
    elif ego_facing == 'left':
        lefts = {'north': 'west', 'west': 'south', 'south': 'east', 'east': 'north'}
        return lefts.get(agent_dir_name, agent_dir_name)

    return ego_facing


class RuleMapUpdater:
    """Update SharedState with parsed observations."""

    @staticmethod
    def _update_gate_candidate(
        state: SharedState,
        *,
        room_id: int,
        observed_label: str,
        position_estimate: list[int],
        heading_estimate: str | None,
    ) -> None:
        candidate_id = _gate_candidate_id(room_id, observed_label)
        candidate = state.gate_candidates.get(candidate_id)
        if candidate is None:
            state.gate_candidates[candidate_id] = GateCandidate(
                candidate_id=candidate_id,
                observed_from_room=room_id,
                position_estimate=list(position_estimate),
                heading_estimate=heading_estimate,
                label_posterior={observed_label: 1.0},
                seen_count=1,
                last_seen_step=state.step,
                status="raw",
            )
        else:
            candidate.position_estimate = list(position_estimate)
            candidate.heading_estimate = heading_estimate
            candidate.label_posterior = _updated_label_posterior(
                candidate.label_posterior,
                candidate.seen_count,
                observed_label,
            )
            candidate.seen_count += 1
            candidate.last_seen_step = state.step
            if candidate.status != "dead":
                candidate.status = "pending_probe"
        room_candidates = state.gate_candidates_by_room.setdefault(room_id, [])
        if candidate_id not in room_candidates:
            room_candidates.append(candidate_id)

    def update(self, parsed: ParserOutput, state: SharedState) -> MapUpdateResult:
        updates = []
        new_discovered = []
        reconfirmed = []
        snapshot: dict[str, PreUpdateSnapshot] = {}

        if parsed.no_objects_visible:
            return MapUpdateResult(updates=updates)

        agent_pos = state.agent.position
        agent_facing = state.agent.facing

        for vo in parsed.visible_objects:
            # Estimate allocentric position
            dist_val = DIST_BIN_TO_VALUE.get(vo.dist, 3.0)
            angle_offset = EGO_DIR_TO_ANGLE.get(vo.ego_dir, 0.0)

            # Agent facing as angle
            fx, fy = float(agent_facing[0]), float(agent_facing[1])
            # Rotate agent facing by ego angle offset
            dx, dy = _rotate_vector(fx, fy, angle_offset)
            # Normalize and scale by distance
            length = math.sqrt(dx * dx + dy * dy) or 1.0
            dx, dy = dx / length * dist_val, dy / length * dist_val

            est_x = round(agent_pos[0] + dx)
            est_y = round(agent_pos[1] + dy)

            # Resolve facing
            facing_allo = _resolve_facing(vo.facing, agent_facing)

            # Confidence based on distance (closer = more confident)
            confidence = max(0.3, 1.0 - dist_val / 30.0)

            update = ObjectUpdate(
                name=vo.name,
                position_estimate=[est_x, est_y],
                facing_estimate=facing_allo,
                confidence=confidence,
                room_id=state.agent.room_id,
                is_gate=vo.is_gate,
            )
            updates.append(update)

            if vo.is_gate:
                self._update_gate_candidate(
                    state,
                    room_id=state.agent.room_id,
                    observed_label=vo.name,
                    position_estimate=[est_x, est_y],
                    heading_estimate=facing_allo,
                )

            # Apply to state
            if vo.name in state.objects:
                obj = state.objects[vo.name]
                was_observed = obj.observed

                # Snapshot OLD belief BEFORE overwriting, so ConflictChecker
                # can compare old-vs-new instead of new-vs-new.
                snapshot[vo.name] = PreUpdateSnapshot(
                    name=vo.name,
                    position=list(obj.position) if obj.position is not None else None,
                    facing=obj.facing,
                    confidence=obj.confidence,
                    last_seen_step=obj.last_seen_step,
                    was_observed=was_observed,
                )

                obj.position = [est_x, est_y]
                obj.facing = facing_allo
                obj.confidence = confidence
                obj.observed = True
                obj.last_seen_step = state.step
                # For gates this remains perception/debug context only.
                # Controller topology must not treat it as structural truth.
                obj.room_id = state.agent.room_id
                obj.is_gate = vo.is_gate
                obj.last_ego_dir = vo.ego_dir
                obj.last_dist = vo.dist
                obj.last_observed_from = list(agent_pos)
                obj.last_observed_facing = list(agent_facing)

                if was_observed:
                    reconfirmed.append(vo.name)
                else:
                    new_discovered.append(vo.name)
            else:
                # Unknown object — add it
                state.objects[vo.name] = ObjectBelief(
                    name=vo.name,
                    position=[est_x, est_y],
                    facing=facing_allo,
                    confidence=confidence,
                    observed=True,
                    last_seen_step=state.step,
                    # For gates this remains perception/debug context only.
                    # Controller topology must not treat it as structural truth.
                    room_id=state.agent.room_id,
                    is_gate=vo.is_gate,
                    last_ego_dir=vo.ego_dir,
                    last_dist=vo.dist,
                    last_observed_from=list(agent_pos),
                    last_observed_facing=list(agent_facing),
                )
                new_discovered.append(vo.name)

        return MapUpdateResult(
            updates=updates,
            new_objects_discovered=new_discovered,
            objects_reconfirmed=reconfirmed,
            pre_update_snapshot=snapshot,
        )
