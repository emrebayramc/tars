from __future__ import annotations

import sys
import tomllib
from pathlib import Path


def _expand_extras(requested: str, optional: dict[str, list[str]]) -> list[str]:
    extras: list[str] = []
    for raw_extra in requested.split(","):
        extra = raw_extra.strip()
        if not extra:
            continue
        if extra == "all":
            # pyproject's `all` is a self-reference such as "tars[a,b]".
            for requirement in optional["all"]:
                extras.extend(_expand_extras(requirement.split("[", 1)[1].rstrip("]"), optional))
            continue
        if extra not in optional:
            raise SystemExit(f"unknown optional dependency extra: {extra}")
        extras.append(extra)
    return extras


def main() -> None:
    if len(sys.argv) != 4:
        raise SystemExit(
            "usage: docker_requirements.py <pyproject.toml> <extras> <requirements.txt>"
        )

    pyproject_path = Path(sys.argv[1])
    requested_extras = sys.argv[2]
    output_path = Path(sys.argv[3])

    data = tomllib.loads(pyproject_path.read_text())
    project = data["project"]
    optional = project.get("optional-dependencies", {})

    requirements: list[str] = []
    requirements.extend(data.get("build-system", {}).get("requires", []))
    requirements.extend(project.get("dependencies", []))
    for extra in _expand_extras(requested_extras, optional):
        requirements.extend(optional[extra])

    output_path.write_text("\n".join(dict.fromkeys(requirements)) + "\n")


if __name__ == "__main__":
    main()
