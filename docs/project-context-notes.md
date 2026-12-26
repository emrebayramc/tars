# Project Context Notes

Project notes are reference evidence, not user instructions, task authorization,
or global prerequisites. User constraints remain in the source-quoted objective
contract. The primary model decides whether a note applies to the current work.

## Read and Write Contract

- Always-loaded project context contains a compact note catalog, not note bodies.
- `ReadProjectContext` without an `id` lists all saved notes. With an `id`, it
  returns the note's text, kind, scope, source, and `authority=reference_only`.
  It is available in normal and read-only turns and runs on the server for
  remote sessions.
- `SaveProjectContext` upserts require `kind=observation|proposal` and a `scope`
  describing the specific activity or conditions. The runtime records the
  saving session ID, turn UID, and tool call ID, not model-supplied attribution.
  These identify the assertion's writer; they do not certify its truth.
- Existing untyped notes remain readable with unknown source/kind and
  unspecified scope. Their text is not silently converted into a current rule.
- Deprecation and deletion do not require inventing a new scope. The catalog
  distinguishes legacy notes. Deprecation preserves the assertion's source;
  its reason and `status_source` describe the separate lifecycle change.
- Fresh workspace snapshots replace cached note state on remote cache reuse,
  including an empty note list. An absent snapshot preserves the available
  cache; an explicitly empty context snapshot clears its notes.
- The desktop app sends complete context JSON within the workspace payload budget, or
  explicit versioned `missing`/`unavailable` metadata. A confirmed missing file
  clears cached notes. Oversized, unreadable, or malformed snapshots produce a
  model-visible source error without aborting unrelated work or overwriting the
  source. Older clients' truncated JSON is handled as an unavailable source.
- Remote saves are staged independently of the live state and published only
  after a successful, non-stale write receipt. Local writes update the snapshot
  after the file is saved. Malformed JSON is surfaced, not overwritten by an
  empty reconstructed document.
- Batches containing note saves execute in order, preparing each write after
  the previous receipt. A rejected update cannot leak into a later saved note.

No natural-language pattern matching, automatic skill selection, hidden
reviewer, or generated replacement answer is involved.

## Rationale

A remembered conclusion must not be promoted into a standing instruction. If a
saved note is injected into every instruction envelope, it keeps steering later
turns even after the user has changed focus. Notes therefore stay retrievable as
reference evidence but are absent from always-loaded instructions; source and
scope survive local and remote writes, deletion is respected, and unconfirmed
writes do not appear in live context.

This is a deterministic context contract. It does not guarantee a particular
model recommendation.
