"""Blind acceptance trials for replacement fold-reference baselines.

A reviewer submits two frozen batches for one format: unlabeled training
samples (exactly what the candidate would be fitted on) and retained samples
that were independently verified as good or bad. Retained samples never enter
a training set. A worker scores the retained batch with both the candidate and
the baseline in use, counts false blocks and false passes on each side, and
stores the result. The bench keeps judging with the in-use baseline while a
trial runs, and failed trials are retried against the same frozen batches.

A candidate is enabled only when it adds no false blocks and no false passes
over the baseline in use at the moment it is enabled. Two candidates submitted
at the same time are therefore tested against the same incumbent, but the one
that takes over later is compared again with the baseline that is in use by
then.
"""
from core.errors import DomainError
from core.jobs import enqueue
from domain import anomaly, control_store

KIND = "blind_baseline_trial"
BATCH_ROLES = ("training", "retained")


def get(conn, candidate_id):
    row = conn.execute(
        "SELECT * FROM baseline_candidates WHERE id = %s", (candidate_id,)
    ).fetchone()
    if row is None:
        raise DomainError(404, "baseline candidate does not exist")
    return row


def list_for(conn, format_code=None):
    sql = "SELECT * FROM baseline_candidates"
    params = ()
    if format_code is not None:
        sql += " WHERE format = %s"
        params = (format_code,)
    return conn.execute(sql + " ORDER BY id DESC", params).fetchall()


def active(conn, format_code):
    return conn.execute(
        "SELECT * FROM baseline_candidates WHERE format = %s AND status = 'active'",
        (format_code,),
    ).fetchone()


def samples(conn, candidate_id, role):
    return conn.execute(
        """
        SELECT * FROM baseline_candidate_samples
        WHERE candidate_id = %s AND role = %s ORDER BY sample_code
        """,
        (candidate_id, role),
    ).fetchall()


def in_use(conn, format_code):
    """The baseline the bench judges with, including the built-in default."""
    row = active(conn, format_code)
    if row is not None:
        return {
            "id": row["id"], "model_spec": row["model_spec"], "threshold": row["threshold"],
            "digest": row["training_digest"], "rows": row["training_rows"],
            "reference": samples(conn, row["id"], "training"), "since": row["activated_at"],
        }
    reference = control_store.reference(conn, format_code)
    return {
        "id": None, "model_spec": anomaly.MODEL_SPEC, "threshold": anomaly.ANOMALY_SCORE,
        "digest": anomaly.signature(reference), "rows": len(reference),
        "reference": reference, "since": None,
    }


def readiness(conn, format_code):
    """How many training rows the bench can currently draw on."""
    row = active(conn, format_code)
    if row is not None:
        return row["training_rows"]
    return control_store.size(conn, format_code)


def judge(conn, format_code, reading):
    """Score one bench reading with the baseline currently in use."""
    incumbent = in_use(conn, format_code)
    score, digest = anomaly.calculate(incumbent["reference"], reading)
    return {
        "score": score, "digest": digest, "rows": incumbent["rows"],
        "threshold": incumbent["threshold"], "baseline_id": incumbent["id"],
        "baseline_source": "legacy" if incumbent["id"] is None else "candidate",
    }


def _normalized(rows, role):
    if role not in BATCH_ROLES:
        raise DomainError(422, "candidate batches are training or retained")
    seen = set()
    normalized = []
    for row in rows:
        tag = row["sample_code"]
        if tag in seen:
            raise DomainError(409, f"sample tag {tag} appears twice in one submission")
        seen.add(tag)
        label = row.get("verdict") if role == "retained" else None
        normalized.append({
            "role": role, "sample_code": tag, "label": label,
            "cycle_no": row["cycle_no"], "left_set_mm": row["left_set_mm"],
            "right_set_mm": row["right_set_mm"], "grip_drift_mm": row["grip_drift_mm"],
            "closure_force_n": row["closure_force_n"],
            "crease_crack_mm": row["crease_crack_mm"], "source": row["source"],
        })
    return normalized


def _check_batches(conn, training, retained):
    if len(training) < control_store.MIN_BASELINE:
        raise DomainError(409, "a candidate baseline needs at least 40 training samples")
    if not retained:
        raise DomainError(409, "a blind trial needs independently verified retained samples")
    shared = {row["sample_code"] for row in training} & {row["sample_code"] for row in retained}
    if shared:
        raise DomainError(409, "retained samples may not also be training samples")
    for incoming, forbidden in ((training, "retained"), (retained, "training")):
        leak = conn.execute(
            """
            SELECT sample_code FROM baseline_candidate_samples
            WHERE role = %s AND sample_code = ANY(%s) LIMIT 1
            """,
            (forbidden, [row["sample_code"] for row in incoming]),
        ).fetchone()
        if leak is not None:
            raise DomainError(
                409,
                f"{leak['sample_code']} was already submitted as {forbidden} sample material",
            )


