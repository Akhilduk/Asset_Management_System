import csv
import io
from fastapi import APIRouter, Depends, Request, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.templates import render
from app.models.domain import Asset, Allocation, MaintenanceTicket, TravelRequest, ReturnRequest, AuditVerification, SignedDocument, AuditLog
from app.services.dashboard import build_management_summary
from app.services.utils import get_current_holder

router = APIRouter()

@router.get("/reports", response_class=HTMLResponse)
@require_roles("super_admin", "hardware_admin", "hr_admin", "director", "auditor")
async def reports_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    signed_documents = db.scalars(select(SignedDocument).order_by(SignedDocument.created_at.desc())).all()
    reports = {
        "asset_health": db.scalars(select(Asset)).all(),
        "employee_profiles": db.scalars(select(Allocation).order_by(Allocation.created_at.desc())).all(),
        "maintenance": db.scalars(select(MaintenanceTicket).order_by(MaintenanceTicket.created_at.desc())).all(),
        "travel": db.scalars(select(TravelRequest).order_by(TravelRequest.created_at.desc())).all(),
        "returns": db.scalars(select(ReturnRequest).order_by(ReturnRequest.created_at.desc())).all(),
        "verifications": db.scalars(select(AuditVerification).order_by(AuditVerification.created_at.desc())).all(),
        "documents": signed_documents,
    }
    report_summary = {
        "total_assets": len(reports["asset_health"]),
        "active_assets": sum(1 for asset in reports["asset_health"] if asset.status == "active"),
        "open_tickets": sum(1 for ticket in reports["maintenance"] if ticket.status != "closed"),
        "signed_allocations": sum(1 for item in reports["employee_profiles"] if item.status == "signed"),
        "approved_travel": sum(1 for item in reports["travel"] if item.status == "approved"),
        "verified_returns": sum(1 for item in reports["returns"] if item.status == "verified"),
        "scan_deviations": sum(1 for item in reports["verifications"] if item.result != "matched"),
        "idle_assets": sum(1 for asset in reports["asset_health"] if asset.status == "available"),
    }
    return render(
        request,
        "reports.html",
        {
            "reports": reports,
            "report_summary": report_summary,
            "holder_map": {asset.id: get_current_holder(asset, db) for asset in reports["asset_health"]},
            "document_map": {item.allocation_id: item for item in signed_documents},
        },
        current_user,
    )

@router.get("/management/reports", response_class=HTMLResponse)
@require_roles("director", "super_admin")
async def management_reports_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    management = build_management_summary(db)
    return render(
        request,
        "management_reports.html",
        {
            "management": management,
            "holder_map": {asset.id: get_current_holder(asset, db) for asset in management["idle_assets"] + management["repair_assets"] + management["risk_assets"]},
        },
        current_user,
    )

@router.get("/reports/export/{report_name}")
@require_roles("super_admin", "hardware_admin", "hr_admin", "director", "auditor")
async def export_report(report_name: str, request: Request, db: Session = Depends(get_db)):
    output = io.StringIO()
    writer = csv.writer(output)
    if report_name == "assets":
        writer.writerow(["asset_code", "name", "serial", "status", "location"])
        for asset in db.scalars(select(Asset)).all():
            writer.writerow([asset.asset_code, asset.name, asset.serial_number, asset.status, asset.location.name])
    elif report_name == "audit":
        writer.writerow(["module", "action", "actor", "reference_id", "created_at"])
        for item in db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc())).all():
            writer.writerow([item.module, item.action, item.actor_name, item.reference_id, item.created_at.isoformat()])
    else:
        raise HTTPException(status_code=404)
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename={report_name}.csv"})
