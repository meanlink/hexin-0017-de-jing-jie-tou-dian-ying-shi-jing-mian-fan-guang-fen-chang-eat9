CREATE TABLE ward_runs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    shoot_day date NOT NULL,
    cutoff bigint NOT NULL REFERENCES reflection_takes(id),
    take_count integer NOT NULL CHECK (take_count >= 0),
    feature_key text NOT NULL,
    status text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'complete')),
    merges_done integer NOT NULL DEFAULT 0 CHECK (merges_done >= 0),
    frontier double precision,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (shoot_day, cutoff, feature_key)
);
CREATE TABLE ward_merges (
    run_id bigint NOT NULL REFERENCES ward_runs(id),
    step integer NOT NULL CHECK (step >= 0),
    left_node integer NOT NULL,
    right_node integer NOT NULL,
    distance double precision NOT NULL,
    PRIMARY KEY (run_id, step)
);
CREATE TABLE ward_chain (
    run_id bigint NOT NULL REFERENCES ward_runs(id),
    position integer NOT NULL CHECK (position >= 0),
    node integer NOT NULL,
    PRIMARY KEY (run_id, position)
);

ALTER TABLE reflection_surveys
    ALTER COLUMN report DROP NOT NULL,
    ADD COLUMN status text NOT NULL DEFAULT 'complete'
        CHECK (status IN ('pending', 'complete', 'failed')),
    ADD COLUMN run_id bigint REFERENCES ward_runs(id),
    ADD COLUMN job_id bigint REFERENCES jobs(id),
    ADD COLUMN finished_at timestamptz;
CREATE INDEX reflection_surveys_pending ON reflection_surveys(run_id) WHERE status = 'pending';

ALTER TABLE jobs DROP CONSTRAINT jobs_status_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_status_check
    CHECK (status IN ('queued', 'running', 'succeeded', 'failed'));
ALTER TABLE jobs ADD COLUMN attempts integer NOT NULL DEFAULT 0;
ALTER TABLE jobs ADD COLUMN started_at timestamptz;
ALTER TABLE jobs ADD COLUMN heartbeat_at timestamptz;
CREATE INDEX jobs_running ON jobs(id) WHERE status = 'running';
