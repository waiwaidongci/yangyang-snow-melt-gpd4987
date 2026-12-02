-- Two-strand (focus + random) remeasurement rounds and their returned checks.
-- A round is keyed by (run_id, capacity) so re-requesting an issued round
-- returns the same orders; already issued orders stay valid.
CREATE TABLE remeasurement_rounds (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id),
    capacity integer NOT NULL CHECK (capacity BETWEEN 0 AND 500),
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','complete')),
    plan jsonb NOT NULL CHECK (jsonb_typeof(plan) = 'object'),
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    UNIQUE (run_id, capacity)
);

-- First accepted return wins: the primary key makes retries of the same
-- observation idempotent at the storage level instead of double-counting.
CREATE TABLE remeasurement_returns (
    round_id uuid NOT NULL REFERENCES remeasurement_rounds(id) ON DELETE CASCADE,
    observation_id text NOT NULL,
    remeasured_elapsed_minutes numeric NOT NULL
        CHECK (remeasured_elapsed_minutes BETWEEN 1 AND 1440),
    note text CHECK (note IS NULL OR char_length(note) BETWEEN 1 AND 600),
    submitted_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (round_id, observation_id)
);

CREATE INDEX remeasurement_rounds_run ON remeasurement_rounds (run_id, created_at);
CREATE INDEX remeasurement_returns_round ON remeasurement_returns (round_id);
