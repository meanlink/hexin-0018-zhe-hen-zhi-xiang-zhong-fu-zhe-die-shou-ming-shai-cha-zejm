"""Inspect reference history and run blind acceptance trials for new baselines."""
from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from core.access import allow
from core.db import transaction
from domain import baseline_store, control_store, station_limits
from domain.anomaly import ANOMALY_SCORE, MODEL_SPEC
from domain.contracts import CandidateInput, ControlInput, Format
from domain.fold_features import SIGNALS

router = APIRouter(prefix="/baseline", tags=["Reference baselines"])
reviewer = allow("admin")


@router.get("")
def baseline(_=Depends(allow())):
    with transaction() as conn:
        return {
            "model": MODEL_SPEC, "outlier_score_at": ANOMALY_SCORE, "features": SIGNALS,
            "stock_limits": station_limits.FORMAT_LIMITS,
            "formats": control_store.overview(conn),
            "in_use": [
                {key: value for key, value in baseline_store.in_use(conn, code.value).items()
                 if key != "reference"}
                for code in Format
            ],
        }


@router.post("/samples")
def add_reference(body: ControlInput, _=Depends(reviewer)):
    with transaction() as conn:
        return control_store.add(conn, body.model_dump(mode="json"))


@router.get("/candidates")
def list_candidates(format: Format | None = None, limit: int = Query(20, ge=1, le=100),
                    _=Depends(allow())):
    with transaction() as conn:
        return baseline_store.list_for(conn, None if format is None else format.value)[:limit]


@router.get("/candidates/pending")
def pending(format: Format, _=Depends(allow())):
    with transaction() as conn:
        return {
            "format": format.value,
            "candidates": baseline_store.pending(conn, format.value),
            "in_use": {key: value for key, value
                       in baseline_store.in_use(conn, format.value).items()
                       if key != "reference"},
        }


@router.post("/candidates")
def submit_candidate(body: CandidateInput, actor=Depends(reviewer)):
    with transaction() as conn:
        return baseline_store.submit(conn, body.model_dump(mode="json"), actor["username"])


@router.get("/candidates/{candidate_id}")
def candidate_detail(candidate_id: int, _=Depends(allow())):
    with transaction() as conn:
        row = baseline_store.get(conn, candidate_id)
        batches = {role: baseline_store.samples(conn, candidate_id, role)
                   for role in ("training", "retained")}
        return {**row, **batches}


@router.post("/candidates/{candidate_id}/retry")
def retry_trial(candidate_id: int, _=Depends(reviewer)):
    with transaction() as conn:
        return baseline_store.retry(conn, candidate_id)


@router.post("/candidates/{candidate_id}/enable")
def enable(candidate_id: int, actor=Depends(reviewer)):
    with transaction() as conn:
        row = baseline_store.activate(conn, candidate_id, actor["username"])
    if row["status"] == "rejected":
        return JSONResponse(status_code=409, content=jsonable_encoder(row))
    return row


@router.post("/candidates/{candidate_id}/withdraw")
def withdraw(candidate_id: int, _=Depends(reviewer)):
    with transaction() as conn:
        return baseline_store.supersede(conn, candidate_id)
