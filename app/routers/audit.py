from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.templates import render
from app.models.domain import AuditLog, SignedDocument

router = APIRouter()

@router.get("/audit", response_class=HTMLResponse)
@require_roles("super_admin", "auditor", "hardware_admin")
async def audit_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    logs = db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(250)).all()
    documents = db.scalars(select(SignedDocument).order_by(SignedDocument.created_at.desc())).all()
    return render(request, "audit.html", {"logs": logs, "documents": documents}, current_user)
