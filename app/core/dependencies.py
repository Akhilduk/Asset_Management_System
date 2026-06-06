from fastapi import Request, Depends, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from typing import Optional, Callable
from functools import wraps
from itsdangerous import BadSignature

from .database import get_db
from .security import serializer

def get_current_user(request: Request, db: Session) -> Optional[object]: # Need to use object temporarily to avoid circular import, or import User later
    from app.models.domain import User
    raw = request.cookies.get("session")
    if not raw:
        return None
    try:
        data = serializer.loads(raw)
    except BadSignature:
        return None
    return db.get(User, data.get("user_id"))

def require_user(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401)
    return user

def require_roles(*roles: str):
    def decorator(func: Callable):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            request: Request = kwargs["request"]
            db: Session = kwargs["db"]
            user = get_current_user(request, db)
            if not user:
                return RedirectResponse("/login", status_code=303)
            if user.role not in roles:
                raise HTTPException(status_code=403)
            return await func(*args, **kwargs)
        return wrapper
    return decorator
