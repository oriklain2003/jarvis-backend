import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User, UserPreference, UserProfile

_JSON_FIELDS = {"notification_settings", "dashboard_layout", "gemini_persona"}
_PROFILE_JSON_FIELDS = {"routines"}


def get_user(db: Session, user_id: str) -> User | None:
    return db.get(User, user_id)


def get_user_by_google_id(db: Session, google_id: str) -> User | None:
    return db.scalars(
        select(User).where(User.google_id == google_id)
    ).first()


def get_or_create_user(
    db: Session,
    google_id: str,
    email: str,
    display_name: str,
    avatar_url: str | None = None,
) -> User:
    user = get_user_by_google_id(db, google_id)
    if user:
        user.email = email
        user.display_name = display_name
        user.avatar_url = avatar_url
        db.commit()
        db.refresh(user)
        return user
    user = User(
        google_id=google_id,
        email=email,
        display_name=display_name,
        avatar_url=avatar_url,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _serialize_json_fields(data: dict) -> dict:
    for field in _JSON_FIELDS:
        if field in data and data[field] is not None:
            data[field] = json.dumps(data[field])
    return data


def _deserialize_json_fields(pref: UserPreference) -> UserPreference:
    for field in _JSON_FIELDS:
        val = getattr(pref, field, None)
        if isinstance(val, str):
            setattr(pref, field, json.loads(val))
    return pref


def get_preferences(db: Session, user_id: str) -> UserPreference | None:
    pref = db.scalars(
        select(UserPreference).where(UserPreference.user_id == user_id)
    ).first()
    if pref:
        return _deserialize_json_fields(pref)
    return None


def upsert_preferences(db: Session, user_id: str, **kwargs) -> UserPreference:
    pref = db.scalars(
        select(UserPreference).where(UserPreference.user_id == user_id)
    ).first()

    if pref is None:
        data = {"user_id": user_id, **kwargs}
        data = _serialize_json_fields(data)
        pref = UserPreference(**data)
        db.add(pref)
    else:
        update_data = _serialize_json_fields(dict(kwargs))
        for field, value in update_data.items():
            setattr(pref, field, value)

    db.commit()
    db.refresh(pref)
    return _deserialize_json_fields(pref)


# --- UserProfile helpers ---


def _serialize_profile_json(data: dict) -> dict:
    for field in _PROFILE_JSON_FIELDS:
        if field in data and data[field] is not None:
            data[field] = json.dumps(data[field])
    return data


def _deserialize_profile_json(profile: UserProfile) -> UserProfile:
    for field in _PROFILE_JSON_FIELDS:
        val = getattr(profile, field, None)
        if isinstance(val, str):
            setattr(profile, field, json.loads(val))
    return profile


def get_profile(db: Session, user_id: str) -> UserProfile | None:
    profile = db.scalars(
        select(UserProfile).where(UserProfile.user_id == user_id)
    ).first()
    if profile:
        return _deserialize_profile_json(profile)
    return None


def upsert_profile(db: Session, user_id: str, **kwargs) -> UserProfile:
    profile = db.scalars(
        select(UserProfile).where(UserProfile.user_id == user_id)
    ).first()

    if profile is None:
        data = {"user_id": user_id, **kwargs}
        data = _serialize_profile_json(data)
        profile = UserProfile(**data)
        db.add(profile)
    else:
        update_data = _serialize_profile_json(dict(kwargs))
        for field, value in update_data.items():
            setattr(profile, field, value)

    db.commit()
    db.refresh(profile)
    return _deserialize_profile_json(profile)
