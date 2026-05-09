"""FSM state definitions and transitions."""

from enum import Enum


class FSMState(str, Enum):
    """
    FSM states for the BeliefFlow exploration loop.

    Flow:
        INIT → PLAN → EXECUTE → PARSE → UPDATE → CHECK ──→ PLAN (loop)
                                                         ├→ REVISE → PLAN
                                                         └→ DONE
    """
    INIT    = "INIT"      # Initialize environment and shared state
    PLAN    = "PLAN"      # PlannerAgent selects next action
    EXECUTE = "EXECUTE"   # Execute action in environment, get observation
    PARSE   = "PARSE"     # ParserAgent extracts structured observation
    UPDATE  = "UPDATE"    # MapUpdater writes observation into SharedState
    CHECK   = "CHECK"     # Check for conflicts and termination
    REVISE  = "REVISE"    # RevisionAgent resolves conflicts
    DONE    = "DONE"      # Episode finished


# Transition table
TRANSITIONS = {
    FSMState.INIT:    FSMState.PLAN,
    FSMState.PLAN:    FSMState.EXECUTE,
    FSMState.EXECUTE: FSMState.PARSE,
    FSMState.PARSE:   FSMState.UPDATE,
    FSMState.UPDATE:  FSMState.CHECK,
    # CHECK has conditional transitions, handled in controller
    FSMState.REVISE:  FSMState.PLAN,
    # DONE is terminal
}


def next_state_after_check(
    should_terminate: bool,
    has_conflicts: bool,
) -> FSMState:
    """Determine next state after CHECK."""
    if should_terminate:
        return FSMState.DONE
    if has_conflicts:
        return FSMState.REVISE
    return FSMState.PLAN
