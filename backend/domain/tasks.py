"""Dispatch fold analysis and baseline blind trials from the shared durable queue."""
from core.errors import DomainError
from domain import baseline_store
from domain.evaluate import reading_result


def failed(conn, kind, payload, reason):
    """Record why a worker request failed, after its calculation rolled back."""
    if kind == baseline_store.KIND:
        baseline_store.mark_failed(conn, payload["candidate_id"], reason)


def run(conn, kind, payload):
    if kind == "analyze_fold":
        return reading_result(conn, payload["reading_id"])
    if kind == baseline_store.KIND:
        return baseline_store.summary(baseline_store.trial(conn, payload["candidate_id"]))
    raise DomainError(422, f"unknown fold bench job {kind}")
