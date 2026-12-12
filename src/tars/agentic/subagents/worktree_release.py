"""Portable release on the checkout owner, with no force removal or branch deletion."""

RELEASE_PROGRAM = r'''
import json
import subprocess
import sys
from pathlib import Path

source, destination, branch = sys.argv[1:]
source, destination = Path(source).resolve(), Path(destination)

def git(cwd, *args):
    return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()

common = Path(git(source, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
token = destination.name
if (len(token) != 12 or any(char not in "0123456789abcdef" for char in token)
        or branch != "tars/task-" + token
        or destination != common / "tars-worktrees" / token):
    raise RuntimeError("Not a recorded TARS allocation in this repository")
head = git(source, "rev-parse", "--verify", "refs/heads/" + branch)
if destination.is_symlink() or destination.resolve() != destination:
    raise RuntimeError("Workspace path contains a symlink; retained")
if destination.exists():
    if destination.resolve() == source or source.is_relative_to(destination.resolve()):
        raise RuntimeError("Cannot release the caller's working directory")
    if not (destination / ".git").is_file() or (destination / ".git").is_symlink():
        raise RuntimeError("Workspace registration changed; retained")
    if Path(git(destination, "rev-parse", "--path-format=absolute",
                "--git-common-dir")).resolve() != common:
        raise RuntimeError("Workspace repository changed; retained")
    if git(destination, "symbolic-ref", "--quiet", "HEAD") != "refs/heads/" + branch:
        raise RuntimeError("Workspace branch changed; retained")
    if git(destination, "rev-parse", "HEAD") != head:
        raise RuntimeError("Workspace HEAD changed; retained")
    status = subprocess.check_output([
        "git", "-C", str(destination), "status", "--porcelain=v1", "-z",
        "--no-renames", "--untracked-files=all", "--ignored",
    ])
    if status:
        changes = {"tracked": 0, "untracked": 0, "ignored": 0}
        for entry in status.split(b"\0"):
            if entry:
                changes[{b"??": "untracked", b"!!": "ignored"}.get(entry[:2], "tracked")] += 1
        print(json.dumps({"retained_branch": branch, "head": head, "changes": changes}))
        sys.exit(0)
    # Git independently refuses dirty or locked worktrees and initialized submodules.
    subprocess.run(["git", "-C", str(source), "worktree", "remove", str(destination)],
                   check=True)
else:
    registrations = subprocess.check_output(
        ["git", "-C", str(source), "worktree", "list", "--porcelain", "-z"],
    ).split(b"\0")
    if ("worktree " + str(destination)).encode() in registrations:
        raise RuntimeError("Missing path still has a Git registration; inspect it explicitly")
print(json.dumps({"retained_branch": branch, "head": head,
                  "restore_argv": ["git", "-C", str(source), "worktree", "add",
                                   str(destination), branch]}))
'''
