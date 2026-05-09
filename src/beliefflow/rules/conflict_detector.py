"""
Rule-based conflict detector and termination checker.
"""

from __future__ import annotations
from ..core.state import SharedState
from ..core.schemas import MapUpdateResult, ConflictCheckResult, ConflictDetail


# Position deviation threshold to flag a conflict
POSITION_THRESHOLD = 3  # grid cells


class RuleConflictChecker:
    """Check for conflicts and termination conditions."""

    def check(self, update_result: MapUpdateResult, state: SharedState) -> ConflictCheckResult:
        conflicts = []

        # Check reconfirmed objects for position/facing drift.
        # IMPORTANT: MapUpdater has already overwritten state.objects[name]
        # with the NEW belief by the time we run. Comparing against
        # state.objects would be new-vs-new (always clean). We must read
        # the OLD belief from update_result.pre_update_snapshot instead.
        snapshot = update_result.pre_update_snapshot
        for obj_update in update_result.updates:
            name = obj_update.name
            old = snapshot.get(name)
            if old is None or not old.was_observed:
                # Never seen before, or not in snapshot — no prior belief to
                # conflict with.
                continue
            if old.position is None or obj_update.position_estimate is None:
                continue

            # Position conflict (old vs new)
            dx = abs(old.position[0] - obj_update.position_estimate[0])
            dy = abs(old.position[1] - obj_update.position_estimate[1])
            if dx + dy > POSITION_THRESHOLD and old.last_seen_step is not None:
                conflicts.append(ConflictDetail(
                    object_name=name,
                    conflict_type="position",
                    old_value=f"({old.position[0]},{old.position[1]})",
                    new_value=f"({obj_update.position_estimate[0]},{obj_update.position_estimate[1]})",
                    severity="medium" if dx + dy > POSITION_THRESHOLD * 2 else "low",
                ))

            # Facing conflict (old vs new)
            if (old.facing and obj_update.facing_estimate
                    and old.facing != obj_update.facing_estimate
                    and 'wall' not in (old.facing or '')
                    and 'wall' not in (obj_update.facing_estimate or '')):
                conflicts.append(ConflictDetail(
                    object_name=name,
                    conflict_type="facing",
                    old_value=old.facing,
                    new_value=obj_update.facing_estimate,
                    severity="low",
                ))

        # Termination conditions
        should_terminate = False
        termination_reason = None

        # Budget exhausted
        if state.remaining_steps() <= 0:
            should_terminate = True
            termination_reason = "step budget exhausted"

        # Full coverage
        elif state.node_coverage >= 1.0:
            should_terminate = True
            termination_reason = f"full node coverage ({state.node_coverage:.0%})"

        return ConflictCheckResult(
            has_conflicts=len(conflicts) > 0,
            conflicts=conflicts,
            should_terminate=should_terminate,
            termination_reason=termination_reason,
        )
