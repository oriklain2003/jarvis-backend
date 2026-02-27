from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.models.user import User
from app.schemas.user_profile import (
    UserProfileCreate,
    UserProfileResponse,
    UserProfileUpdate,
)
from app.services import user_service
from app.websocket import manager

router = APIRouter(prefix="/user-profile", tags=["user-profile"])


@router.get("", response_model=UserProfileResponse)
def get_profile(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    profile = user_service.get_profile(db, user.id)
    if profile is None:
        raise HTTPException(status_code=404, detail="User profile not found")
    return profile


@router.put("", response_model=UserProfileResponse)
async def upsert_profile(
    body: UserProfileCreate | UserProfileUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if isinstance(body, UserProfileCreate):
        data = body.model_dump()
    else:
        data = body.model_dump(exclude_unset=True)
    profile = user_service.upsert_profile(db, user.id, **data)
    await manager.broadcast_to_user(
        user.id, "profile_updated", {"user_id": user.id}
    )
    return profile
