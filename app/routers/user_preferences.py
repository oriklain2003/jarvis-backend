from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.models.user import User
from app.schemas.user_preference import (
    UserPreferenceCreate,
    UserPreferenceResponse,
    UserPreferenceUpdate,
)
from app.services import user_service

router = APIRouter(prefix="/user-preferences", tags=["user-preferences"])


@router.get("", response_model=UserPreferenceResponse)
def get_preferences(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pref = user_service.get_preferences(db, user.id)
    if pref is None:
        raise HTTPException(status_code=404, detail="User preferences not found")
    return pref


@router.put("", response_model=UserPreferenceResponse)
def upsert_preferences(
    body: UserPreferenceCreate | UserPreferenceUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if isinstance(body, UserPreferenceCreate):
        data = body.model_dump()
    else:
        data = body.model_dump(exclude_unset=True)
    data.pop("user_id", None)
    return user_service.upsert_preferences(db, user.id, **data)
