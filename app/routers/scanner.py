from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.templates import render, redirect_with_flash
from app.models.domain import Asset, AuditVerification
from app.services.audit import log_event

router = APIRouter()

@router.get("/scanner", response_class=HTMLResponse)
@require_roles("hardware_admin", "auditor", "super_admin")
async def scanner_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    found_asset = None
    asset_code = request.query_params.get("asset_code")
    if asset_code:
        found_asset = db.scalar(select(Asset).where(Asset.asset_code == asset_code))
    recent_verifications = db.scalars(select(AuditVerification).order_by(AuditVerification.created_at.desc()).limit(10)).all()
    status_counts = {
        "matched": db.scalar(select(func.count(AuditVerification.id)).where(AuditVerification.result == "matched")) or 0,
        "mismatch": db.scalar(select(func.count(AuditVerification.id)).where(AuditVerification.result == "mismatch")) or 0,
        "missing": db.scalar(select(func.count(AuditVerification.id)).where(AuditVerification.result == "missing")) or 0,
    }
    return render(
        request,
        "scanner.html",
        {"found_asset": found_asset, "recent_verifications": recent_verifications, "status_counts": status_counts},
        current_user,
    )

@router.post("/scanner/verify")
@require_roles("hardware_admin", "auditor", "super_admin")
async def scanner_verify(
    request: Request,
    asset_code: str = Form(...),
    result: str = Form(...),
    notes: str = Form(""),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    asset = db.scalar(select(Asset).where(Asset.asset_code == asset_code))
    if asset:
        db.add(AuditVerification(asset_id=asset.id, verified_by_id=current_user.id, result=result, notes=notes))
        db.commit()
        log_event(db, "scanner", "verify", current_user.full_name, asset_code, new_value=result)
    return redirect_with_flash(f"/scanner?asset_code={asset_code}", f"Verification recorded for {asset_code}: {result}.")
