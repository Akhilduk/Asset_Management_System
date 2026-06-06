from pathlib import Path
from fastapi import APIRouter, Depends, Request, HTTPException
from fastapi.responses import HTMLResponse, FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_user, require_roles
from app.core.templates import render
from app.core.config import STORAGE_DIR
from app.models.domain import SignedDocument, Allocation, AuditLog, User
from app.services.audit import log_event

router = APIRouter()

@router.get("/documents/{document_id}")
async def view_document(document_id: int, request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_user)):
    document = db.get(SignedDocument, document_id)
    if not document:
        raise HTTPException(status_code=404)
    if current_user.role == "employee" and document.allocation.employee_id != current_user.id:
        raise HTTPException(status_code=403)
    log_event(db, "document", "download", current_user.full_name, document.document_number, new_value=document.hash_sha256)
    return FileResponse(STORAGE_DIR / document.file_path, filename=Path(document.file_path).name)

@router.get("/documents", response_class=HTMLResponse)
@require_roles("employee", "auditor", "super_admin", "hr_admin", "hardware_admin", "director")
async def documents_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    query = select(SignedDocument).join(Allocation, SignedDocument.allocation_id == Allocation.id).order_by(SignedDocument.created_at.desc())
    if current_user.role == "employee":
        query = query.where(Allocation.employee_id == current_user.id)
    documents = db.scalars(query).all()
    return render(request, "documents.html", {"documents": documents}, current_user)

@router.get("/documents/{document_id}/view", response_class=HTMLResponse)
async def view_document_html(document_id: int, request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_user)):
    document = db.get(SignedDocument, document_id)
    if not document:
        raise HTTPException(status_code=404)
    if current_user.role == "employee" and document.allocation.employee_id != current_user.id:
        raise HTTPException(status_code=403)
    allocation = document.allocation
    compare_id = request.query_params.get("compare_id")
    related_documents = db.scalars(
        select(SignedDocument)
        .join(Allocation, SignedDocument.allocation_id == Allocation.id)
        .where(
            SignedDocument.id != document.id,
            (Allocation.employee_id == allocation.employee_id) | (Allocation.asset_id == allocation.asset_id),
        )
        .order_by(SignedDocument.created_at.desc())
        .limit(6)
    ).all()
    compare_document = next((item for item in related_documents if str(item.id) == compare_id), None)
    compare_allocation = compare_document.allocation if compare_document else None
    document_timeline = db.scalars(
        select(AuditLog)
        .where(
            (AuditLog.reference_id == str(allocation.id))
            | (AuditLog.reference_id == allocation.asset.asset_code)
            | (AuditLog.reference_id == document.document_number)
        )
        .order_by(AuditLog.created_at.asc())
    ).all()
    return render(
        request,
        "document_view.html",
        {
            "document": document,
            "allocation": allocation,
            "document_timeline": document_timeline,
            "related_documents": related_documents,
            "compare_document": compare_document,
            "compare_allocation": compare_allocation,
        },
        current_user,
    )
