from fastapi import APIRouter, Depends, Form, Request, HTTPException
from fastapi.responses import HTMLResponse, FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from typing import Optional

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.templates import render, redirect_with_flash, POLICY_META, POLICY_TERMS
from app.core.config import POLICY_SAMPLE_FILE
from app.models.domain import PolicyVersion, Allocation
from app.services.audit import log_event
from app.services.utils import get_published_policy, extract_policy_sections

router = APIRouter()

@router.get("/policies", response_class=HTMLResponse)
@require_roles("super_admin", "hr_admin")
async def policies_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    policies = db.scalars(select(PolicyVersion).order_by(PolicyVersion.created_at.desc())).all()
    return render(request, "policies.html", {"policies": policies, "active_policy": get_published_policy(db)}, current_user)

@router.post("/policies")
@require_roles("super_admin", "hr_admin")
async def create_policy(
    request: Request,
    title: str = Form(...),
    version: str = Form(...),
    body: str = Form(...),
    published: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if published:
        for item in db.scalars(select(PolicyVersion).where(PolicyVersion.published == True)).all():
            item.published = False
    policy = PolicyVersion(title=title, version=version, body=body, published=bool(published))
    db.add(policy)
    db.commit()
    log_event(db, "policy", "create", current_user.full_name, version, new_value=title)
    return redirect_with_flash("/policies", f"Policy version {version} saved.")

@router.post("/policies/{policy_id}/publish")
@require_roles("super_admin", "hr_admin")
async def publish_policy(request: Request, policy_id: int, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    policy = db.get(PolicyVersion, policy_id)
    if not policy:
        raise HTTPException(status_code=404)
    for item in db.scalars(select(PolicyVersion).where(PolicyVersion.published == True)).all():
        item.published = False
    policy.published = True
    db.commit()
    log_event(db, "policy", "publish", current_user.full_name, policy.version, new_value=policy.title)
    return redirect_with_flash("/policies", f"Policy version {policy.version} is now active.")

@router.post("/policies/{policy_id}/clone")
@require_roles("super_admin", "hr_admin")
async def clone_policy(request: Request, policy_id: int, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    policy = db.get(PolicyVersion, policy_id)
    if not policy:
        raise HTTPException(status_code=404)
    new_policy = PolicyVersion(title=policy.title, version=f"{policy.version}-draft", body=policy.body, published=False)
    db.add(new_policy)
    db.commit()
    log_event(db, "policy", "clone", current_user.full_name, policy.version, new_value=new_policy.version)
    return redirect_with_flash("/policies", f"Draft cloned from {policy.version}.")

@router.get("/policy/current")
async def current_policy_file():
    if not POLICY_SAMPLE_FILE.exists():
        raise HTTPException(status_code=404, detail="Policy PDF not available.")
    response = FileResponse(POLICY_SAMPLE_FILE, media_type="application/pdf")
    response.headers["Content-Disposition"] = f'inline; filename="{POLICY_SAMPLE_FILE.name}"'
    return response

@router.get("/policy/reader", response_class=HTMLResponse)
async def current_policy_reader(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    allocation_id = request.query_params.get("allocation_id")
    allocation = None
    if allocation_id and allocation_id.isdigit():
        candidate = db.get(Allocation, int(allocation_id))
        if candidate and (not user or user.role != "employee" or candidate.employee_id == user.id):
            allocation = candidate
    policy = allocation.policy if allocation and allocation.policy else get_published_policy(db)
    return render(
        request,
        "policy_reader.html",
        {
            "sections": extract_policy_sections(),
            "is_public_reader": user is None,
            "policy": policy,
            "allocation": allocation,
            "policy_meta": POLICY_META,
            "policy_terms": POLICY_TERMS,
        },
        user,
    )
