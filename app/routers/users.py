from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.security import hash_password
from app.core.templates import render, redirect_with_flash
from app.models.domain import User
from app.services.audit import log_event

router = APIRouter()

@router.get("/users", response_class=HTMLResponse)
@require_roles("super_admin")
async def users_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    users = db.scalars(select(User).order_by(User.full_name)).all()
    return render(request, "users.html", {"users": users}, current_user)

@router.post("/users")
@require_roles("super_admin")
async def create_user(
    request: Request,
    full_name: str = Form(...),
    email: str = Form(...),
    employee_code: str = Form(...),
    role: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if db.scalar(select(User).where(User.email == email)):
        return redirect_with_flash("/users", f"The email {email} already exists.", "error")
    if db.scalar(select(User).where(User.employee_code == employee_code)):
        return redirect_with_flash("/users", f"The employee code {employee_code} already exists.", "error")
    db.add(User(full_name=full_name, email=email, employee_code=employee_code, role=role, password_hash=hash_password(password)))
    db.commit()
    log_event(db, "users", "create", current_user.full_name, email, new_value=role)
    return redirect_with_flash("/users", f"User {full_name} created successfully.")
