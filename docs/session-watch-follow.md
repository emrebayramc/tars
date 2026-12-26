# Following a Conversation Across Turns

The desktop app uses `GET /api/sessions/{session_id}/watch?follow=1` to observe the
conversation, including idle time after a turn ends. Clients that omit `follow`
retain the existing behavior: a terminal `done` or `error` closes the stream.

## Protocol

- A follow stream starts with `watch_ready`, containing `follow: true`,
  `turn_uid` and `history_length`. This is also the capability acknowledgement;
  the desktop app does not assume an older backend honors `follow=1`.
- A terminal is emitted when its persisted payload changes, but does not close
  a follow stream. Idle streams continue sending keepalives. Repeated polling
  does not repeatedly emit the final answer or reload the session listing.
- When the current public turn UID changes, `turn_changed` precedes the new
  live events. It carries the new UID and current history length. Per-turn text,
  reasoning, progress, commentary, file and tool-delivery offsets are reset.
- Live snapshots carry `turn_uid`. The desktop app sends that identity alongside its
  resume offsets. The server discards offsets from a different or unknown turn,
  so a shorter later answer is not mistaken for an already delivered prefix.
- The desktop app reconciles the transcript on a turn boundary, or when the initial
  acknowledgement reports different history coverage. The existing hydration
  fetch restores persisted messages, terminal deduplication and snapshot cursors.
  It does not block tool dispatch or run the full panel initialization. Display
  events during hydration are recovered from the snapshot and a replacement
  watch. A session/controller/backend fence rejects stale responses; failed
  hydration schedules a bounded reconnect. The explicit reconciliation renders
  a new user message even before its first live output, without stealing focus.
- Current context, model, skills, usage and evidence metadata are re-announced
  on follow connection. Evidence-count comparison prevents hydration loops
  while recovering metadata changed during an in-flight snapshot.
- A persisted completed/waiting assistant turn is rendered as terminal even
  when the admission lock has not yet released; stale live buffers must not
  recreate its streaming bubble or leave the composer busy.
- An acknowledged follow stream reconnects after transport loss or unexpected
  EOF even if it previously delivered a terminal. Authentication failures and
  missing sessions retain their existing handling.
- Deletion or replacement of the server session state closes the old follow
  stream. Surface disposal/session switching still aborts the desktop app subscription.

The `takeover` parameter and remote-tool lease admission are unchanged.
Following a session does not itself create a turn, send a message, or authorize
an additional tool execution.

## Scope

The follow protocol is deliberately limited to transport lifetime, transcript
recovery and turn identity. It introduces no autonomous continuation or hidden
runtime. It requires both a backend that acknowledges `follow=1` and a desktop app
extension build that sends it.