def submit(conn, body, username):
    training = _normalized(body["training"], "training")
    retained = _normalized(body["retained"], "retained")
    _check_batches(conn, training, retained)
    model_spec = anomaly.MODEL_SPEC
    threshold = anomaly.ANOMALY_SCORE if body["threshold"] is None else body["threshold"]
    digest = anomaly.signature(training, model_spec)
    row = conn.execute(
        """
        INSERT INTO baseline_candidates(format, model_spec, threshold, training_rows,
            training_digest, retained_rows, submitted_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *
        """,
        (body["format"], model_spec, threshold, len(training), digest,
         len(retained), username),
    ).fetchone()
    for sample in training + retained:
        conn.execute(
            """
            INSERT INTO baseline_candidate_samples(candidate_id, role, sample_code, label,
                cycle_no, left_set_mm, right_set_mm, grip_drift_mm, closure_force_n,
                crease_crack_mm, source)
            VALUES (%(candidate_id)s, %(role)s, %(sample_code)s, %(label)s, %(cycle_no)s,
                %(left_set_mm)s, %(right_set_mm)s, %(grip_drift_mm)s, %(closure_force_n)s,
                %(crease_crack_mm)s, %(source)s)
            """,
            {**sample, "candidate_id": row["id"]},
        )
    return _enqueue(conn, row["id"])


def _enqueue(conn, candidate_id):
    job = enqueue(conn, KIND, {"candidate_id": candidate_id})
    row = conn.execute(
        "UPDATE baseline_candidates SET job_id = %s, failure = NULL WHERE id = %s RETURNING *",
        (job["id"], candidate_id),
    ).fetchone()
    return {"candidate": row, "job": job}


def summary(row):
    """Return the trial verdict fields that the worker records as evidence."""
    return {
        "candidate_id": row["id"], "format": row["format"], "status": row["status"],
        "training_digest": row["training_digest"], "threshold": row["threshold"],
        "incumbent_id": row["incumbent_id"], "incumbent_digest": row["incumbent_digest"],
        "incumbent_false_blocks": row["incumbent_false_blocks"],
        "incumbent_false_passes": row["incumbent_false_passes"],
        "candidate_false_blocks": row["candidate_false_blocks"],
        "candidate_false_passes": row["candidate_false_passes"],
        "failure": row["failure"],
    }


def mark_failed(conn, candidate_id, reason):
    """Keep a failed trial queued for resubmission with the frozen batches."""
    conn.execute(
        "UPDATE baseline_candidates SET failure = %s WHERE id = %s AND status = 'testing'",
        (reason, candidate_id),
    )


def retry(conn, candidate_id):
    row = get(conn, candidate_id)
    if row["status"] != "testing":
        raise DomainError(409, "only a candidate awaiting its blind test may be retried")
    job = conn.execute(
        "SELECT status FROM jobs WHERE id = %s", (row["job_id"],)
    ).fetchone()
    if not job or job["status"] != "failed":
        raise DomainError(409, "only a failed blind test run may be retried")
    return _enqueue(conn, candidate_id)


def trial(conn, candidate_id):
    """Blind-trial one frozen candidate against the baseline in use now."""
    row = conn.execute(
        "SELECT * FROM baseline_candidates WHERE id = %s FOR UPDATE", (candidate_id,)
    ).fetchone()
    if row is None:
        raise DomainError(404, "baseline candidate does not exist")
    if row["status"] != "testing":
        raise DomainError(409, "only a candidate awaiting its blind test may be judged")
    retained = samples(conn, row["id"], "retained")
    incumbent = in_use(conn, row["format"])
    incumbent_counts = anomaly.confusion(
        incumbent["reference"], retained, incumbent["threshold"]
    )
    candidate_counts = anomaly.confusion(
        samples(conn, row["id"], "training"), retained, row["threshold"]
    )
    passed = (
        candidate_counts["false_blocks"] <= incumbent_counts["false_blocks"]
        and candidate_counts["false_passes"] <= incumbent_counts["false_passes"]
    )
    updated = conn.execute(
        """
        UPDATE baseline_candidates SET status = %s, tested_at = now(), compared_at = now(),
            failure = %s, incumbent_id = %s, incumbent_digest = %s, incumbent_threshold = %s,
            incumbent_false_blocks = %s, incumbent_false_passes = %s,
            candidate_false_blocks = %s, candidate_false_passes = %s
        WHERE id = %s RETURNING *
        """,
        (
            "tested" if passed else "rejected",
            None if passed else "candidate raised a model failure count over the in-use baseline",
            incumbent["id"], incumbent["digest"], incumbent["threshold"],
            incumbent_counts["false_blocks"], incumbent_counts["false_passes"],
            candidate_counts["false_blocks"], candidate_counts["false_passes"],
            row["id"],
        ),
    ).fetchone()
    return updated


