"""Format-specific Isolation Forest with immutable evidence references.

Models are always fitted on unlabeled training rows only. Retained rows carry
an independent good/bad verdict that is used solely to count blind-test errors.
"""
import hashlib
import json

from sklearn.ensemble import IsolationForest

from core.errors import DomainError
from domain.control_store import MIN_BASELINE
from domain.fold_features import features

MODEL_SPEC = "crease-iforest-v1/trees120/auto/seed617"
ANOMALY_SCORE = 0.58


def keyed(reference):
    """Order the reference set by tag so its digest is stable across queries."""
    return sorted(
        ((row["sample_code"], features(row)) for row in reference),
        key=lambda item: item[0],
    )


def signature(reference, model_spec=MODEL_SPEC):
    serialized = json.dumps([model_spec, keyed(reference)], separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def _fit(reference):
    if len(reference) < MIN_BASELINE:
        raise DomainError(409, "insufficient historical folds for this box format")
    estimator = IsolationForest(
        n_estimators=120, contamination="auto", random_state=617, n_jobs=1
    )
    estimator.fit([features(row) for row in reference])
    return estimator


def calculate(reference, reading):
    estimator = _fit(reference)
    score = float(-estimator.score_samples([features(reading)])[0])
    return score, signature(reference)


def confusion(reference, retained, threshold):
    """Count both failure kinds on independently labeled retained samples."""
    if not retained:
        raise DomainError(409, "retained samples are required for a blind test")
    estimator = _fit(reference)
    scores = -estimator.score_samples([features(row) for row in retained])
    false_blocks = sum(
        1
        for row, score in zip(retained, scores, strict=True)
        if row["label"] == "good" and score >= threshold
    )
    false_passes = sum(
        1
        for row, score in zip(retained, scores, strict=True)
        if row["label"] == "bad" and score < threshold
    )
    return {"false_blocks": int(false_blocks), "false_passes": int(false_passes)}
