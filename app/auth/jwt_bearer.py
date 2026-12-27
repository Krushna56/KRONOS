from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decode_access_token
from app.db.models.user import User
from app.db.session import get_db

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")
oauth2_scheme_optional = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=False)


async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    username = decode_access_token(token)
    if username is None:
        raise credentials_exception

    result = await db.execute(select(User).where(User.username == username))
    user = result.scalars().first()
    if user is None:
        raise credentials_exception

    return user


async def get_optional_current_user(
    token: str | None = Depends(oauth2_scheme_optional),
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """Resolve authenticated user from Bearer token, or explicitly configured owner identity if unset."""
    if token:
        username = decode_access_token(token)
        if username is None:
            return None
        try:
            result = await db.execute(select(User).where(User.username == username))
            return result.scalars().first()
        except Exception:
            return None

    # Optional explicit single-owner configuration (never hardcoded, never bypasses protected /api/memory routes)
    import os
    owner_id_raw = (os.getenv("KRONOS_OWNER_USER_ID") or "").strip()
    if owner_id_raw.isdigit():
        try:
            result = await db.execute(select(User).where(User.id == int(owner_id_raw)))
            return result.scalars().first()
        except Exception:
            return None
    return None
