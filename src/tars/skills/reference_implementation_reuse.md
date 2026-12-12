---
name: reference_implementation_reuse
description: Adapt an existing verified implementation before creating a parallel workflow.
---

# Reuse a Reference

1. Locate the reference's real entrypoint, shared modules, and adapters. Check
   the branch or released version that matters for the task. For remote source,
   inspect a revision-pinned tree or manifest and fetch only the files and
   dependencies you need; fetch a full archive only when the task needs a
   checkout. Keep a compact path/hash map and the source-linked findings so
   follow-up turns can verify changes without repeating the search.
2. Trace inputs, configuration, execution, persistence, and output consumers.
   Distinguish a shared path from similar filenames or an assistant's claim.
   Before telling the user to do something, confirm the actual UI or API
   supports it.
3. Identify the smallest necessary divergence. Reuse the shared path and
   established libraries; add an adapter only for inputs or behavior that
   really differ. When comparing against the reference, keep its actual
   version, inputs, and configuration; a convenient reduced substitute is a
   different experiment, not evidence about the reference. Missing
   dependencies do not justify that substitution: use the reference's recorded
   environment or state the limitation. Install extra dependencies in an
   isolated environment rather than replacing shared packages.
4. Turn concrete risks into implementation steps. Do not keep asking for
   critique while feasible implementation is left undone.
5. Verify through the actual entrypoint and the resulting artifact or output.
   Run checks only when the user's workspace rules allow it; otherwise use
   existing evidence and say so.
6. State what changed, what is verified, and what still needs approval or
   release. Keep project-specific source maps and commands in workspace
   skills.
