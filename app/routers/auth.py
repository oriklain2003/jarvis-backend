from fastapi import APIRouter, Depends, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.auth import (
    build_auth_url,
    create_jwt,
    exchange_code,
    get_current_user,
    get_google_userinfo,
    store_oauth_token,
)
from app.config import settings
from app.database import get_db
from app.models.user import User
from app.schemas.user import UserResponse
from app.services import user_service

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/login")
def login():
    url = build_auth_url()
    return RedirectResponse(url=url)


@router.get("/callback")
async def callback(code: str, db: Session = Depends(get_db)):
    # Exchange code for tokens
    token_data = await exchange_code(code)

    # Get user info from Google
    userinfo = await get_google_userinfo(token_data["access_token"])

    # Create or update user
    user = user_service.get_or_create_user(
        db,
        google_id=userinfo["id"],
        email=userinfo["email"],
        display_name=userinfo.get("name", userinfo["email"]),
        avatar_url=userinfo.get("picture"),
    )

    # Store OAuth token
    store_oauth_token(db, user.id, token_data)

    # Create JWT session token
    jwt_token = create_jwt(user.id)

    # Redirect to frontend with cookie
    is_prod = not settings.DEBUG
    response = RedirectResponse(url=settings.FRONTEND_URL)
    response.set_cookie(
        key="session_token",
        value=jwt_token,
        httponly=True,
        samesite="none" if is_prod else "lax",
        max_age=86400,
        secure=is_prod,
        path="/",
    )
    return response


@router.post("/logout")
def logout(response: Response):
    is_prod = not settings.DEBUG
    response.delete_cookie(
        "session_token",
        samesite="none" if is_prod else "lax",
        secure=is_prod,
        path="/",
    )
    return {"message": "Logged out"}


@router.get("/me", response_model=UserResponse)
def me(user: User = Depends(get_current_user)):
    return user
