from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.models.domain import User, Allocation, MaintenanceTicket, TravelRequest, ReturnRequest, SignedDocument, Asset, AuditVerification, AuditLog, PolicyVersion

def build_role_dashboard(db: Session, user: User) -> dict:
    base = {
        "dashboard_role": user.role,
        "cards": [],
        "primary_rows": [],
        "secondary_rows": [],
        "documents": [],
        "recent_logs": db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(6)).all(),
    }

    if user.role == "employee":
        allocations = db.scalars(select(Allocation).where(Allocation.employee_id == user.id).order_by(Allocation.created_at.desc())).all()
        tickets = db.scalars(select(MaintenanceTicket).where(MaintenanceTicket.raised_by_id == user.id).order_by(MaintenanceTicket.created_at.desc())).all()
        travel_requests = db.scalars(select(TravelRequest).where(TravelRequest.employee_id == user.id).order_by(TravelRequest.created_at.desc())).all()
        returns = db.scalars(select(ReturnRequest).where(ReturnRequest.employee_id == user.id).order_by(ReturnRequest.created_at.desc())).all()
        documents = db.scalars(
            select(SignedDocument).join(Allocation, SignedDocument.allocation_id == Allocation.id).where(Allocation.employee_id == user.id).order_by(SignedDocument.created_at.desc())
        ).all()
        base["cards"] = [
            {"label": "My Assets", "value": sum(1 for item in allocations if item.status == "signed")},
            {"label": "Pending Sign", "value": sum(1 for item in allocations if item.status == "pending_signature")},
            {"label": "Tickets", "value": sum(1 for item in tickets if item.status != "closed")},
            {"label": "Travel", "value": len(travel_requests)},
            {"label": "Documents", "value": len(documents)},
        ]
        base["primary_rows"] = allocations[:6]
        base["secondary_rows"] = tickets[:6]
        base["documents"] = documents[:6]
        base["travel_requests"] = travel_requests[:6]
        base["return_requests"] = returns[:6]
        return base

    if user.role == "hardware_admin":
        assets = db.scalars(select(Asset).order_by(Asset.created_at.desc())).all()
        tickets = db.scalars(select(MaintenanceTicket).order_by(MaintenanceTicket.created_at.desc())).all()
        returns = db.scalars(select(ReturnRequest).order_by(ReturnRequest.created_at.desc())).all()
        verifications = db.scalars(select(AuditVerification).order_by(AuditVerification.created_at.desc())).all()
        base["cards"] = [
            {"label": "Available", "value": sum(1 for asset in assets if asset.status == "available")},
            {"label": "Allocated", "value": sum(1 for asset in assets if asset.status == "active")},
            {"label": "Under Repair", "value": sum(1 for asset in assets if asset.status == "under_maintenance")},
            {"label": "Open Tickets", "value": sum(1 for ticket in tickets if ticket.status != "closed")},
            {"label": "Pending Returns", "value": sum(1 for item in returns if item.exit_clearance_status != "completed")},
            {"label": "QR Mismatch", "value": sum(1 for item in verifications if item.result != "matched")},
        ]
        base["primary_rows"] = assets[:8]
        base["secondary_rows"] = tickets[:8]
        base["return_requests"] = returns[:6]
        return base

    if user.role == "hr_admin":
        allocations = db.scalars(select(Allocation).order_by(Allocation.created_at.desc())).all()
        returns = db.scalars(select(ReturnRequest).order_by(ReturnRequest.created_at.desc())).all()
        policies = db.scalars(select(PolicyVersion).order_by(PolicyVersion.created_at.desc())).all()
        base["cards"] = [
            {"label": "Pending Approval", "value": sum(1 for item in allocations if item.status in ["submitted", "sent_back"])},
            {"label": "Pending Sign", "value": sum(1 for item in allocations if item.status == "pending_signature")},
            {"label": "Published Policy", "value": sum(1 for item in policies if item.published)},
            {"label": "Exit Queue", "value": sum(1 for item in returns if item.exit_clearance_status == "pending")},
        ]
        base["primary_rows"] = [item for item in allocations if item.status in ["submitted", "sent_back"]][:8]
        base["secondary_rows"] = returns[:8]
        base["policies"] = policies[:6]
        return base

    if user.role == "director":
        travel_requests = db.scalars(select(TravelRequest).order_by(TravelRequest.created_at.desc())).all()
        assets = db.scalars(select(Asset)).all()
        tickets = db.scalars(select(MaintenanceTicket)).all()
        base["cards"] = [
            {"label": "Abroad Approvals", "value": sum(1 for item in travel_requests if item.status == "submitted")},
            {"label": "Active Abroad", "value": sum(1 for item in travel_requests if item.status == "approved")},
            {"label": "High Risk Assets", "value": sum(1 for asset in assets if asset.status in ["under_maintenance", "pending_allocation"])},
            {"label": "Open Repairs", "value": sum(1 for item in tickets if item.status != "closed")},
        ]
        base["primary_rows"] = travel_requests[:8]
        base["secondary_rows"] = [asset for asset in assets if asset.status in ["available", "under_maintenance"]][:8]
        return base

    if user.role == "auditor":
        allocations = db.scalars(select(Allocation).order_by(Allocation.created_at.desc())).all()
        documents = db.scalars(select(SignedDocument).order_by(SignedDocument.created_at.desc())).all()
        verifications = db.scalars(select(AuditVerification).order_by(AuditVerification.created_at.desc())).all()
        logs = db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(12)).all()
        base["cards"] = [
            {"label": "Unsigned", "value": sum(1 for item in allocations if item.status == "pending_signature")},
            {"label": "Signed Docs", "value": len(documents)},
            {"label": "QR Mismatch", "value": sum(1 for item in verifications if item.result != "matched")},
            {"label": "Audit Events", "value": db.scalar(select(func.count(AuditLog.id))) or 0},
        ]
        base["primary_rows"] = documents[:8]
        base["secondary_rows"] = verifications[:8]
        base["recent_logs"] = logs
        return base

    users_count = db.scalar(select(func.count(User.id))) or 0
    assets_count = db.scalar(select(func.count(Asset.id))) or 0
    published_policies = db.scalar(select(func.count(PolicyVersion.id)).where(PolicyVersion.published == True)) or 0
    audit_count = db.scalar(select(func.count(AuditLog.id))) or 0
    policies = db.scalars(select(PolicyVersion).order_by(PolicyVersion.created_at.desc())).all()
    base["cards"] = [
        {"label": "Users", "value": users_count},
        {"label": "Assets", "value": assets_count},
        {"label": "Policies", "value": published_policies},
        {"label": "Audit Events", "value": audit_count},
    ]
    base["primary_rows"] = db.scalars(select(User).order_by(User.full_name)).all()[:8]
    base["secondary_rows"] = policies[:8]
    return base

