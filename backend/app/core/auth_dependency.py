from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError
from sqlalchemy.exc import SQLAlchemyError

from app.core.security import decode_access_token, get_refresh_session
from db.user_access import get_user_role

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")


def get_current_token_payload(token: str = Depends(oauth2_scheme)) -> dict:
    try:
        payload = decode_access_token(token)
        session_id = payload.get("session_id")
        if session_id is None or get_refresh_session(session_id) is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired or revoked",
            )
        return payload
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service unavailable",
        ) from exc


def get_current_user_id(payload: dict = Depends(get_current_token_payload)) -> int:
    try:
        user_id = int(payload.get("sub", ""))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Invalid user ID") from exc
    if user_id < 1 or user_id > 2147483647:
        raise HTTPException(status_code=401, detail="Invalid user ID")
    require_active_user(user_id)
    return user_id


def require_active_user(user_id: int) -> None:
    # 每次请求检查封禁状态，已有但未过期的 App 令牌也不能绕过封禁。
    try:
        role = get_user_role(user_id)
    except (SQLAlchemyError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="Account service unavailable") from exc
    if role is None:
        raise HTTPException(status_code=401, detail="User no longer exists")
    if role == 0:
        raise HTTPException(status_code=403, detail="Account is banned")


def require_authenticated(_: int = Depends(get_current_user_id)) -> None:
    return None
