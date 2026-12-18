---
name: test_speed
trigger: slow tests, test is slow, optimize tests, pytest durations, faster tests, remove slow tests
description: Optimize or trim slow/noisy existing test suites when asked. Not for routine implementation or writing new tests.
---

# Test Minimalism First

Use this skill when the user reports slow/noisy tests, asks to reduce test churn, or wants lower validation/token cost.

## Goal

Keep confidence high with the smallest possible test surface and the fewest tokens/time spent on test work.

## Workflow

1. **Delete-first triage for existing tests**
   - When fixing existing tests, first ask: is this test redundant, flaky, low-signal, or duplicate coverage?
   - If yes, prefer deleting/demoting it instead of repairing/expanding it.

2. **Keep only high-signal protection**
   - Retain tests that are the sole protection for critical behavior.
   - If deleting a test, state what coverage remains and what risk is accepted.

3. **Add tests deliberately**
   - Follow the workspace's own testing rules. Add a test when it protects real behavior the user cares about, not to pad coverage.
   - Prefer a targeted edit to an existing high-signal test over a new broad suite.

4. **When validation is authorized, run the minimum**
   - Use the workspace's established runtime and focused target in the verified edited checkout; do not substitute a generic runner.
   - Reuse applicable results for unchanged content. After a failure, rerun only the relevant failing target when authorized.
   - If the workspace or user restricts running tests, lint, builds, or CI checks, those restrictions still apply during PR work.

5. **If test speed still matters after triage, optimize only the top bottleneck**
   - When measurement is authorized, use the established runner's focused timing output.
   - Optimize the highest-impact slow path first; avoid shotgun micro-optimizations.

6. **Report outcome concretely**
   - State what was deleted/kept and why.
   - Include before/after timing evidence if speed optimization was done.

## Guardrails

- Do not keep noisy tests just because they already exist.
- Do not delete the only meaningful protection for critical behavior without explicit risk callout.
- Do not run broad/full suites by default when focused checks are enough.
