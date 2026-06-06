from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_user
from app.core.templates import render
from app.models.domain import User
from app.services.dashboard import build_role_dashboard

router = APIRouter()

@router.get("/", response_class=HTMLResponse)
async def home(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user:
        return RedirectResponse("/dashboard", status_code=303)
    return render(
        request,
        "home.html",
        {
            "hero_stats": [
                {"value": "Assets", "label": "Inventory"},
                {"value": "Policy", "label": "Signing"},
                {"value": "Audit", "label": "Tracking"},
            ],
            "banner_url": "/static/banner.jpeg",
        },
    )

@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_user)):
    dashboard_context = build_role_dashboard(db, current_user)
    return render(
        request,
        "dashboard.html",
        dashboard_context,
        current_user,
    )
