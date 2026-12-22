"""
auth_routes.py - Login and Register Sprint 1 by Ziyad
POST /api/auth/register, POST /api/auth/login, GET /api/auth/me
"""


import math
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from database import get_db
from models import LoginAttempt, User, UserRole
from schemas import UserRegister, UserLogin, TokenResponse, UserProfileResponse
from auth import hash_password, verify_password, create_access_token, get_current_user, ACCESS_TOKEN_EXPIRE_MINUTES


router = APIRouter(prefix="/auth", tags=["Authentication"])

MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 15


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _attempt_key(user, identifier: str) -> str:
    # A real account is tracked by its id, so its username and its email share
    # one counter. Unknown names are tracked too, so the answer does not reveal
    # which accounts exist.
    return f"user:{user.id}" if user else f"name:{identifier}"[:120]


def _too_many_attempts(minutes_left: int) -> HTTPException:
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        f"Too many failed login attempts. Try again in {minutes_left} minute(s).",
        headers={"Retry-After": str(minutes_left * 60)},
    )


def _record_failure(db: Session, attempt, key: str, now: datetime):
    if attempt is None:
        attempt = LoginAttempt(identifier=key, failed_count=0)
        db.add(attempt)
    attempt.failed_count += 1
    attempt.last_failed_at = now
    if attempt.failed_count >= MAX_FAILED_LOGINS:
        attempt.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
    try:
        db.commit()
    except IntegrityError:
        # Two failures for a new name arrived together; the other one was saved.
        db.rollback()


@router.post("/register", response_model=UserProfileResponse, status_code=201)
def register(data: UserRegister, db: Session = Depends(get_db)):
    if db.query(User).filter(User.username == data.username).first():
        raise HTTPException(409, f"Username '{data.username}' already registered")
    if db.query(User).filter(User.email == data.email).first():
        raise HTTPException(409, f"Email '{data.email}' already registered")
    

    user = User(
        username=data.username,
        email=data.email,
        hashed_password=hash_password(data.password),
        full_name=data.full_name,
        role=UserRole.STAFF,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user



@router.post("/login", response_model=TokenResponse)
def login(data: OAuth2PasswordRequestForm=Depends(), db: Session = Depends(get_db)):
    # Accept either username or email, case-insensitively, so people who
    # type the email they just registered with can still sign in.
    identifier = data.username.strip().lower()
    user = db.query(User).filter(
        or_(
            func.lower(User.username) == identifier,
            func.lower(User.email) == identifier,
        )
    ).first()

    # After MAX_FAILED_LOGINS wrong passwords in a row the name is locked for
    # LOCKOUT_MINUTES. While locked even the right password is refused.
    now = _utcnow()
    key = _attempt_key(user, identifier)
    attempt = db.query(LoginAttempt).filter(LoginAttempt.identifier == key).first()
    if attempt and attempt.locked_until:
        if attempt.locked_until > now:
            seconds_left = (attempt.locked_until - now).total_seconds()
            raise _too_many_attempts(max(1, math.ceil(seconds_left / 60)))
        # The lock has run out: start counting again from zero.
        attempt.failed_count = 0
        attempt.locked_until = None

    if not user or not verify_password(data.password, user.hashed_password):
        _record_failure(db, attempt, key, now)
        raise HTTPException(401, "Invalid username or password")
    if not user.is_active:
        raise HTTPException(403, "Account deactivated")

    if attempt:
        db.delete(attempt)
        db.commit()

    token = create_access_token(
        data={"sub": user.username, "user_id": user.id, "role": user.role.value},
        expires_delta=timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
    )
    return TokenResponse(
        access_token=token, user_id=user.id,
        username=user.username, role=user.role.value,
    )



@router.get("/me", response_model=UserProfileResponse)
def me(current_user: User = Depends(get_current_user)):
    return current_user