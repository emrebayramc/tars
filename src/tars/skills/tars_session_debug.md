---
name: tars_session_debug
trigger: explicit TARS session id, TARS turn id, TARS session export, analyze TARS session, analyze TARS turn, TARS turn performance, debug TARS session, ERROR TARS turn failed
description: Use only for analyzing TARS session behavior with explicit TARS provenance; not workspace-specific session identifiers.
---

# TARS Session Debug

Only use this skill after establishing explicit TARS provenance: the user names TARS, supplies TARS session state or an export, or reports a TARS turn failure. An opaque identifier or another product's own "session" is not TARS provenance; resolve it in that workspace instead.

## Reaching the backend

Use the backend URL already in the process environment: `TARS_SERVER_URL` or `TARS_REMOTE_URL`, otherwise `http://127.0.0.1:8787`. Send `TARS_API_KEY` as a bearer token when it is set. Never read `.env` or other secret files into context and never print keys. If the URL or key is missing, ask the user which backend to use.

The examples below use `$TARS_URL` for that URL.

## A single turn

When the user gives a TARS turn UUID, fetch only that turn first:

```bash
curl -fsS -H "Authorization: Bearer $TARS_API_KEY" \
  "$TARS_URL/api/sessions/<session id>/turns/<turn uid>/export"
curl -fsS -H "Authorization: Bearer $TARS_API_KEY" \
  "$TARS_URL/api/sessions/<session id>/turns/<turn uid>/logs"
```

Add `include_prompts=1` only when inspecting prompt snapshots. Fetch surrounding turns only when the diagnosis needs them.

## A session

1. **Fetch the session export first.** It is the first tool action for a session id. Start with the requested number of turns, or the last four, and filter the JSON for the evidence you need. Keep failures visible with `pipefail`:

   ```bash
   (
     set -o pipefail
     curl -fsS -H "Authorization: Bearer $TARS_API_KEY" \
       "$TARS_URL/api/sessions/export/<session id>?tail_turns=4" |
       jq '{session_id, title, export_bounds, turns: (.turns | length), pending_tool}'
   )
   ```

   Widen the tail or fetch older turns if needed; if a large export times out, retry with a smaller tail. Stream and filter rather than leaving copies in the repository or `/tmp`. For an explicitly requested full download, stream gzip to the chosen destination:

   ```bash
   curl -fsS -H "Authorization: Bearer $TARS_API_KEY" \
     "$TARS_URL/api/sessions/export/<session id>?format=gzip" -o "<destination>.json.gz"
   ```

2. Do not start with server logs, local `.tars_sessions`, transcripts, or repository search. If the export is unavailable, report the URL, status, and error, then use in order: a user-provided export, `/api/sessions/<id>/state`, `/api/sessions/<id>/watch` for a live turn, the server's session JSON, transcripts, then logs.
3. Inspect the export fields directly: `history`, `turns`, `tool_evidence_by_turn`, `turn_evidence_rounds_by_turn`, `context_inspector_by_turn`, `live_stream`, `pending_tool`, `task_list`, `skills`, `usage`, `main_objective`, and `current_objective`.
   - For exact outbound model requests, use `GET /api/sessions/<session id>/llm-requests?turn_uid=<turn uid>` and follow `next_before` with `before` for older records. `GET /api/sessions/<session id>/llm-requests/<request id>` returns the original request body with its SHA-256. Prompt snapshots are not complete payloads; never reconstruct a missing capture and call it exact. `capture_failures` lists storage errors, not provider failures. Omit `turn_uid` to include model-readiness probes.
   - A bare `POST /api/turn` against an editor-executed session does not run its tools. To test such a session end to end, use a client that claims tool leases and posts `/api/tool-results`, and check the receipts in the export.
4. For wrong-task reports, compare the latest user message with the answer, task list, active skills, current objective, and per-turn tool evidence. An answer can be stale even when the tool calls followed the right task.
5. For an invalid terminal decision, trace the producer and its validation contract. If the raw model response is not retained, separate the proven contract failure from the unknown exact error.
6. Give separate verdicts: did TARS follow the user's intent, were tool calls effective, were edits correct, was validation adequate, what did it cost.
7. For cost, latency, or prompt-size questions, read the export's `usage` and context-inspector fields before computing anything yourself.
8. Evidence outside the workspace (for example under `/tmp`) is not reachable with `Read`; inspect it once with a bounded Shell command or copy it into the workspace.
9. When the cause is TARS's own behavior rather than the user's request, say so plainly and describe the expected behavior, so the user can report it. Do not present user workarounds as the fix.

Do not search the repository for the session id before trying the export.