def pending(conn, format_code):
    """Earlier submissions still waiting for a decision."""
    return conn.execute(
        "SELECT id, status FROM baseline_candidates WHERE format = %s "
        "AND status IN ('testing', 'tested') ORDER BY id",
        (format_code,),
    ).fetchall()


def supersede(conn, candidate_id):
    """Withdraw an enabled baseline, falling back to the built-in reference set."""
    row = conn.execute(
        "SELECT * FROM baseline_candidates WHERE id = %s FOR UPDATE", (candidate_id,)
    ).fetchone()
    if row is None:
        raise DomainError(404, "baseline candidate does not exist")
    if row["status"] != "active":
        raise DomainError(409, "only the enabled baseline may be withdrawn")
    return conn.execute(
        """
        UPDATE baseline_candidates SET status = 'superseded', superseded_at = now()
        WHERE id = %s RETURNING *
        """,
        (candidate_id,),
    ).fetchone()


def activate(conn, candidate_id, username):
    """Enable a passed candidate after re-comparing it with the baseline in use."""
    row = conn.execute(
        "SELECT * FROM baseline_candidates WHERE id = %s FOR UPDATE", (candidate_id,)
    ).fetchone()
    if row is None:
        raise DomainError(404, "baseline candidate does not exist")
    if row["status"] in {"active", "superseded"}:
        raise DomainError(409, "this baseline is already enabled or superseded")
    if row["status"] != "tested":
        raise DomainError(409, "only a blind-tested candidate may be enabled")
    retained = samples(conn, row["id"], "retained")
    incumbent = in_use(conn, row["format"])
    incumbent_counts = anomaly.confusion(
        incumbent["reference"], retained, incumbent["threshold"]
    )
    candidate_counts = anomaly.confusion(
        samples(conn, row["id"], "training"), retained, row["threshold"]
    )
    if (
        candidate_counts["false_blocks"] > incumbent_counts["false_blocks"]
        or candidate_counts["false_passes"] > incumbent_counts["false_passes"]
    ):
        return conn.execute(
            """
            UPDATE baseline_candidates SET status = 'rejected', compared_at = now(),
                failure = %s, incumbent_id = %s, incumbent_digest = %s,
                incumbent_threshold = %s, incumbent_false_blocks = %s,
                incumbent_false_passes = %s, candidate_false_blocks = %s,
                candidate_false_passes = %s
            WHERE id = %s RETURNING *
            """,
            (
                "candidate no longer keeps up with the baseline in use at handover",
                incumbent["id"], incumbent["digest"], incumbent["threshold"],
                incumbent_counts["false_blocks"], incumbent_counts["false_passes"],
                candidate_counts["false_blocks"], candidate_counts["false_passes"], row["id"],
            ),
        ).fetchone()
    prior = active(conn, row["format"])
    if prior is not None:
        conn.execute(
            "UPDATE baseline_candidates SET status = 'superseded', superseded_at = now() "
            "WHERE id = %s",
            (prior["id"],),
        )
    return conn.execute(
        """
        UPDATE baseline_candidates SET status = 'active', activated_at = now(),
            activated_by = %s, compared_at = now(), incumbent_id = %s, incumbent_digest = %s,
            incumbent_threshold = %s, incumbent_false_blocks = %s, incumbent_false_passes = %s,
            candidate_false_blocks = %s, candidate_false_passes = %s
        WHERE id = %s RETURNING *
        """,
        (
            username, incumbent["id"], incumbent["digest"], incumbent["threshold"],
            incumbent_counts["false_blocks"], incumbent_counts["false_passes"],
            candidate_counts["false_blocks"], candidate_counts["false_passes"], row["id"],
        ),
    ).fetchone()
