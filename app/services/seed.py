from datetime import date, timedelta
from sqlalchemy import func, select
from app.core.database import engine, Base, SessionLocal
from app.models.domain import User, Category, Vendor, Location, NumberingSetting, WorkflowSetting, PolicyVersion, Asset, Allocation, MaintenanceTicket, TravelRequest, ReturnRequest, AuditVerification, AuditLog
from app.core.security import hash_password
from app.core.templates import POLICY_META, POLICY_SECTIONS
from app.services.qr import save_qr
from app.services.pdf import create_signed_document_record
from app.services.audit import log_event

def seed_data():
    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        category_map = {}
        for name in ["Laptop", "Monitor", "Mobile", "Tablet", "Network Device"]:
            item = db.scalar(select(Category).where(Category.name == name))
            if not item:
                item = Category(name=name)
                db.add(item)
                db.flush()
            category_map[name] = item

        vendor_map = {}
        for name in ["Dell", "HP", "Apple", "Lenovo", "Samsung", "Cisco"]:
            item = db.scalar(select(Vendor).where(Vendor.name == name))
            if not item:
                item = Vendor(name=name)
                db.add(item)
                db.flush()
            vendor_map[name] = item

        location_map = {}
        for name in ["Head Office", "Lab", "Remote", "Innovation Wing", "Conference Room"]:
            item = db.scalar(select(Location).where(Location.name == name))
            if not item:
                item = Location(name=name)
                db.add(item)
                db.flush()
            location_map[name] = item

        if not db.get(NumberingSetting, 1):
            db.add(NumberingSetting(id=1))
            db.flush()

        if db.scalar(select(func.count(WorkflowSetting.id))) == 0:
            db.add_all(
                [
                    WorkflowSetting(category_name="Laptop", hr_approval_required=True, signing_required=True, director_approval_required=True, return_check_required=True),
                    WorkflowSetting(category_name="Monitor", hr_approval_required=True, signing_required=True, director_approval_required=False, return_check_required=True),
                    WorkflowSetting(category_name="Mobile", hr_approval_required=True, signing_required=True, director_approval_required=True, return_check_required=True),
                    WorkflowSetting(category_name="Tablet", hr_approval_required=True, signing_required=True, director_approval_required=False, return_check_required=True),
                    WorkflowSetting(category_name="Network Device", hr_approval_required=True, signing_required=False, director_approval_required=False, return_check_required=True),
                ]
            )
            db.flush()

        user_specs = [
            ("Super Admin", "superadmin@cdipd.local", "EMP-001", "super_admin"),
            ("HR Admin", "hr@cdipd.local", "EMP-002", "hr_admin"),
            ("Hardware Admin", "hardware@cdipd.local", "EMP-003", "hardware_admin"),
            ("Anjana Employee", "employee@cdipd.local", "EMP-004", "employee"),
            ("Director", "director@cdipd.local", "EMP-005", "director"),
            ("Auditor", "auditor@cdipd.local", "EMP-006", "auditor"),
            ("Rahul Menon", "rahul.menon@cdipd.local", "EMP-007", "employee"),
            ("Nithya Das", "nithya.das@cdipd.local", "EMP-008", "employee"),
        ]
        user_map = {}
        for full_name, email, employee_code, role in user_specs:
            user = db.scalar(select(User).where(User.email == email))
            if not user:
                user = User(full_name=full_name, email=email, employee_code=employee_code, role=role, password_hash=hash_password("password"))
                db.add(user)
                db.flush()
            user_map[email] = user

        policy = db.scalar(select(PolicyVersion).where(PolicyVersion.version == "v1.0"))
        if not policy:
            policy = PolicyVersion(
                title=POLICY_META["title"],
                version="v1.0",
                body="\n\n".join(
                    [section["title"] + "\n" + "\n".join(section.get("paragraphs", []) + section.get("bullets", [])) for section in POLICY_SECTIONS]
                ),
                published=True,
            )
            db.add(policy)
            db.flush()
        elif policy.body.strip() != "\n\n".join(
            [section["title"] + "\n" + "\n".join(section.get("paragraphs", []) + section.get("bullets", [])) for section in POLICY_SECTIONS]
        ):
            policy.title = POLICY_META["title"]
            policy.body = "\n\n".join(
                [section["title"] + "\n" + "\n".join(section.get("paragraphs", []) + section.get("bullets", [])) for section in POLICY_SECTIONS]
            )

        asset_specs = [
            ("AST-0001", "Dell Latitude Laptop", "Latitude 5440", "SN-DL-001", "Laptop", "Dell", "Head Office", "available", "16GB RAM, 512GB SSD, Windows 11 Pro", 90),
            ("AST-0002", "MacBook Pro", "M3 Pro 14", "SN-AP-014", "Laptop", "Apple", "Innovation Wing", "active", "18GB RAM, 1TB SSD, macOS", 180),
            ("AST-0003", "HP EliteDisplay", "E24 G5", "SN-HP-024", "Monitor", "HP", "Lab", "active", "24-inch IPS display", 240),
            ("AST-0004", "Samsung Galaxy Tab", "S9 FE", "SN-SG-101", "Tablet", "Samsung", "Remote", "under_maintenance", "Android tablet for field work", 150),
            ("AST-0005", "Cisco Meraki Appliance", "MX68", "SN-CS-301", "Network Device", "Cisco", "Conference Room", "available", "Security appliance for event network", 320),
        ]
        asset_map = {}
        for asset_code, name, model, serial, category_name, vendor_name, location_name, status, specification, age_days in asset_specs:
            asset = db.scalar(select(Asset).where(Asset.asset_code == asset_code))
            if not asset:
                asset = Asset(
                    asset_code=asset_code,
                    name=name,
                    model=model,
                    serial_number=serial,
                    category_id=category_map[category_name].id,
                    vendor_id=vendor_map[vendor_name].id,
                    location_id=location_map[location_name].id,
                    status=status,
                    specification=specification,
                    purchase_date=date.today() - timedelta(days=age_days),
                    warranty_until=date.today() + timedelta(days=365),
                )
                db.add(asset)
                db.flush()
                asset.qr_path = save_qr(asset)
            asset_map[asset_code] = asset

        if not db.scalar(select(Allocation).where(Allocation.asset_id == asset_map["AST-0001"].id, Allocation.employee_id == user_map["employee@cdipd.local"].id)):
            db.add(
                Allocation(
                    asset_id=asset_map["AST-0001"].id,
                    employee_id=user_map["employee@cdipd.local"].id,
                    policy_id=policy.id,
                    requested_by_id=user_map["hardware@cdipd.local"].id,
                    approved_by_id=user_map["hr@cdipd.local"].id,
                    status="pending_signature",
                    remarks="Primary laptop issued to Anjana; awaiting employee sign-off.",
                )
            )

        signed_allocation = db.scalar(select(Allocation).where(Allocation.asset_id == asset_map["AST-0002"].id))
        if not signed_allocation:
            signed_allocation = Allocation(
                asset_id=asset_map["AST-0002"].id,
                employee_id=user_map["rahul.menon@cdipd.local"].id,
                policy_id=policy.id,
                requested_by_id=user_map["hardware@cdipd.local"].id,
                approved_by_id=user_map["hr@cdipd.local"].id,
                status="signed",
                remarks="Travel laptop already acknowledged by employee.",
            )
            db.add(signed_allocation)
            db.flush()
            asset_map["AST-0002"].status = "active"
            create_signed_document_record(db, signed_allocation, "482901", "Rahul Menon")

        active_monitor_allocation = db.scalar(select(Allocation).where(Allocation.asset_id == asset_map["AST-0003"].id))
        if not active_monitor_allocation:
            active_monitor_allocation = Allocation(
                asset_id=asset_map["AST-0003"].id,
                employee_id=user_map["nithya.das@cdipd.local"].id,
                policy_id=policy.id,
                requested_by_id=user_map["hardware@cdipd.local"].id,
                approved_by_id=user_map["hr@cdipd.local"].id,
                status="signed",
                remarks="Secondary display deployed for design workstation.",
            )
            db.add(active_monitor_allocation)
            db.flush()
            asset_map["AST-0003"].status = "active"
            create_signed_document_record(db, active_monitor_allocation, "773214", "Nithya Das")

        for allocation in db.scalars(select(Allocation)).all():
            if allocation.declaration_text.strip() == "I acknowledge responsibility for this asset.":
                allocation.declaration_text = "I confirm that I have received the listed asset in good order from CDIPD, that I have read and understood the Asset Usage Policy, and that I agree to use the asset only for official purposes, protect it from loss or damage, report issues immediately, and return it when required."

        if not db.scalar(select(MaintenanceTicket).where(MaintenanceTicket.asset_id == asset_map["AST-0004"].id)):
            db.add(
                MaintenanceTicket(
                    asset_id=asset_map["AST-0004"].id,
                    raised_by_id=user_map["employee@cdipd.local"].id,
                    assigned_to_id=user_map["hardware@cdipd.local"].id,
                    issue_type="Battery performance",
                    description="Battery drains within two hours during field visits.",
                    status="in_progress",
                    resolution_notes="Spare battery ordered; evaluating replacement option.",
                )
            )

        if not db.scalar(select(TravelRequest).where(TravelRequest.asset_id == asset_map["AST-0002"].id)):
            db.add(
                TravelRequest(
                    asset_id=asset_map["AST-0002"].id,
                    employee_id=user_map["rahul.menon@cdipd.local"].id,
                    destination_country="Germany",
                    purpose="Research collaboration and product workshop",
                    departure_date=date.today() + timedelta(days=7),
                    return_date=date.today() + timedelta(days=20),
                    status="approved",
                    director_comment="Approved with mandatory return confirmation on re-entry.",
                )
            )

        if not db.scalar(select(ReturnRequest).where(ReturnRequest.asset_id == asset_map["AST-0003"].id)):
            db.add(
                ReturnRequest(
                    asset_id=asset_map["AST-0003"].id,
                    employee_id=user_map["nithya.das@cdipd.local"].id,
                    initiated_by_role="hr_admin",
                    reason="Workstation reassignment after team transfer.",
                    condition_notes="Display checked, adapter included.",
                    qr_verified=True,
                    status="verified",
                    liability_amount=0,
                    exit_clearance_status="completed",
                )
            )
            asset_map["AST-0003"].status = "available"

        if not db.scalar(select(AuditVerification).where(AuditVerification.asset_id == asset_map["AST-0002"].id)):
            db.add(
                AuditVerification(
                    asset_id=asset_map["AST-0002"].id,
                    verified_by_id=user_map["auditor@cdipd.local"].id,
                    result="matched",
                    notes="Verified during quarterly asset spot-check.",
                )
            )
        if not db.scalar(select(AuditVerification).where(AuditVerification.asset_id == asset_map["AST-0005"].id)):
            db.add(
                AuditVerification(
                    asset_id=asset_map["AST-0005"].id,
                    verified_by_id=user_map["auditor@cdipd.local"].id,
                    result="missing",
                    notes="Appliance temporarily moved for event setup; location update pending.",
                )
            )
        db.commit()
        if db.scalar(select(func.count(AuditLog.id))) == 0:
            log_event(db, "system", "seed_demo_data", "Seeder", "bootstrap", new_value="Demo data prepared")
    finally:
        db.close()
