from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ReturnInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    observation_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    remeasured_elapsed_minutes: float = Field(ge=1, le=1440)
    note: str | None = Field(default=None, max_length=600)


class ReturnItem(BaseModel):
    observation_id: str
    remeasured_elapsed_minutes: float
    note: str | None
    submitted_by: UUID
    created_at: datetime


class RoundItem(BaseModel):
    id: UUID
    run_id: UUID
    capacity: int
    state: str
    created_by: UUID
    created_at: datetime
    completed_at: datetime | None


class RoundDetail(RoundItem):
    plan: dict[str, Any]


class CalibrationResult(BaseModel):
    model_config = ConfigDict(extra="ignore")
    complete: bool
    threshold_minutes: float
    held_sectors: list[str]
    partial: bool
    tail_rate: float | None
    tail_rate_standard_error: float | None
    coverage_population: str
    sectors: list[dict[str, Any]]
    outstanding_orders: list[str]
    rejected: list[dict[str, Any]]
    inclusion_probabilities: dict[str, float]