def build_asset_history(db: Session, asset: Asset) -> list[dict]:
    events = [
        {"when": asset.created_at, "title": "Asset registered", "detail": f"{asset.asset_code} created in {asset.location.name} with status {asset.status}."}
    ]
    allocations = db.scalars(select(Allocation).where(Allocation.asset_id == asset.id).order_by(Allocation.created_at.asc())).all()
    for item in allocations:
        events.append({"when": item.created_at, "title": f"Allocation {item.status}", "detail": f"{item.employee.full_name} | requested by {item.requested_by.full_name}"})
    tickets = db.scalars(select(MaintenanceTicket).where(MaintenanceTicket.asset_id == asset.id).order_by(MaintenanceTicket.created_at.asc())).all()
    for ticket in tickets:
        events.append({"when": ticket.created_at, "title": f"Maintenance #{ticket.id}", "detail": f"{ticket.issue_type} | {ticket.status}"})
    returns = db.scalars(select(ReturnRequest).where(ReturnRequest.asset_id == asset.id).order_by(ReturnRequest.created_at.asc())).all()
    for item in returns:
        events.append({"when": item.created_at, "title": "Return workflow", "detail": f"{item.employee.full_name} | {item.exit_clearance_status}"})
    verifications = db.scalars(select(AuditVerification).where(AuditVerification.asset_id == asset.id).order_by(AuditVerification.created_at.asc())).all()
    for item in verifications:
        events.append({"when": item.created_at, "title": "QR verification", "detail": f"{item.result} | {item.verified_by.full_name}"})
    events.sort(key=lambda item: item["when"], reverse=True)
    return events

