from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.enums import Role
from src.security import current_user, require
from src.schemas.remeasurement import CalibrationResult, ReturnInput, RoundDetail, RoundItem
from src.services import remeasurement


router = APIRouter(prefix="/runs/{run_id}/remeasurement-rounds", tags=["Remeasurement rounds"])


@router.post("", response_model=RoundDetail, status_code=201)
def open_round(
    run_id: UUID,
    capacity: Annotated[int, Query(ge=0, le=500)],
    user=Depends(require(Role.ANALYST)),
):
    round_row, _created = remeasurement.open_round(run_id, capacity, user["id"])
    return round_row


@router.get("", response_model=list[RoundItem])
def list_rounds(
    run_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return remeasurement.list_rounds(run_id, limit, offset)


@router.get("/{round_id}", response_model=RoundDetail)
def detail(run_id: UUID, round_id: UUID, _user=Depends(current_user)):
    return remeasurement.detail(run_id, round_id)


@router.post("/{round_id}/returns", response_model=RoundDetail)
def submit_return(
    run_id: UUID,
    round_id: UUID,
    data: ReturnInput,
    user=Depends(require(Role.ANALYST)),
):
    round_row, _stored = remeasurement.submit_return(run_id, round_id, data, user["id"])
    return round_row


@router.get("/{round_id}/results", response_model=CalibrationResult)
def results(run_id: UUID, round_id: UUID, _user=Depends(current_user)):
    return remeasurement.results(run_id, round_id)
