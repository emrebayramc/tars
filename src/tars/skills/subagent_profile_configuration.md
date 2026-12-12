---
name: subagent_profile_configuration
trigger: subagent, subagents, sub-agent, task profile, .tars/subagents.json
description: Define and recommend reusable subagent profiles for recurring delegated work.
---

# Subagent profiles (`.tars/subagents.json`)

Use this skill when the user asks how to define subagents, or when repeated delegation patterns suggest a reusable profile.

## 1) Decide: one-off call or profile

Use a direct built-in `Task(subagent_type=...)` call when work is one-off.

Recommend a profile when at least one is true:
- The same delegation prompt/instructions are repeated.
- The user has a stable role (`reviewer`, `research`, `ci-triage`, etc.).
- The subagent should always run in background.
- The subagent should always use specific defaults (attempts, prompt template/prefix/suffix, prompt length cap).

## 2) Keep guidance compact (Cursor-style)

- Do **not** grow always-loaded prompt/rules for this.
- Keep global/system guidance short.
- Put detailed reusable procedure in this skill and reference it only when relevant.

## 3) Profile fields to use

Each profile can include:
- `name` (profile id used as `Task.subagent_type`)
- `base` (`explore`, `shell`, `general`, `best_of_n`)
- `prompt_template` (must include `{prompt}`), or `prompt_prefix` / `prompt_suffix`
- `default_attempts`
- `default_run_in_background`
- `max_prompt_chars`

Locations (precedence):
- project: `.tars/subagents.json`
- user/global: `~/.tars/subagents.json`

## 3a) Coding-task isolation

`Task` automatically gives `shell` and `general` subagents (including profiles that
resolve to either type) their own Git worktree and `tars/task-*` branch. Do not add
prompt boilerplate to request this, and do not configure profiles to share the primary
checkout. The task result reports the persistent worktree path and branch for review
or follow-up.

If the workspace is not a Git repository or allocation fails, the coding task stops
rather than running in the shared checkout.

## 4) Recommendation pattern in replies

When recommending a profile:
1. Explain why profile is better than repeating instructions manually.
2. Provide a minimal JSON example the user can paste.
3. Clarify this is for recurring workflows; for one-off tasks use built-ins directly.

## 5) Example

```json
{
  "profiles": [
    {
      "name": "pr-reviewer",
      "base": "general",
      "default_run_in_background": true,
      "prompt_prefix": "Choose relevant catalog skills before reviewing. Stay read-only.",
      "prompt_suffix": "Return source-focused code-review findings, residual risks, and reviewed head SHA. Do not report merge readiness unless explicitly requested.",
      "max_prompt_chars": 12000
    }
  ]
}
```
