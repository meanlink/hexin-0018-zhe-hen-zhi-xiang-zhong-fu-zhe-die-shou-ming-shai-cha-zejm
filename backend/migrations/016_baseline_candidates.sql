-- Blind acceptance testing for replacement fold-reference baselines.
-- A candidate freezes two disjoint batches at submission: unlabeled training
-- samples and independently verified good/bad retained samples. Retained rows
-- are only blind-test material and are never used to fit a model.
ALTER TABLE fold_readings ADD COLUMN baseline_id bigint;
ALTER TABLE fold_readings ADD COLUMN baseline_source text
    CHECK (baseline_source IN ('legacy', 'candidate'));

CREATE TABLE baseline_candidates (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    format text NOT NULL CHECK (format IN ('A40', 'A60')),
    model_spec text NOT NULL,
    threshold double precision NOT NULL CHECK (threshold > 0 AND threshold < 1),
    status text NOT NULL DEFAULT 'testing' CHECK (status IN (
        'testing', 'tested', 'rejected', 'active', 'superseded'
    )),
    training_rows integer NOT NULL CHECK (training_rows >= 40),
    training_digest text NOT NULL,
    retained_rows integer NOT NULL CHECK (retained_rows >= 1),
    job_id bigint UNIQUE REFERENCES jobs(id),
    failure text,
    submitted_by text NOT NULL,
    submitted_at timestamptz NOT NULL DEFAULT now(),
    tested_at timestamptz,
    compared_at timestamptz,
    incumbent_id bigint REFERENCES baseline_candidates(id),
    incumbent_digest text,
    incumbent_threshold double precision,
    incumbent_false_blocks integer,
    incumbent_false_passes integer,
    candidate_false_blocks integer,
    candidate_false_passes integer,
    activated_at timestamptz,
    activated_by text,
    superseded_at timestamptz
);

CREATE UNIQUE INDEX one_active_baseline_per_format
    ON baseline_candidates(format) WHERE status = 'active';
CREATE INDEX baseline_candidate_queue ON baseline_candidates(format, id DESC);

CREATE TABLE baseline_candidate_samples (
    candidate_id bigint NOT NULL REFERENCES baseline_candidates(id) ON DELETE CASCADE,
    role text NOT NULL CHECK (role IN ('training', 'retained')),
    sample_code text NOT NULL,
    label text CHECK (label IN ('good', 'bad')),
    cycle_no integer NOT NULL CHECK (cycle_no BETWEEN 1 AND 3000),
    left_set_mm double precision NOT NULL CHECK (left_set_mm BETWEEN 0 AND 60),
    right_set_mm double precision NOT NULL CHECK (right_set_mm BETWEEN 0 AND 60),
    grip_drift_mm double precision NOT NULL CHECK (grip_drift_mm BETWEEN 0 AND 40),
    closure_force_n double precision NOT NULL CHECK (closure_force_n BETWEEN 0 AND 200),
    crease_crack_mm double precision NOT NULL CHECK (crease_crack_mm BETWEEN 0 AND 100),
    source text NOT NULL,
    PRIMARY KEY (candidate_id, role, sample_code),
    CHECK ((role = 'training') = (label IS NULL))
);

ALTER TABLE fold_readings ADD CONSTRAINT fold_readings_baseline_fk
    FOREIGN KEY (baseline_id) REFERENCES baseline_candidates(id);
CREATE INDEX fold_readings_baseline ON fold_readings(baseline_id);
