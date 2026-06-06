from datetime import datetime
from fastapi import APIRouter, Depends, Form, Request, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from typing import Optional

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.templates import render, redirect_with_flash
from app.models.domain import WorkflowSetting
from app.services.audit import log_event
from app.services.utils import get_numbering_setting

router = APIRouter()

@router.get("/workflows", response_class=HTMLResponse)
@require_roles("super_admin")
async def workflows_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    workflows = db.scalars(select(WorkflowSetting).order_by(WorkflowSetting.category_name)).all()
    return render(request, "workflows.html", {"workflows": workflows}, current_user)

@router.post("/workflows/{workflow_id}")
@require_roles("super_admin")
async def update_workflow(
    request: Request,
    workflow_id: int,
    hr_approval_required: Optional[str] = Form(None),
    signing_required: Optional[str] = Form(None),
    director_approval_required: Optional[str] = Form(None),
    return_check_required: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    workflow = db.get(WorkflowSetting, workflow_id)
    if not workflow:
        raise HTTPException(status_code=404)
    workflow.hr_approval_required = bool(hr_approval_required)
    workflow.signing_required = bool(signing_required)
    workflow.director_approval_required = bool(director_approval_required)
    workflow.return_check_required = bool(return_check_required)
    workflow.updated_at = datetime.utcnow()
    db.commit()
    log_event(db, "workflow", "update", current_user.full_name, workflow.category_name, new_value="rules_updated")
    return redirect_with_flash("/workflows", f"Workflow updated for {workflow.category_name}.")

@router.get("/numbering", response_class=HTMLResponse)
@require_roles("super_admin")
async def numbering_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    return render(request, "numbering.html", {"setting": get_numbering_setting(db)}, current_user)

@router.post("/numbering")
@require_roles("super_admin")
async def update_numbering(
    request: Request,
    asset_prefix: str = Form(...),
    document_prefix: str = Form(...),
    ticket_prefix: str = Form(...),
    return_prefix: str = Form(...),
    policy_prefix: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    setting = get_numbering_setting(db)
    setting.asset_prefix = asset_prefix.strip().upper()
    setting.document_prefix = document_prefix.strip().upper()
    setting.ticket_prefix = ticket_prefix.strip().upper()
    setting.return_prefix = return_prefix.strip().upper()
    setting.policy_prefix = policy_prefix.strip().upper()
    setting.updated_at = datetime.utcnow()
    db.commit()
    log_event(db, "numbering", "update", current_user.full_name, "settings", new_value=document_prefix)
    return redirect_with_flash("/numbering", "Numbering settings updated.")
