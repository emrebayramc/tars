"""Live model statuses and the historical statuses retained in turn metrics."""
from typing import Literal, get_args

TerminalStatus = Literal["completed", "needs_input", "blocked", "working"]
TurnOutcomeStatus = Literal[TerminalStatus, "checkpoint", "unclassified"]

TERMINAL_STATUSES = get_args(TerminalStatus)
TURN_OUTCOME_STATUSES = frozenset(get_args(TurnOutcomeStatus))
