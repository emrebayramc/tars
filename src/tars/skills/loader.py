import logging
import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_log = logging.getLogger("tars.skills")

_SKILL_CATALOG_INSTRUCTIONS = (
    "Choose skills by the requested outcome, not only named technologies or files. "
    "Call ReadSkill with the exact name of each relevant skill before acting. "
    "Do not reload an active skill."
)

# A name alone does not say when a skill applies, so the right skill went
# unloaded on exactly the reports it was written for. One bounded description
# per skill restores discovery without inlining the bodies.
_SKILL_DESCRIPTION_MAX_CHARS = 110


@dataclass(frozen=True)
class Skill:
    name: str
    trigger: str
    path: Path
    content: str
    description: str


def _first_nonblank_line(body: str) -> str:
    for line in body.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped:
            return stripped
    return ""


def _split_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, raw

    end_index = -1
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_index = idx
            break

    if end_index == -1:
        return {}, raw

    meta: dict[str, str] = {}
    for line in lines[1:end_index]:
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip().lower()] = value.strip()

    body = "\n".join(lines[end_index + 1 :])
    if raw.endswith("\n"):
        body += "\n"
    return meta, body


def _default_skill_name(path: Path) -> str:
    if path.name.lower() == "skill.md":
        parent = path.parent.name.strip()
        if parent:
            return parent
    return path.stem


def _parse_skill_text(raw: str, path: Path) -> Skill:
    meta, body = _split_frontmatter(raw)

    name = meta.get("name") or _default_skill_name(path)
    trigger = (meta.get("trigger") or "").strip()
    description = meta.get("description") or _first_nonblank_line(body) or name
    return Skill(
        name=name,
        trigger=trigger,
        path=path,
        content=body.strip(),
        description=description,
    )


def _canonical_skill_text(skill: Skill) -> str:
    lines = [
        "---",
        f"name: {skill.name}",
    ]
    if skill.trigger:
        lines.append(f"trigger: {skill.trigger}")
    lines.extend(
        [
            f"description: {skill.description}",
            "---",
            "",
        ]
    )
    if skill.content:
        lines.append(skill.content.strip())
        lines.append("")
    return "\n".join(lines)


def _parse_skill(path: Path, *, normalize_file: bool = False) -> Skill:
    raw = path.read_text(encoding="utf-8")
    skill = _parse_skill_text(raw, path)
    if normalize_file:
        canonical = _canonical_skill_text(skill)
        if canonical.strip() != raw.strip():
            path.write_text(canonical, encoding="utf-8")
            _log.info("normalized skill format: %s", path)
            skill = _parse_skill_text(canonical, path)
    return skill


def _is_project_skill_relpath(relpath: str) -> bool:
    norm = relpath.replace("\\", "/").lstrip("/")
    while norm.startswith("./"):
        norm = norm[2:]

    posix = PurePosixPath(norm)
    parts = posix.parts
    if len(parts) < 3 or parts[0] != ".tars" or parts[1] != "skills":
        return False

    if posix.name.lower() == "skill.md":
        return True

    return len(parts) == 3 and posix.suffix == ".md"


def _iter_project_skill_paths(project_skills_dir: Path) -> list[Path]:
    candidates = [
        *sorted(project_skills_dir.glob("*.md")),
        *sorted(project_skills_dir.glob("**/SKILL.md")),
    ]
    seen: set[Path] = set()
    ordered: list[Path] = []
    for path in candidates:
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        ordered.append(path)
    return ordered


def load_skills_from_files(files: dict[str, str], working_dir: str) -> list[Skill]:
    skills: list[Skill] = []
    root = Path(working_dir)
    for relpath, content in sorted(files.items()):
        if relpath == "__file_tree__" or not (content or "").strip():
            continue
        if not _is_project_skill_relpath(relpath):
            continue
        norm = relpath.replace("\\", "/")
        skill = _parse_skill_text(content, root / norm)
        skills.append(skill)
    return skills


def load_skills(
    working_dir: str,
    *,
    local_project_skills: dict[str, str] | None = None,
) -> list[Skill]:
    skills: list[Skill] = []
    seen_names: set[str] = set()

    def _add(skill: Skill, *, source: str) -> None:
        if skill.name in seen_names:
            _log.warning("skipping duplicate skill name %s from %s", skill.name, source)
            return
        seen_names.add(skill.name)
        skills.append(skill)
        _log.info("loaded skill: %s from %s", skill.name, source)

    project_skills_dir = Path(working_dir) / ".tars" / "skills"
    if project_skills_dir.is_dir():
        for path in _iter_project_skill_paths(project_skills_dir):
            _add(_parse_skill(path, normalize_file=True), source=str(path))
    elif local_project_skills:
        for skill in load_skills_from_files(local_project_skills, working_dir):
            _add(skill, source=str(skill.path))

    global_skills = Path(os.path.expanduser("~")) / ".tars" / "skills"
    if global_skills.is_dir():
        for path in sorted(global_skills.glob("*.md")):
            _add(_parse_skill(path), source=str(path))

    packaged_skills = Path(__file__).resolve().parent
    for path in sorted(packaged_skills.glob("*.md")):
        _add(_parse_skill(path), source=str(path))

    return skills


def _catalog_description(skill: Skill) -> str:
    text = " ".join((skill.description or "").split())
    if len(text) <= _SKILL_DESCRIPTION_MAX_CHARS:
        return text
    return text[: _SKILL_DESCRIPTION_MAX_CHARS - 1].rstrip() + "…"


def format_skills_index(skills: list[Skill]) -> str:
    """Name plus one bounded description per discovered skill; never paths or bodies."""
    if not skills:
        return ""
    lines = ["<agent_skills>", _SKILL_CATALOG_INSTRUCTIONS]
    for skill in skills:
        description = _catalog_description(skill)
        lines.append(f"{skill.name}: {description}" if description else skill.name)
    lines.append("</agent_skills>")
    return "\n".join(lines)
