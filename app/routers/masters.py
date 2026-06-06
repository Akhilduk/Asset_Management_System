from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.templates import render, redirect_with_flash
from app.models.domain import Category, Vendor, Location
from app.services.audit import log_event

router = APIRouter()

@router.get("/masters", response_class=HTMLResponse)
@require_roles("super_admin")
async def masters_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    return render(
        request,
        "masters.html",
        {
            "categories": db.scalars(select(Category)).all(),
            "vendors": db.scalars(select(Vendor)).all(),
            "locations": db.scalars(select(Location)).all(),
        },
        current_user,
    )

@router.post("/masters/{master_type}")
@require_roles("super_admin")
async def create_master(
    request: Request,
    master_type: str,
    name: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if master_type not in ["categories", "vendors", "locations"]:
        return redirect_with_flash("/masters", "Invalid master type.", "error")
    model_map = {"categories": Category, "vendors": Vendor, "locations": Location}[master_type]
    if db.scalar(select(model_map).where(model_map.name == name)):
        return redirect_with_flash("/masters", f"{name} already exists in {master_type}.", "error")
    db.add(model_map(name=name))
    db.commit()
    log_event(db, "masters", "create", current_user.full_name, master_type, new_value=name)
    return redirect_with_flash("/masters", f"{name} added to {master_type}.")
