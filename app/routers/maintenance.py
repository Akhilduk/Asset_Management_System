from datetime import datetime
from typing import Optional
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.templates import render, redirect_with_flash
from app.models.domain import MaintenanceTicket, Allocation, Asset
from app.services.audit import log_event

router = APIRouter()

@router.get("/maintenance", response_class=HTMLResponse)
@require_roles("employee", "hardware_admin", "super_admin")
async def maintenance_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    tickets = db.scalars(select(MaintenanceTicket).order_by(MaintenanceTicket.created_at.desc())).all()
    assets_query = select(Asset)
    if current_user.role == "employee":
        allocations = db.scalars(select(Allocation).where(Allocation.employee_id == current_user.id, Allocation.status.in_(["pending_signature", "signed"]))).all()
        asset_ids = [allocation.asset_id for allocation in allocations]
        assets = db.scalars(assets_query.where(Asset.id.in_(asset_ids) if asset_ids else Asset.id == -1)).all()
    else:
        assets = db.scalars(assets_query).all()
    return render(request, "maintenance.html", {"tickets": tickets, "assets": assets}, current_user)

@router.post("/maintenance")
@require_roles("employee", "hardware_admin", "super_admin")
async def create_ticket(
    request: Request,
    asset_id: int = Form(...),
    issue_type: str = Form(...),
    description: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    ticket = MaintenanceTicket(asset_id=asset_id, raised_by_id=current_user.id, issue_type=issue_type, description=description)
    asset = db.get(Asset, asset_id)
    asset.status = "under_maintenance"
    db.add(ticket)
    db.commit()
    log_event(db, "maintenance", "raise", current_user.full_name, str(ticket.id), new_value=issue_type)
    return redirect_with_flash("/maintenance", f"Maintenance ticket #{ticket.id} created.")

@router.post("/maintenance/{ticket_id}/update")
@require_roles("hardware_admin", "super_admin")
async def update_ticket(
    request: Request,
    ticket_id: int,
    status: str = Form(...),
    resolution_notes: str = Form(""),
    replacement_asset_id: Optional[int] = Form(None),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    ticket = db.get(MaintenanceTicket, ticket_id)
    old_status = ticket.status
    ticket.status = status
    ticket.assigned_to_id = current_user.id
    ticket.resolution_notes = resolution_notes
    ticket.updated_at = datetime.utcnow()
    if status == "closed":
        ticket.asset.status = "active"
    if status == "replaced" and replacement_asset_id:
        replacement = db.get(Asset, replacement_asset_id)
        ticket.replacement_asset_id = replacement_asset_id
        replacement.status = "pending_allocation"
        ticket.asset.status = "retired"
        db.add(
            Allocation(
                asset_id=replacement_asset_id,
                employee_id=ticket.raised_by_id,
                requested_by_id=current_user.id,
                status="submitted",
                remarks="Replacement asset requires fresh signing.",
            )
        )
    db.commit()
    log_event(
        db,
        "maintenance",
        status,
        current_user.full_name,
        str(ticket.id),
        old_value=f"status={old_status};replacement_asset={ticket.replacement_asset_id or '-'}",
        new_value=f"status={ticket.status};notes={resolution_notes or '-'};replacement_asset={ticket.replacement_asset_id or '-'}",
    )
    return redirect_with_flash("/maintenance", f"Ticket #{ticket.id} updated to {status.replace('_', ' ')}.")