def build_request_history(db: Session, user: User) -> list[dict]:
    rows: list[dict] = []
    for item in db.scalars(select(Allocation).where(Allocation.employee_id == user.id).order_by(Allocation.created_at.desc())).all():
        rows.append(
            {
                "type": "Allocation",
                "reference": item.asset.asset_code,
                "status": item.status,
                "remarks": item.remarks or "-",
                "created_at": item.created_at,
                "link": "/allocations",
            }
        )
    for item in db.scalars(select(MaintenanceTicket).where(MaintenanceTicket.raised_by_id == user.id).order_by(MaintenanceTicket.created_at.desc())).all():
        rows.append(
            {
                "type": "Maintenance",
                "reference": f"#{item.id} - {item.asset.asset_code}",
                "status": item.status,
                "remarks": item.issue_type,
                "created_at": item.created_at,
                "link": "/maintenance",
            }
        )
    for item in db.scalars(select(TravelRequest).where(TravelRequest.employee_id == user.id).order_by(TravelRequest.created_at.desc())).all():
        rows.append(
            {
                "type": "Travel",
                "reference": f"{item.asset.asset_code} - {item.destination_country}",
                "status": item.status,
                "remarks": item.purpose,
                "created_at": item.created_at,
                "link": "/travel",
            }
        )
    for item in db.scalars(select(ReturnRequest).where(ReturnRequest.employee_id == user.id).order_by(ReturnRequest.created_at.desc())).all():
        rows.append(
            {
                "type": "Return",
                "reference": item.asset.asset_code,
                "status": item.exit_clearance_status,
                "remarks": item.reason,
                "created_at": item.created_at,
                "link": "/returns",
            }
        )
    rows.sort(key=lambda item: item["created_at"], reverse=True)
    return rows

def build_management_summary(db: Session) -> dict:
    assets = db.scalars(select(Asset)).all()
    tickets = db.scalars(select(MaintenanceTicket)).all()
    travel_requests = db.scalars(select(TravelRequest)).all()
    returns = db.scalars(select(ReturnRequest)).all()
    return {
        "total_assets": len(assets),
        "utilization": sum(1 for asset in assets if asset.status == "active"),
        "idle_assets": [asset for asset in assets if asset.status == "available"],
        "repair_assets": [asset for asset in assets if asset.status == "under_maintenance"],
        "risk_assets": [asset for asset in assets if asset.status in ["under_maintenance", "pending_allocation", "liability_hold"]],
        "travel_requests": travel_requests,
        "returns": returns,
        "tickets": tickets,
    }

def dashboard_cards(db: Session, user: User) -> list[dict]:
    total_assets = db.scalar(select(func.count(Asset.id))) or 0
    open_tickets = db.scalar(select(func.count(MaintenanceTicket.id)).where(MaintenanceTicket.status != "closed")) or 0
    pending_allocations = db.scalar(select(func.count(Allocation.id)).where(Allocation.status.in_(["submitted", "sent_back", "pending_signature"]))) or 0
    pending_travel = db.scalar(select(func.count(TravelRequest.id)).where(TravelRequest.status == "submitted")) or 0
    return [
        {"label": "Total Assets", "value": total_assets},
        {"label": "Open Tickets", "value": open_tickets},
        {"label": "Pending Allocations", "value": pending_allocations},
        {"label": "Travel Requests", "value": pending_travel},
    ]
