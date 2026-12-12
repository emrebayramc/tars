---
name: structured_artifact_inspection
description: Inspect large JSON or other structured evidence without loading irrelevant records into model context.
---

# Inspect Structured Artifacts

1. Identify the format, size, and fields needed to answer the question. Keep
   the source path, hash, schema, identity keys, and searched coverage for reuse
   across follow-ups. Reopen discovery only for changed inputs or missing coverage.
2. Use a format-aware parser or query to select scalar fields, counts, and
   representative records. Bound output before returning it to the model;
   avoid reading full coordinate arrays, logs, or nested histories merely to
   summarize a receipt.
   For high-latency remote access, load and hash the artifact once in a bounded
   collector and return a group of relevant records. Reuse the observed access
   method and schema unless fresh evidence invalidates them. Keep each response
   within the transport's actual output limit; paginate or retain a retrievable
   artifact instead of repeatedly emitting output that the transport truncates.
   Before a join, inspect key uniqueness and overlapping column names. Trace a
   missing field through the actual transformation before retrying the analysis.
3. Follow a suspicious field back to its original record only when the
   projection shows it matters. Inspect the relevant range or value, not the
   whole file.
4. Preserve the distinction between a summary and its source: cite the file,
   query, and hash; do not treat truncated or rounded data as complete proof.
   An unavailable search or redacted passage is not an absent source. Report the
   capability/evidence limitation rather than trying repeated formats or access
   probes that cannot resolve it.
