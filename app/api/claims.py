from fastapi import APIRouter, Depends, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import Claim

router = APIRouter(prefix="/claims", tags=["claims"])


class ClaimCreated(BaseModel):
    id: int
    status: str


@router.post("", status_code=status.HTTP_201_CREATED, response_model=ClaimCreated)
def create_claim(session: Session = Depends(get_session)) -> ClaimCreated:
    claim = Claim()
    session.add(claim)
    session.commit()
    return ClaimCreated(id=claim.id, status=claim.status)
