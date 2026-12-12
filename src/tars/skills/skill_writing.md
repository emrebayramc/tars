---
name: skill_writing
trigger: skill, skills, create skill, add skill, new skill, update skill, edit skill, fix skill, rewrite skill, skill standard
description: Write, edit, or repair a TARS skill file. Not for project rules (.tars/rules.md).
---
# Writing TARS skills

The user asked for a **skill**, not a rule. Skills and rules are different artifacts.

## Where to write

| Scope | Path |
|-------|------|
| Project (this repo) | `<workspace>/.tars/skills/<name>.md` |
| Global (all repos) | `~/.tars/skills/<name>.md` |
| Packaged (ships to every TARS install) | `src/tars/skills/<name>.md` in the TARS repo |

Create `.tars/skills/` if missing. **Never** write skills to `.cursor/rules/`, `.cursor/skills/`, or `.tars/rules.md`.

Put a skill in the project directory when it names a product, repo, cloud resource, deploy profile, or domain workflow that only that workspace has. Promote it to packaged only when another project would benefit. When a project skill and a packaged skill overlap, merge the useful parts into the packaged one and delete the project copy rather than maintaining both — duplicates load under two names and split the catalog.

## When the user meant a rule instead

If they asked for a rule, coding standard, always-on constraint, or `.cursor/rules` file → stop and use `.tars/rules.md` via the `SaveRule` tool (or edit that file directly). Do not create `.cursor/rules/*.mdc`; TARS does not load Cursor rules.

## The standard

Single markdown file with YAML frontmatter:

```markdown
---
name: self_explanatory_unique_name
trigger: comma, separated, keywords
description: When this skill applies, in one line
---

# Title

Body: workflow steps, checklists, examples.
```

- `name`: stable, unique `snake_case` identifier used by `ReadSkill`. It must match the filename, so `github_pr_creation` lives in `github_pr_creation.md`. No hyphens, no `skill.md`-style names.
- `trigger`: optional discovery keywords.
- `description`: the selection signal. The catalog shows every name with this line truncated at 110 characters, and it is the only thing the model sees before deciding to load the body. Say **when** the skill applies, not what it contains, and front-load the distinguishing words. Add an explicit "Do not use for …" clause when a neighbouring skill could match the same request.
- Body: a procedure someone follows on a specific kind of task. Keep it as short as it can be and still be followed.

What does **not** belong in a skill:

- Policy that applies to every turn → the core system prompt (`src/tars/agentic/system_prompt/`).
- Descriptions of how the runtime behaves, with no action for the agent → `docs/` (including `docs/tars_behavior_change.md`).
- Facts about one workspace, when writing a packaged skill → that workspace's `.tars/`.

A packaged skill is any `.md` file in `src/tars/skills/`; the wheel ships the whole `tars` package, so no packaging entry is needed.

## Repair a skill you touch

Whenever you read or edit an existing skill for any reason, bring it up to the standard above in the same turn. This is cheap while the file is already open and it stops the catalog from drifting. Check and fix:

1. `name` is `snake_case` and matches the filename; rename the file if not.
2. `description` exists, is under 110 characters, and says when to use the skill. A missing description makes the loader fall back to the first line of the body, which usually renders as a heading or a stray tag in the catalog.
3. The body is a procedure, not always-on policy or runtime documentation. Move anything that is not a procedure to the right home and leave a pointer.
4. No duplicate of a packaged skill, and no overlap large enough that two entries compete for the same request.

Report the repair briefly alongside the work you were actually asked to do. Do not turn a one-line skill edit into a rewrite of unrelated skills.

## Workflow

1. Check existing skills under `.tars/skills/`, `~/.tars/skills/`, and the packaged set — edit in place when updating, and prefer extending a neighbouring skill over adding a competing one.
2. Write or use `MultiFileBulkStrReplace` to update the `.md` file at a TARS skill path above.
3. Apply the repair checklist to every skill file you touched.
4. Confirm the path in your reply — a `.tars/skills/` path, not `.tars/rules.md` and not `.cursor/rules/`.
