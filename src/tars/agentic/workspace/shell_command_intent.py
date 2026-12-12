"""Conservative command-shape recognition for planning, not shell authorization.

Only known inspection/validation/delivery forms bypass the post-delivery gate.
Unknown syntax still requires a plan; normal execution safety checks remain in force.
"""
from __future__ import annotations

import re
import shlex

# A quoted literal PR body is data, even when it contains shell-looking text.
_LITERAL_BODY = re.compile(
    r'(?P<flag>--body|-b)\s+"\$\(cat\s+<<\s*\'(?P<tag>\w+)\'\n'
    r'(?P<body>.*?)\n(?P=tag)\s*\)"', re.DOTALL,
)


def command_steps(command: str) -> list[list[str]] | None:
    def literal_body(match: re.Match[str]) -> str:
        if match["tag"] in match["body"].splitlines():
            return match[0]  # An earlier delimiter could hide executable shell code.
        return match["flag"] + " __literal_pr_body__"

    command = _LITERAL_BODY.sub(literal_body, command)
    if not command.strip() or any(char in command for char in ("$", "`", "\\")):
        return None
    try:
        lexer = shlex.shlex(command.replace("\n", ";"), posix=True, punctuation_chars=";&|()<>")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        return None
    steps: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token in {"&&", "||", ";"}:
            if not current:
                return None
            steps.append(current)
            current = []
        elif any(char in token for char in "<>()") or token in {"&", "|"}:
            return None
        else:
            current.append(token)
    if current:
        steps.append(current)
    return steps or None


def _git_args(args: list[str]) -> list[str]:
    args = args[1:]
    while args:
        if args[0] == "--no-pager":
            args = args[1:]
        elif args[0] == "-C" and len(args) > 2:
            args = args[2:]
        else:
            break
    return args


def step_kind(args: list[str]) -> str:
    if not args:
        return "unknown"
    if args[0] == "cd" and len(args) == 2:
        return "inspect"
    if args[0] in {"pwd", "ls"}:
        return "inspect"
    if args[0] == "wc" and len(args) > 1:
        safe_options = {
            "-c", "-m", "-l", "-w", "-L", "--bytes", "--chars", "--lines",
            "--words", "--max-line-length", "--help", "--version",
        }
        if all(not arg.startswith("-") or arg in safe_options for arg in args[1:]):
            return "inspect"
    if args[0] == "git":
        args = _git_args(args)
        if not args:
            return "unknown"
        verb, *options = args
        if verb == "remote" and (not options or options in (["-v"], ["--verbose"])):
            return "inspect"
        if verb == "symbolic-ref" and len(options) == 1 and not options[0].startswith("-"):
            return "inspect"
        if verb == "push":
            return "push"
        if verb in {"status", "log", "show", "diff", "rev-parse", "ls-remote"}:
            forbidden = {
                "--output", "--ext-diff", "--textconv", "--exec-path", "--upload-pack", "--exec",
            }
            if any(
                option.startswith("--") and option != "--" and
                any(flag.startswith(option.split("=", 1)[0]) for flag in forbidden)
                for option in options
            ):
                return "unknown"
            return "inspect"
        if verb == "branch" and (
            not options or options == ["--show-current"] or
            set(options) <= {"-a", "-r", "-v", "-vv", "--list", "--all", "--remotes"}
        ):
            return "inspect"
    if args[:2] == ["gh", "pr"] and len(args) > 2:
        if args[2] in {"view", "checks", "status", "list"}:
            return "inspect"
        if args[2] == "create":
            return "pr_create"
    if args[:2] == ["gh", "run"] and len(args) > 2 and args[2] in {"list", "view"}:
        return "inspect"
    if args[0] == "pytest" or args[:3] in (["python", "-m", "pytest"], ["python3", "-m", "pytest"]):
        return "validate"
    if (args[:2] in (["npm", "test"], ["bazel", "build"], ["bazel", "test"])
            or args[:3] == ["npm", "run", "test"]):
        return "validate"
    return "unknown"


def command_kinds(command: str) -> list[str]:
    steps = command_steps(command)
    return [step_kind(step) for step in steps] if steps else ["unknown"]


def is_inspection_command(command: str) -> bool:
    return all(kind == "inspect" for kind in command_kinds(command))
