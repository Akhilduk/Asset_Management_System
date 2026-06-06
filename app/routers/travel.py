from datetime import date
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.templates import render, redirect_with_flash
from app.models.domain import TravelRequest, Allocation, Asset
from app.services.audit import log_event
from app.services.dashboard import build_request_history

router = APIRouter()

@router.get("/travel", response_class=HTMLResponse)
@require_roles("employee", "director", "super_admin")
async def travel_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    query = select(TravelRequest).order_by(TravelRequest.created_at.desc())
    if current_user.role == "employee":
        query = query.where(TravelRequest.employee_id == current_user.id)
        allocations = db.scalars(select(Allocation).where(Allocation.employee_id == current_user.id, Allocation.status == "signed")).all()
        assets = [allocation.asset for allocation in allocations]
    else:
        assets = db.scalars(select(Asset)).all()
    travel_requests = db.scalars(query).all()
    return render(request, "travel.html", {"travel_requests": travel_requests, "assets": assets}, current_user)

@router.post("/travel")
@require_roles("employee")
async def create_travel_request(
    request: Request,
    asset_id: int = Form(...),
    destination_country: str = Form(...),
    purpose: str = Form(...),
    departure_date: date = Form(...),
    return_date: date = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    travel = TravelRequest(
        asset_id=asset_id,
        employee_id=current_user.id,
        destination_country=destination_country,
        purpose=purpose,
        departure_date=departure_date,
        return_date=return_date,
    )
    db.add(travel)
    db.commit()
    log_event(db, "travel", "submit", current_user.full_name, str(travel.id), new_value=destination_country)
    return redirect_with_flash("/travel", f"Travel request #{travel.id} submitted for approval.")

@router.post("/travel/{travel_id}/decision")
@require_roles("director", "super_admin")
async def travel_decision(
    request: Request,
    travel_id: int,
    decision: str = Form(...),
    director_comment: str = Form(""),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    travel = db.get(TravelRequest, travel_id)
    travel.status = "approved" if decision == "approve" else "rejected"
    travel.director_comment = director_comment
    db.commit()
    log_event(db, "travel", decision, current_user.full_name, str(travel.id), new_value=director_comment)
    return redirect_with_flash("/travel", f"Travel request #{travel.id} {travel.status}.", "success" if travel.status == "approved" else "warning")

@router.get("/requests", response_class=HTMLResponse)
@require_roles("employee")
async def request_history_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    history = build_request_history(db, current_user)
    return render(request, "requests.html", {"history": history}, current_user)
