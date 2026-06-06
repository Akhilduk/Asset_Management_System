import csv
import io
from fastapi import APIRouter, Depends, Form, Request, UploadFile, File, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.templates import render, redirect_with_flash
from app.models.domain import Asset, User, Category, Vendor, Location
from app.services.audit import log_event
from app.services.qr import save_qr
from app.services.utils import generate_asset_code
from app.services.dashboard import build_asset_history

router = APIRouter()

@router.get("/assets", response_class=HTMLResponse)
@require_roles("hardware_admin", "super_admin", "auditor")
async def assets_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    assets = db.scalars(select(Asset).order_by(Asset.created_at.desc())).all()
    employees = db.scalars(select(User).where(User.role == "employee")).all()
    categories = db.scalars(select(Category)).all()
    vendors = db.scalars(select(Vendor)).all()
    locations = db.scalars(select(Location)).all()
    return render(
        request,
        "assets.html",
        {"assets": assets, "employees": employees, "categories": categories, "vendors": vendors, "locations": locations},
        current_user,
    )

@router.post("/assets")
@require_roles("hardware_admin", "super_admin")
async def create_asset(
    request: Request,
    name: str = Form(...),
    model: str = Form(...),
    serial_number: str = Form(...),
    category_id: int = Form(...),
    vendor_id: int = Form(...),
    location_id: int = Form(...),
    specification: str = Form(""),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if db.scalar(select(Asset).where(Asset.serial_number == serial_number)):
        return redirect_with_flash("/assets", f"Serial number {serial_number} is already registered.", "error")
    asset = Asset(
        asset_code=generate_asset_code(db),
        name=name,
        model=model,
        serial_number=serial_number,
        category_id=category_id,
        vendor_id=vendor_id,
        location_id=location_id,
        specification=specification,
    )
    db.add(asset)
    db.flush()
    asset.qr_path = save_qr(asset)
    db.commit()
    log_event(db, "asset", "create", current_user.full_name, asset.asset_code, new_value=serial_number)
    return redirect_with_flash("/assets", f"Asset {asset.asset_code} created with QR label.")

@router.post("/assets/bulk-upload")
@require_roles("hardware_admin", "super_admin")
async def bulk_upload_assets(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    content = (await file.read()).decode("utf-8")
    reader = csv.DictReader(io.StringIO(content))
    errors = []
    for row in reader:
        if db.scalar(select(Asset).where(Asset.serial_number == row["serial_number"])):
            errors.append(f"Duplicate serial {row['serial_number']}")
            continue
        asset = Asset(
            asset_code=generate_asset_code(db),
            name=row["name"],
            model=row["model"],
            serial_number=row["serial_number"],
            category_id=int(row["category_id"]),
            vendor_id=int(row["vendor_id"]),
            location_id=int(row["location_id"]),
            specification=row.get("specification", ""),
        )
        db.add(asset)
        db.flush()
        asset.qr_path = save_qr(asset)
    db.commit()
    if errors:
        log_event(db, "asset", "bulk_upload_partial", current_user.full_name, file.filename, new_value="; ".join(errors))
        return redirect_with_flash("/assets", f"Bulk upload completed with issues: {'; '.join(errors[:3])}", "warning")
    return redirect_with_flash("/assets", "Bulk upload completed successfully.")

@router.get("/assets/{asset_id}/history", response_class=HTMLResponse)
@require_roles("super_admin", "hardware_admin", "hr_admin", "director", "auditor")
async def asset_history_page(request: Request, asset_id: int, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    asset = db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404)
    return render(request, "asset_history.html", {"asset": asset, "events": build_asset_history(db, asset)}, current_user)
