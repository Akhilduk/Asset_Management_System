import secrets
from datetime import datetime, timedelta
from typing import Optional
from fastapi import APIRouter, Depends, Form, Request, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.templates import render, redirect_with_flash, POLICY_TERMS
from app.core.config import DEMO_OTP_MODE, OTP_RESEND_COOLDOWN_SECONDS
from app.models.domain import Allocation, Asset, User, PolicyVersion, SignedDocument, OTPChallenge
from app.services.audit import log_event
from app.services.pdf import create_signed_document_record
from app.services.utils import build_otp_state

router = APIRouter()

@router.get("/allocations", response_class=HTMLResponse)
@require_roles("hardware_admin", "hr_admin", "super_admin", "employee")
async def allocations_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    query = select(Allocation).order_by(Allocation.created_at.desc())
    if current_user.role == "employee":
        query = query.where(Allocation.employee_id == current_user.id)
    allocations = db.scalars(query).all()
    assets = db.scalars(select(Asset).where(Asset.status.in_(["available", "active", "under_maintenance"]))).all()
    employees = db.scalars(select(User).where(User.role == "employee")).all()
    policies = db.scalars(select(PolicyVersion).where(PolicyVersion.published == True)).all()
    documents = db.scalars(select(SignedDocument)).all()
    return render(
        request,
        "allocations.html",
        {
            "allocations": allocations,
            "assets": assets,
            "employees": employees,
            "policies": policies,
            "demo_otp_mode": DEMO_OTP_MODE,
            "active_policy": policies[0] if policies else None,
            "otp_state": build_otp_state(db, allocations),
            "document_map": {item.allocation_id: item for item in documents},
            "policy_terms": POLICY_TERMS[:5],
        },
        current_user,
    )

@router.post("/allocations")
@require_roles("hardware_admin", "super_admin")
async def create_allocation(
    request: Request,
    asset_id: int = Form(...),
    employee_id: int = Form(...),
    remarks: str = Form(""),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    asset = db.get(Asset, asset_id)
    allocation = Allocation(asset_id=asset_id, employee_id=employee_id, requested_by_id=current_user.id, status="submitted", remarks=remarks)
    asset.status = "pending_allocation"
    db.add(allocation)
    db.commit()
    log_event(db, "allocation", "submit", current_user.full_name, str(allocation.id), new_value=f"{asset.asset_code}->{employee_id}")
    return redirect_with_flash("/allocations", f"Allocation for {asset.asset_code} submitted for HR approval.")

@router.post("/allocations/{allocation_id}/decision")
@require_roles("hr_admin", "super_admin")
async def allocation_decision(
    request: Request,
    allocation_id: int,
    decision: str = Form(...),
    policy_id: Optional[int] = Form(None),
    remarks: str = Form(""),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    allocation = db.get(Allocation, allocation_id)
    old_status = allocation.status
    allocation.approved_by_id = current_user.id
    allocation.remarks = remarks
    if decision == "approve":
        allocation.status = "pending_signature"
        if policy_id:
            allocation.policy_id = policy_id
    elif decision == "send_back":
        allocation.status = "sent_back"
    else:
        allocation.status = "rejected"
        allocation.asset.status = "available"
    allocation.updated_at = datetime.utcnow()
    db.commit()
    log_event(
        db,
        "allocation",
        decision,
        current_user.full_name,
        str(allocation.id),
        old_value=f"status={old_status};remarks={allocation.remarks or '-'}",
        new_value=f"status={allocation.status};remarks={remarks or '-'}",
    )
    decision_text = {"approve": "approved", "send_back": "sent back", "reject": "rejected"}[decision]
    level = "success" if decision == "approve" else "warning"
    return redirect_with_flash("/allocations", f"Allocation #{allocation.id} {decision_text}.", level)

@router.post("/allocations/{allocation_id}/send-otp")
@require_roles("employee", "hardware_admin", "hr_admin", "super_admin")
async def send_otp(
    request: Request,
    allocation_id: int,
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    allocation = db.get(Allocation, allocation_id)
    if current_user.role == "employee" and allocation.employee_id != current_user.id:
        raise HTTPException(status_code=403)
    latest_challenge = db.scalar(
        select(OTPChallenge)
        .where(OTPChallenge.allocation_id == allocation.id)
        .order_by(OTPChallenge.created_at.desc())
    )
    if latest_challenge:
        resend_at = latest_challenge.created_at + timedelta(seconds=OTP_RESEND_COOLDOWN_SECONDS)
        remaining = int((resend_at - datetime.utcnow()).total_seconds())
        if remaining > 0:
            return redirect_with_flash("/allocations", f"Please wait {remaining} seconds before requesting another OTP.", "warning")
    otp_code = f"{secrets.randbelow(1000000):06d}"
    db.add(OTPChallenge(allocation_id=allocation.id, otp_code=otp_code, expires_at=datetime.utcnow() + timedelta(minutes=10)))
    db.commit()
    log_event(db, "otp", "generate", current_user.full_name, str(allocation.id), new_value=otp_code if DEMO_OTP_MODE else "generated")
    message = f"OTP generated for allocation #{allocation.id}."
    if DEMO_OTP_MODE:
        message += f" Demo OTP: {otp_code}"
    return redirect_with_flash("/allocations", message)

@router.post("/allocations/{allocation_id}/sign")
@require_roles("employee")
async def sign_allocation(
    request: Request,
    allocation_id: int,
    otp_code: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    allocation = db.get(Allocation, allocation_id)
    if allocation.employee_id != current_user.id:
        raise HTTPException(status_code=403)
    challenge = db.scalar(
        select(OTPChallenge)
        .where(OTPChallenge.allocation_id == allocation_id, OTPChallenge.consumed == False)
        .order_by(OTPChallenge.created_at.desc())
    )
    if not challenge or challenge.expires_at < datetime.utcnow() or challenge.otp_code != otp_code:
        return redirect_with_flash("/allocations", "OTP is invalid or expired. Generate a new code and try again.", "error")
    challenge.consumed = True
    old_status = allocation.status
    allocation.status = "signed"
    allocation.asset.status = "active"
    document = create_signed_document_record(db, allocation, otp_code, current_user.full_name)
    db.commit()
    log_event(
        db,
        "allocation",
        "sign",
        current_user.full_name,
        str(allocation.id),
        old_value=f"status={old_status};asset_status=pending_signature",
        new_value=f"status={allocation.status};document={document.document_number};asset_status={allocation.asset.status}",
    )
    return redirect_with_flash("/allocations", f"Allocation signed successfully. Document {document.document_number} is ready.")
