CREATE TABLE IF NOT EXISTS tars_checkpoint_journal (
    session_id text NOT NULL,
    generation bigint NOT NULL,
    sequence bigint GENERATED ALWAYS AS IDENTITY,
    payload jsonb NOT NULL,
    PRIMARY KEY (session_id, sequence)
);

CREATE INDEX IF NOT EXISTS tars_checkpoint_journal_generation_idx
    ON tars_checkpoint_journal (session_id, generation, sequence);

CREATE TABLE IF NOT EXISTS tars_remote_tool_calls (
    session_id text NOT NULL,
    turn_id bigint NOT NULL,
    call_id text NOT NULL,
    generation bigint NOT NULL,
    dispatch jsonb,
    result jsonb,
    PRIMARY KEY (session_id, turn_id, call_id)
);

CREATE INDEX IF NOT EXISTS tars_remote_tool_calls_generation_idx
    ON tars_remote_tool_calls (session_id, generation);
