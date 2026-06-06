from typing import Optional
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.templates import render, redirect_with_flash
from app.models.domain import ReturnRequest, Allocation, Asset
from app.services.audit import log_event

router = APIRouter()

@router.get("/returns", response_class=HTMLResponse)
@require_roles("employee", "hardware_admin", "hr_admin", "super_admin")
async def returns_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    returns = db.scalars(select(ReturnRequest).order_by(ReturnRequest.created_at.desc())).all()
    if current_user.role == "employee":
        allocations = db.scalars(select(Allocation).where(Allocation.employee_id == current_user.id, Allocation.status == "signed")).all()
        assets = [allocation.asset for allocation in allocations]
    else:
        assets = db.scalars(select(Asset)).all()
    return render(request, "returns.html", {"returns": returns, "assets": assets}, current_user)

@router.post("/returns")
@require_roles("employee", "hardware_admin", "hr_admin", "super_admin")
async def create_return(
    request: Request,
    asset_id: int = Form(...),
    reason: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    employee_id = current_user.id
    if current_user.role != "employee":
        latest = db.scalar(select(Allocation).where(Allocation.asset_id == asset_id).order_by(Allocation.created_at.desc()))
        employee_id = latest.employee_id if latest else current_user.id
    item = ReturnRequest(asset_id=asset_id, employee_id=employee_id, initiated_by_role=current_user.role, reason=reason)
    db.add(item)
    db.commit()
    log_event(db, "return", "initiate", current_user.full_name, str(item.id), new_value=reason)
    return redirect_with_flash("/returns", f"Return request #{item.id} initiated.")

@router.post("/returns/{return_id}/verify")
@require_roles("hardware_admin", "hr_admin", "super_admin")
async def verify_return(
    request: Request,
    return_id: int,
    condition_notes: str = Form(...),
    qr_verified: Optional[str] = Form(None),
    liability_amount: int = Form(0),
    exit_clearance_status: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    item = db.get(ReturnRequest, return_id)
    old_status = item.status
    old_clearance = item.exit_clearance_status
    item.condition_notes = condition_notes
    item.qr_verified = bool(qr_verified)
    item.liability_amount = liability_amount
    item.exit_clearance_status = exit_clearance_status
    item.status = "verified"
    item.asset.status = "available" if liability_amount == 0 else "liability_hold"
    latest_allocation = db.scalar(select(Allocation).where(Allocation.asset_id == item.asset_id).order_by(Allocation.created_at.desc()))
    if latest_allocation and exit_clearance_status == "completed":
        latest_allocation.status = "returned"
    db.commit()
    log_event(
        db,
        "return",
        "verify",
        current_user.full_name,
        str(item.id),
        old_value=f"status={old_status};clearance={old_clearance};liability={item.liability_amount}",
        new_value=f"status={item.status};clearance={item.exit_clearance_status};liability={item.liability_amount};notes={condition_notes}",
    )
    return redirect_with_flash("/returns", f"Return request #{item.id} verified with clearance status {exit_clearance_status.replace('_', ' ')}.")
