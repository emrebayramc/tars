"""Load executable runners only when dispatching, not while defining tool schemas."""
from __future__ import annotations


def run_shell_subagent(*args, **kwargs):
    from tars.agentic.subagents.shell import run_shell_subagent as run

    return run(*args, **kwargs)


def run_general_subagent(*args, **kwargs):
    from tars.agentic.subagents.general import run_general_subagent as run

    return run(*args, **kwargs)


def run_best_of_n(*args, **kwargs):
    from tars.agentic.subagents.best_of_n import run_best_of_n as run

    return run(*args, **kwargs)
