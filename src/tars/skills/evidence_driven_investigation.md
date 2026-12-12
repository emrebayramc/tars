---
name: evidence_driven_investigation
description: Investigate reported failures, unexpected behavior, or metric gaps using runtime evidence, not code alone.
---

# Evidence-Driven Investigation

1. Establish the affected system, time window and requested outcome. An opaque
   session identifier does not establish provenance. Use the workspace's domain
   skill and existing collector; inspect prior artifacts, coverage and access
   prerequisites before creating a parallel workflow.
2. Identify the active deployment, configuration and actual dispatch path.
   Repository names, supported branches and old setup docs do not prove what
   is running. Follow code to an evidence source, then attempt bounded,
   authorized reads before declaring access unavailable. An investigation
   request does not require another invitation to inspect available evidence.
3. Compare the actual input, emitted payload, downstream receipt and observed
   result for the same identities and time window. Trace backward to the first
   invalid state and its producer. Field presence, local code and an HTTP
   acceptance are not proof of downstream correctness. Compare all relevant
   fields, including unexpected extras, rather than only the suspected field.
4. Separate paths or cohorts before explaining a percentage. Establish the
   numerator, denominator and missing coverage; inspect another authoritative
   source when a ledger omits a path. A similar percentage is supporting
   evidence, not per-event attribution.
5. Choose an observation that could disprove the leading hypothesis. Do not
   turn plausible causes into findings through repetition. Reuse unchanged
   evidence, preserve rejected explanations and batch independent reads.
   If causality remains unresolved, name the exact missing observation without
   treating a code explanation as a completed root-cause investigation.
6. For performance, separate provider time, execution time, transport and idle
   waiting using actual timestamps. Account for parallel work without summing
   overlapping waits. Distinguish cumulative tokens, current context, cached
   input and new input. Unknown pricing is not zero cost. Rank changes by the
   measured bottleneck, not by the number of warnings or tool calls.
7. Fix the producer's contract with the smallest coherent change. Do not replace
   an unexplained failure with retries, output filtering or a keyword exception.
   Reproduce through the original entrypoint only when validation is authorized.
   A retry's success alone does not establish that the original defect is fixed.
8. Report the usable result, evidence and independent remaining blockers.
   Distinguish local edits, committed code, deployment and observed user outcome.
   Treat expected latency or quality improvements as hypotheses until measured
   on the relevant path. Stop when further investigation cannot change the
   delivery decision; preserve the exact remaining uncertainty.
