from datetime import date

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from core.access import allow
from core.db import transaction
from domain import surveys

router = APIRouter(prefix="/reflection-surveys", tags=["连续性分组"])


class Survey(BaseModel):
    day: date
    threshold: float = Field(ge=0.15, le=10)


@router.post("")
def request_survey(body: Survey, _user=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return surveys.submit(conn, body.day, body.threshold)


@router.get("/{survey_id}")
def survey_detail(survey_id: int, _user=Depends(allow())):
    with transaction() as conn:
        return surveys.describe(conn, survey_id)
