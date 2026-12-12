# Transactional checkpoint journal

TARS can keep its recovery journal and remote-tool dispatch/receipt records in
PostgreSQL rather than appending and syncing a JSONL file on a network file
share. The session snapshot remains a JSON file; a journal write commits before
a tool dispatch or receipt is acknowledged. If PostgreSQL is unavailable, the
write fails instead of silently falling back to a less durable path.

During an active turn, checkpoints journal recovery markers and current-turn
tool evidence instead of rewriting the whole session. Remote dispatches and receipts
continue to journal independently. Full snapshots are staged outside the
per-session journal lock and only published if no newer journal event or
snapshot superseded them; the final turn save compacts the journal. Export
downloads remain separate from this persistence path: moving a snapshot to a
client cannot replace the server's durable recovery record.

## Setup

1. Install TARS with the `checkpoint-postgres` extra (the container image
   includes it by default).
2. Create a dedicated database and role for TARS; do not share credentials with
   another application.
3. Apply `infra/tars-checkpoint.sql` to that database as its owner:
   `psql "$TARS_CHECKPOINT_DATABASE_URL" -f infra/tars-checkpoint.sql`
4. Set `TARS_CHECKPOINT_DATABASE_URL` on the backend from your secret store.
   Keep the URL out of source control, logs, and command output.

The app checks both tables and warms the connection at startup. A missing URL
leaves the file journal in use; a configured but unavailable database fails
startup and does not acknowledge undurable remote work. The first start also
replays any still-relevant legacy file journal before newer PostgreSQL records.
A committed snapshot compacts earlier journal generations; session deletion
removes both stores.

## Rollback

First stop accepting new turns, wait for outstanding receipts, and preserve the
database rows. Do **not** simply remove the environment variable while there
are PostgreSQL-only uncheckpointed turns: the file-only version cannot replay
them. Restore the database-backed revision or ensure every live session is
checkpointed before disabling the URL.
