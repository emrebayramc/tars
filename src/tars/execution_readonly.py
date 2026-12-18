"""Positively compiled read-only shell commands."""
from __future__ import annotations

import os
import posixpath
import re
import shlex
from collections.abc import Callable
from pathlib import Path


def _path(value: str, cwd: str, root: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("invalid operand")
    path = Path(value) if Path(value).is_absolute() else Path(cwd) / value
    resolved = str(path.resolve())
    if os.path.commonpath([resolved, root]) != root:
        raise ValueError("operand outside pinned root")
    return resolved


# Positive full-token grammar, intentionally small. Quoted literals are fine;
# expansion, shell operators, assignments and unknown options are not.
_LITERAL = re.compile(r"^[A-Za-z0-9_./:@%+,= -]+$")
_GIT_PREFIX = [
    "/usr/bin/git",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.pager=cat",
    "-c",
    "diff.external=",
    "-c",
    "log.showSignature=false",
    "--no-pager",
]


def compile_readonly(
    command: str, cwd: str, root: str, *, path_mapper: Callable[[str, str, str], str] = _path
) -> list[str] | None:
    if (
        not isinstance(command, str)
        or len(command) > 4096
        or any(c in command for c in "\n\r\x00;$`|&<>\\*?{}[]~!")
    ):
        return None
    try:
        tokens = shlex.split(command, posix=True)
        if not tokens or len(tokens) > 32 or any(not _LITERAL.fullmatch(t) for t in tokens):
            return None
        cmd, rest = tokens[0], tokens[1:]
        if cmd == "pwd" and rest in ([], ["-P"]):
            return ["/bin/pwd", "-P"]
        if cmd == "ls":
            flags = []
            while rest and rest[0] in {"-a", "-l", "-la", "-al", "-1"}:
                flags.append(rest.pop(0))
            if len(rest) > 8 or any(t.startswith("-") for t in rest):
                return None
            return ["/bin/ls", *flags, "--", *[path_mapper(t, cwd, root) for t in (rest or ["."])]]
        if cmd in {"head", "tail"}:
            if len(rest) < 3 or rest[0] != "-n" or not rest[1].isdigit():
                return None
            if not 1 <= int(rest[1]) <= 200 or len(rest[2:]) > 4:
                return None
            if any(t.startswith("-") for t in rest[2:]):
                return None
            return [
                "/usr/bin/" + cmd,
                "-n",
                str(int(rest[1])),
                *[path_mapper(t, cwd, root) for t in rest[2:]],
            ]
        if cmd == "git":
            if cwd != root:
                return None
            root_prefix = root if root.endswith("/") else root + "/"
            git_dir = posixpath.normpath(posixpath.join(root, ".git"))
            if not git_dir.startswith(root_prefix):
                return None
            if path_mapper is _path and (
                os.path.islink(git_dir)
                or not os.path.isdir(git_dir)
                or os.path.realpath(git_dir) != git_dir
            ):
                return None
            prefix = [*_GIT_PREFIX, "--git-dir=" + git_dir, "--work-tree=" + root]
            if rest in (
                ["status", "--short"],
                ["status", "--short", "--branch"],
                ["rev-parse", "--show-toplevel"],
                ["rev-parse", "--abbrev-ref", "HEAD"],
            ):
                return [*prefix, *rest]
            if (
                len(rest) == 5
                and rest[:2] == ["log", "-n"]
                and rest[2].isdigit()
                and 1 <= int(rest[2]) <= 50
                and rest[3:] == ["--oneline", "--no-decorate"]
            ):
                return [*prefix, *rest]
        return None
    except (ValueError, OSError):
        return None
