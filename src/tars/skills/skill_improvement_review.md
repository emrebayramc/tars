---
name: skill_improvement_review
trigger: skill improvement review, improve skills from recent turns, analyze recent turns and improve skills, correction, corrected, you forgot, missed convention, remember next time
description: Capture a developer correction or recent-turn lesson into a project skill. Not for authoring standards.
---

# Skill improvement and corrections

Use when the user asks TARS to learn from recent turns, improve skills, or when the developer corrects a missed reusable project convention.

For skill file format and placement standards, load `skill_writing`.

## Immediate correction

When the correction contains a repeatable rule, workflow, command, artifact, validation step, repository convention, or domain fact:

1. Fix or answer the current correction enough to understand the lesson.
2. Inspect existing project skills under `.tars/skills/*.md` and `.tars/skills/**/SKILL.md`.
3. Prefer editing the closest existing skill over creating a duplicate.
4. Write only to the active workspace `.tars/skills/`; never `.cursor/rules/` or `.cursor/skills/` unless the workspace itself is TARS and the lesson belongs there.
5. Keep the lesson operational: trigger signal, command/file, validation.
6. Continue the original task; mention the skill path in the final answer.

Do not create a skill for one-off wording, a transient failure, a typo, or a secret.

## Retrospective review

When asked to improve skills from recent turns:

1. Review the last 5 turns plus structured markers/tool evidence already in context.
2. Inspect existing project skills before proposing a new one.
3. If the lesson is one-off or already covered, report a no-op with the reason.
4. Propose the exact `.tars/skills/<name>.md` path, rationale, and full Markdown or concise patch.
5. Ask for explicit approval before writing.
6. After approval, write only the approved file and verify format.

A proposal must include: recurring pattern; future trigger; path; frontmatter (`name`, `trigger`, `description`); workflow steps; validation/quality guardrail.
