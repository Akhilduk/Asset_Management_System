from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.core.config import BASE_DIR, STORAGE_DIR
from app.services.seed import seed_data
from app.routers import (
    auth,
    dashboard,
    users,
    masters,
    policies,
    settings,
    assets,
    allocations,
    documents,
    maintenance,
    travel,
    returns,
    scanner,
    reports,
    audit,
)

app = FastAPI(title="CDIPD Asset Management System")

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
app.mount("/storage", StaticFiles(directory=str(STORAGE_DIR)), name="storage")

app.include_router(auth.router)
app.include_router(dashboard.router)
app.include_router(users.router)
app.include_router(masters.router)
app.include_router(policies.router)
app.include_router(settings.router)
app.include_router(assets.router)
app.include_router(allocations.router)
app.include_router(documents.router)
app.include_router(maintenance.router)
app.include_router(travel.router)
app.include_router(returns.router)
app.include_router(scanner.router)
app.include_router(reports.router)
app.include_router(audit.router)

seed_data()
