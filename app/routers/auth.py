from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.core.security import verify_password, serializer
from app.core.templates import render, redirect_with_flash
from app.models.domain import User

router = APIRouter()

@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user:
        return redirect_with_flash("/dashboard", "Already logged in.", "info")
    return render(request, "login.html", {"error": None})

@router.post("/login", response_class=HTMLResponse)
async def login(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == email))
    if not user or not verify_password(password, user.password_hash):
        return render(request, "login.html", {"error": "Invalid credentials"})
    response = redirect_with_flash("/dashboard", f"Welcome back, {user.full_name}.", "success")
    response.set_cookie("session", serializer.dumps({"user_id": user.id}), httponly=True, samesite="lax")
    return response

@router.get("/logout")
async def logout():
    response = redirect_with_flash("/login", "You have been signed out.", "success")
    response.delete_cookie("session")
    return response
