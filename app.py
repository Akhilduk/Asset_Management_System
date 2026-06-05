from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import secrets
from datetime import date, datetime, timedelta
from functools import wraps
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable, Optional

import qrcode
from pypdf import PdfReader
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeSerializer
from passlib.context import CryptContext
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    func,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STORAGE_DIR = BASE_DIR / "storage"
QR_DIR = STORAGE_DIR / "qr"
PDF_DIR = STORAGE_DIR / "pdf"
POLICY_DIR = STORAGE_DIR / "policy"
DB_PATH = DATA_DIR / "asset_management.db"
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DB_PATH}")
SECRET_KEY = os.getenv("SECRET_KEY", "local-demo-secret")
DEMO_OTP_MODE = os.getenv("DEMO_OTP_MODE", "true").lower() == "true"
POLICY_SAMPLE_FILE = POLICY_DIR / "CDIPD_HR_Asset_Usage_Policy_Ver_1_0.pdf"
FLASH_COOKIE = "flash_message"
OTP_RESEND_COOLDOWN_SECONDS = 60

for directory in [DATA_DIR, STORAGE_DIR, QR_DIR, PDF_DIR, POLICY_DIR]:
    directory.mkdir(parents=True, exist_ok=True)

def build_engine():
    database_url = DATABASE_URL.strip()
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql+psycopg://", 1)
    elif database_url.startswith("postgresql://") and "+psycopg" not in database_url:
        database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)

    engine_kwargs = {"future": True, "pool_pre_ping": True}
    if database_url.startswith("sqlite"):
        engine_kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(database_url, **engine_kwargs)


engine = build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
serializer = URLSafeSerializer(SECRET_KEY, salt="asset-management")

app = FastAPI(title="CDIPD Asset Management System")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
app.mount("/storage", StaticFiles(directory=str(STORAGE_DIR)), name="storage")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    full_name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(120), unique=True)
    employee_code: Mapped[str] = mapped_column(String(40), unique=True)
    role: Mapped[str] = mapped_column(String(40))
    department: Mapped[str] = mapped_column(String(80), default="CDIPD")
    password_hash: Mapped[str] = mapped_column(String(255))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)


class Vendor(Base):
    __tablename__ = "vendors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)


class Location(Base):
    __tablename__ = "locations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)


class PolicyVersion(Base):
    __tablename__ = "policies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(160))
    version: Mapped[str] = mapped_column(String(30))
    body: Mapped[str] = mapped_column(Text)
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Asset(Base):
    __tablename__ = "assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    model: Mapped[str] = mapped_column(String(120))
    serial_number: Mapped[str] = mapped_column(String(120), unique=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"))
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    status: Mapped[str] = mapped_column(String(40), default="available")
    specification: Mapped[str] = mapped_column(Text, default="")
    purchase_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    warranty_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    qr_path: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    category: Mapped[Category] = relationship()
    vendor: Mapped[Vendor] = relationship()
    location: Mapped[Location] = relationship()


class Allocation(Base):
    __tablename__ = "allocations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    employee_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    policy_id: Mapped[Optional[int]] = mapped_column(ForeignKey("policies.id"), nullable=True)
    requested_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approved_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="submitted")
    remarks: Mapped[str] = mapped_column(Text, default="")
    declaration_text: Mapped[str] = mapped_column(
        Text,
        default="I confirm that I have received the listed asset in good order from CDIPD, that I have read and understood the Asset Usage Policy, and that I agree to use the asset only for official purposes, protect it from loss or damage, report issues immediately, and return it when required.",
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    asset: Mapped[Asset] = relationship(foreign_keys=[asset_id])
    employee: Mapped[User] = relationship(foreign_keys=[employee_id])
    requested_by: Mapped[User] = relationship(foreign_keys=[requested_by_id])
    approved_by: Mapped[Optional[User]] = relationship(foreign_keys=[approved_by_id])
    policy: Mapped[Optional[PolicyVersion]] = relationship()


class OTPChallenge(Base):
    __tablename__ = "otp_challenges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    allocation_id: Mapped[int] = mapped_column(ForeignKey("allocations.id"))
    otp_code: Mapped[str] = mapped_column(String(12))
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    consumed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SignedDocument(Base):
    __tablename__ = "signed_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    allocation_id: Mapped[int] = mapped_column(ForeignKey("allocations.id"))
    document_number: Mapped[str] = mapped_column(String(50), unique=True)
    file_path: Mapped[str] = mapped_column(String(255))
    hash_sha256: Mapped[str] = mapped_column(String(64))
    evidence: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    allocation: Mapped[Allocation] = relationship()


class MaintenanceTicket(Base):
    __tablename__ = "maintenance_tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    raised_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    assigned_to_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    issue_type: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="open")
    resolution_notes: Mapped[str] = mapped_column(Text, default="")
    replacement_asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("assets.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    asset: Mapped[Asset] = relationship(foreign_keys=[asset_id])
    raised_by: Mapped[User] = relationship(foreign_keys=[raised_by_id])
    assigned_to: Mapped[Optional[User]] = relationship(foreign_keys=[assigned_to_id])
    replacement_asset: Mapped[Optional[Asset]] = relationship(foreign_keys=[replacement_asset_id])


class TravelRequest(Base):
    __tablename__ = "travel_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    employee_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    destination_country: Mapped[str] = mapped_column(String(80))
    purpose: Mapped[str] = mapped_column(Text)
    departure_date: Mapped[date] = mapped_column(Date)
    return_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(40), default="submitted")
    director_comment: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    asset: Mapped[Asset] = relationship()
    employee: Mapped[User] = relationship()


class ReturnRequest(Base):
    __tablename__ = "return_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    employee_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    initiated_by_role: Mapped[str] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(Text)
    condition_notes: Mapped[str] = mapped_column(Text, default="")
    qr_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(40), default="initiated")
    liability_amount: Mapped[int] = mapped_column(Integer, default=0)
    exit_clearance_status: Mapped[str] = mapped_column(String(40), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    asset: Mapped[Asset] = relationship()
    employee: Mapped[User] = relationship()


class AuditVerification(Base):
    __tablename__ = "audit_verifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    verified_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    result: Mapped[str] = mapped_column(String(40))
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    asset: Mapped[Asset] = relationship()
    verified_by: Mapped[User] = relationship()


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    module: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(120))
    actor_name: Mapped[str] = mapped_column(String(120))
    reference_id: Mapped[str] = mapped_column(String(80))
    old_value: Mapped[str] = mapped_column(Text, default="")
    new_value: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class WorkflowSetting(Base):
    __tablename__ = "workflow_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    category_name: Mapped[str] = mapped_column(String(80), unique=True)
    hr_approval_required: Mapped[bool] = mapped_column(Boolean, default=True)
    signing_required: Mapped[bool] = mapped_column(Boolean, default=True)
    director_approval_required: Mapped[bool] = mapped_column(Boolean, default=False)
    return_check_required: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class NumberingSetting(Base):
    __tablename__ = "numbering_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_prefix: Mapped[str] = mapped_column(String(20), default="AST")
    document_prefix: Mapped[str] = mapped_column(String(30), default="CDIPD-SIGN")
    ticket_prefix: Mapped[str] = mapped_column(String(20), default="TKT")
    return_prefix: Mapped[str] = mapped_column(String(20), default="RET")
    policy_prefix: Mapped[str] = mapped_column(String(20), default="POL")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


ROLE_MENUS = {
    "super_admin": ["dashboard", "users", "masters", "policies", "reports", "audit"],
    "hardware_admin": ["dashboard", "assets", "allocations", "maintenance", "returns", "scanner", "reports"],
    "hr_admin": ["dashboard", "approvals", "policies", "returns", "reports"],
    "employee": ["dashboard", "my_assets", "my_signing", "maintenance", "travel", "returns"],
    "director": ["dashboard", "travel", "reports"],
    "auditor": ["dashboard", "audit", "reports", "documents"],
}

NAV_ITEMS = {
    "super_admin": [
        {"label": "Dashboard", "path": "/dashboard"},
        {"label": "Users", "path": "/users"},
        {"label": "Masters", "path": "/masters"},
        {"label": "Policies", "path": "/policies"},
        {"label": "Workflows", "path": "/workflows"},
        {"label": "Numbering", "path": "/numbering"},
        {"label": "Reports", "path": "/reports"},
        {"label": "Audit", "path": "/audit"},
    ],
    "hardware_admin": [
        {"label": "Dashboard", "path": "/dashboard"},
        {"label": "Assets", "path": "/assets"},
        {"label": "Allocations", "path": "/allocations"},
        {"label": "Maintenance", "path": "/maintenance"},
        {"label": "Returns", "path": "/returns"},
        {"label": "Scanner", "path": "/scanner"},
        {"label": "Reports", "path": "/reports"},
    ],
    "hr_admin": [
        {"label": "Dashboard", "path": "/dashboard"},
        {"label": "Allocations", "path": "/allocations"},
        {"label": "Policies", "path": "/policies"},
        {"label": "Returns", "path": "/returns"},
        {"label": "Reports", "path": "/reports"},
    ],
    "employee": [
        {"label": "Dashboard", "path": "/dashboard"},
        {"label": "Allocations", "path": "/allocations"},
        {"label": "Maintenance", "path": "/maintenance"},
        {"label": "Travel", "path": "/travel"},
        {"label": "Returns", "path": "/returns"},
        {"label": "Requests", "path": "/requests"},
        {"label": "Documents", "path": "/documents"},
    ],
    "director": [
        {"label": "Dashboard", "path": "/dashboard"},
        {"label": "Travel", "path": "/travel"},
        {"label": "Management", "path": "/management/reports"},
    ],
    "auditor": [
        {"label": "Dashboard", "path": "/dashboard"},
        {"label": "Documents", "path": "/documents"},
        {"label": "Reports", "path": "/reports"},
        {"label": "Audit", "path": "/audit"},
    ],
}

POLICY_META = {
    "title": "Employee Asset Usage Policy",
    "format_id": "CDIPD_HR_03_Asset_Usage_Policy",
    "document_code": "CDIPD_HR_03",
    "version": "1.0",
    "release_date": "10.02.2026",
    "org_name": "KERALA UNIVERSITY OF DIGITAL SCIENCES, INNOVATION AND TECHNOLOGY (DIGITAL UNIVERSITY KERALA)",
    "unit_name": "CENTRE FOR DIGITAL INNOVATION AND PRODUCT DEVELOPMENT (CDIPD)",
    "unit_note": "A CMMI Level 3 Certified Independent Centre of Excellence",
    "disclaimer": "This document contains confidential information and is intended for CDIPD use only. If you are not the intended recipient, disclosing, copying, distributing, or taking any action in reliance on the contents of this information is strictly prohibited.",
}

POLICY_SECTIONS = [
    {
        "title": "1. Purpose",
        "paragraphs": [
            "This policy describes the controls necessary to minimise information security risks and prevent damage to IT assets, including laptops, desktops, mobile devices, and any other assets issued to CDIPD employees."
        ],
    },
    {
        "title": "2. Applicability",
        "paragraphs": [
            "This policy applies to all employees, including those on contract, trainees, employees on probation, and consultants, who hold roles within CDIPD."
        ],
    },
    {
        "title": "3. Definition of IT Assets",
        "bullets": [
            "Laptops, desktops, tablets",
            "Mobile phones, data cards",
            "Monitors, peripherals, and accessories",
            "Licensed software and applications",
            "Network access credentials",
        ],
    },
    {
        "title": "4. Procedure",
        "bullets": [
            "Assets shall remain the property of CDIPD, DUK at all times. Employees shall not have any right or interest in the assets beyond their authorised use.",
            "Employees are required to comply with the terms and conditions of asset usage as set out in this policy and in their respective employment agreements.",
            "An employee using CDIPD-provided assets is responsible for the security of those assets at all times, whether the asset is used in the office, at the employee's residence, or at any other location such as a hotel, conference room, or while travelling.",
            "Employees must ensure that assets are used exclusively for official purposes in the rightful discharge of their duties.",
            "CDIPD shall bear the cost of asset maintenance and repairs arising from normal wear and tear.",
            "Damage caused by negligence, misuse, or abuse shall be recovered from the employee.",
            "Loss of an asset due to employee negligence may result in recovery of asset cost and further penalties for the loss of sensitive information.",
            "Upon resignation or termination, the employee must return all assets in good condition. Failure to do so will result in withholding of full and final settlement and exit clearance.",
            "If an employee absconds with CDIPD assets, disciplinary proceedings may include filing a complaint with the Cyber Police.",
        ],
    },
    {
        "title": "5. Security Controls for Laptop, Desktop, Mobile, Tab, and Other Devices",
        "bullets": [
            "All laptops, desktops, mobile devices, and tablets must be protected by a username and password at all times.",
            "Employees must never leave a device unattended when using it outside the office, for example at airports, railway stations, or restaurants.",
            "When not in use, assets must be stored securely and kept out of sight, preferably locked in a sturdy cupboard or filing cabinet.",
            "Assets must never be left visibly unattended in a vehicle.",
            "Assets must be transported and stored in a padded computer bag or strong briefcase.",
            "Employees must not take any asset to an external agency or vendor for repair.",
        ],
    },
    {
        "title": "6. Data Security Controls for Laptop and Desktop",
        "bullets": [
            "You are personally accountable for all network and system access conducted under your user ID.",
            "CDIPD laptops and desktops are provided exclusively for official use by authorised employees.",
            "Never leave your laptop or desktop unattended while logged on.",
            "Employees must not install any unauthorised accessories or software that could compromise the device.",
        ],
    },
    {
        "title": "7. Asset Tracking and Verification",
        "bullets": [
            "All IT assets are recorded in a centralised Asset Tracker maintained by CDIPD and DUK.",
            "Asset Registers and Issue/Return Registers are maintained to record issuance and return.",
            "Employees are responsible for ensuring that their asset details are accurate, complete, and periodically verified.",
            "Asset verification is conducted as part of planned internal audits, inspections, and compliance activities.",
            "Deviations or instances of non-compliance are tracked and addressed through defined corrective actions.",
        ],
    },
    {
        "title": "8. Asset Return and Exit Management",
        "bullets": [
            "All assigned IT assets must be returned upon employee exit, role change, or project reallocation.",
            "Asset clearance and no-dues clearance are mandatory components of the formal exit management process.",
            "Returned assets are inspected and verified for condition and completeness by the CDIPD IT System Support team or Administration.",
        ],
    },
    {
        "title": "9. Non-Compliance and Corrective Action",
        "bullets": [
            "Non-compliance with this policy shall be treated as a process deviation.",
            "Corrective and preventive actions may be initiated in accordance with organisational guidelines.",
            "Violations of this policy may result in disciplinary action or recovery of the cost of the affected asset.",
        ],
    },
    {
        "title": "10. Asset Agreement",
        "bullets": [
            "All employees must sign the Asset Agreement Form at the time of receiving IT assets or any other assets issued by CDIPD.",
            "The Asset Agreement serves as formal confirmation of asset receipt, ownership, responsibility, and usage obligations as defined in this policy.",
            "No IT asset shall be issued to an employee without a duly signed Asset Agreement.",
            "Signed agreements shall be maintained as official records by the IT System Administrator and referenced during internal audits, CMMI assessments, and compliance reviews.",
            "Any additional assets issued subsequently shall be recorded in the agreement as and when necessary.",
        ],
    },
    {
        "title": "11. Policy Review and Validity",
        "bullets": [
            "This policy is reviewed periodically to ensure its continued suitability and effectiveness.",
            "The interpretation of Management shall be final in respect of these rules.",
            "The IT System Administration department of CDIPD reserves the right to change, alter, modify, or amend this policy at the discretion of Management.",
        ],
    },
    {
        "title": "Annexure A - Employee Acknowledgement",
        "paragraphs": [
            "I have read and understood the information contained in the Asset Usage Policy, and I hereby agree to abide by the same.",
            "Employee Name: ____________________  Employee No.: ____________________",
            "Signature: ____________________  Date: ____________________",
        ],
    },
    {
        "title": "Annexure B - CDIPD Asset Agreement",
        "paragraphs": [
            "I confirm that I have received the listed assets in good order from CDIPD and that I am responsible for all assets issued to me.",
            "Asset fields: Asset Type, Make and Model, Asset ID, Serial No., Location and Room No.",
            "Accessory fields: Charger / Power Supply and Others.",
        ],
        "bullets": [
            "The laptop, desktop, tablet, and mobile device shall remain the property of CDIPD at all times.",
            "The physical security and data security of CDIPD-provided IT assets is the personal responsibility of the employee.",
            "Keep your laptop, tablet, or mobile device in your possession and within sight at all times.",
            "Any loss, damage, theft, or malfunction must be reported immediately to the CDIPD IT System Administrator.",
            "Employees must not take any asset to an external agency or vendor for repair at any time.",
            "Employees are responsible for maintaining backup files as a precaution against data loss.",
            "Employees travelling outside India with a CDIPD laptop for a short-term period must obtain prior approval from the Director and notify the IT System Administrator and HR department.",
            "Upon returning the device, the employee must have it inspected and certified as functional by the CDIPD IT Department.",
            "Loss or damage due to negligence may result in recovery of cost or deduction from salary.",
            "Upon resignation or termination, the employee must return all assets in good condition.",
        ],
    },
]

POLICY_TERMS = [
    "Assets remain the property of CDIPD and are issued only for authorised official use.",
    "The employee is responsible for physical security and data security of issued assets.",
    "Assets must be used exclusively for official purposes in the discharge of duties.",
    "Employees must not lend assets or allow unauthorised users to use them.",
    "Devices must be protected with a username and password at all times.",
    "Assets must never be left visibly unattended in public places or vehicles.",
    "No asset may be taken to an external vendor for repair.",
    "Loss, theft, damage, or malfunction must be reported immediately.",
    "Damage caused by negligence or misuse may be recovered from the employee.",
    "All assigned assets must be returned on exit, role change, or project reallocation.",
    "No IT asset shall be issued without a duly signed Asset Agreement.",
    "Signed agreements are official records for audits, CMMI assessments, and compliance reviews.",
]


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return pwd_context.verify(password, password_hash)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def log_event(db: Session, module: str, action: str, actor_name: str, reference_id: str, old_value: str = "", new_value: str = ""):
    db.add(
        AuditLog(
            module=module,
            action=action,
            actor_name=actor_name,
            reference_id=reference_id,
            old_value=old_value,
            new_value=new_value,
        )
    )
    db.commit()


def get_current_user(request: Request, db: Session) -> Optional[User]:
    raw = request.cookies.get("session")
    if not raw:
        return None
    try:
        data = serializer.loads(raw)
    except BadSignature:
        return None
    return db.get(User, data.get("user_id"))


def require_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401)
    return user


def require_roles(*roles: str):
    def decorator(func: Callable):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            request: Request = kwargs["request"]
            db: Session = kwargs["db"]
            user = get_current_user(request, db)
            if not user:
                return RedirectResponse("/login", status_code=303)
            if user.role not in roles:
                raise HTTPException(status_code=403)
            return await func(*args, **kwargs)

        return wrapper

    return decorator


def render(request: Request, template: str, context: dict, user: Optional[User] = None):
    flash = None
    raw_flash = request.cookies.get(FLASH_COOKIE)
    if raw_flash:
        try:
            flash = serializer.loads(raw_flash)
        except BadSignature:
            flash = None
    response = templates.TemplateResponse(
        template,
        {
            "request": request,
            "current_user": user,
            "menus": ROLE_MENUS.get(user.role, []) if user else [],
            "nav_items": NAV_ITEMS.get(user.role, []) if user else [],
            "active_path": request.url.path,
            "theme_settings_enabled": True,
            "flash": flash,
            "policy_sample_available": POLICY_SAMPLE_FILE.exists(),
            "policy_sample_url": "/policy/current",
            "policy_reader_url": "/policy/reader",
            "brand": {
                "app_name": "CDIPD Asset Management System",
                "org_name": "Centre for Digital Innovation and Product Development",
                "cmmi_logo": "/static/cdipd-cmmi-logo.png",
                "duk_logo": "/static/duk_logo_white.png",
            },
            **context,
        },
    )
    if raw_flash:
        response.delete_cookie(FLASH_COOKIE)
    return response


def redirect_with_flash(url: str, message: str, level: str = "success"):
    response = RedirectResponse(url, status_code=303)
    response.set_cookie(FLASH_COOKIE, serializer.dumps({"message": message, "level": level}), httponly=True, samesite="lax")
    return response


def generate_asset_code(db: Session) -> str:
    count = db.scalar(select(func.count(Asset.id))) or 0
    setting = db.get(NumberingSetting, 1)
    prefix = setting.asset_prefix if setting else "AST"
    return f"{prefix}-{count + 1:04d}"


def generate_document_number(db: Session) -> str:
    count = db.scalar(select(func.count(SignedDocument.id))) or 0
    setting = db.get(NumberingSetting, 1)
    prefix = setting.document_prefix if setting else "CDIPD-SIGN"
    return f"{prefix}-{count + 1:05d}"


def build_nav_items(user: Optional[User]) -> list[dict]:
    if not user:
        return []
    return NAV_ITEMS.get(user.role, [])


def get_published_policy(db: Session) -> Optional[PolicyVersion]:
    return db.scalar(select(PolicyVersion).where(PolicyVersion.published == True).order_by(PolicyVersion.created_at.desc()))


def get_numbering_setting(db: Session) -> NumberingSetting:
    setting = db.get(NumberingSetting, 1)
    if not setting:
        setting = NumberingSetting(id=1)
        db.add(setting)
        db.commit()
        db.refresh(setting)
    return setting


def build_policy_status(policy: PolicyVersion) -> str:
    return "published" if policy.published else "draft"


def get_current_holder(asset: Asset, db: Session) -> str:
    allocation = db.scalar(
        select(Allocation)
        .where(Allocation.asset_id == asset.id, Allocation.status.in_(["pending_signature", "signed"]))
        .order_by(Allocation.updated_at.desc(), Allocation.created_at.desc())
    )
    return allocation.employee.full_name if allocation else "-"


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


@lru_cache(maxsize=1)
def extract_policy_sections() -> list[dict]:
    if POLICY_SECTIONS:
        return POLICY_SECTIONS
    if not POLICY_SAMPLE_FILE.exists():
        return []
    reader = PdfReader(str(POLICY_SAMPLE_FILE))
    text_chunks = []
    for page in reader.pages:
        page_text = page.extract_text() or ""
        if page_text.strip():
            text_chunks.append(page_text)
    full_text = "\n".join(text_chunks)
    lines = [re.sub(r"\s+", " ", line).strip() for line in full_text.splitlines()]
    lines = [line for line in lines if line]
    sections: list[dict] = []
    current_title = "Overview"
    current_lines: list[str] = []
    heading_pattern = re.compile(r"^(\d+(\.\d+)*)[\)\.]?\s+.+")
    uppercase_pattern = re.compile(r"^[A-Z][A-Z0-9 ,/&\-\(\)]+$")
    for line in lines:
        if heading_pattern.match(line) or (uppercase_pattern.match(line) and len(line.split()) <= 10):
            if current_lines:
                sections.append({"title": current_title, "paragraphs": current_lines[:12]})
            current_title = line
            current_lines = []
        else:
            current_lines.append(line)
    if current_lines:
        sections.append({"title": current_title, "paragraphs": current_lines[:12]})
    return sections[:16]


def save_qr(asset: Asset) -> str:
    payload = f"asset:{asset.asset_code}"
    image = qrcode.make(payload)
    filename = f"{asset.asset_code}.png"
    path = QR_DIR / filename
    image.save(path)
    return f"qr/{filename}"


def generate_signed_pdf(allocation: Allocation, document_number: str, otp_code: str) -> tuple[str, str]:
    filename = f"{document_number}.pdf"
    path = PDF_DIR / filename
    pdf = canvas.Canvas(str(path), pagesize=A4)
    width, height = A4
    y = height - 56
    now_label = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")

    pdf.setFillColorRGB(0.08, 0.23, 0.32)
    pdf.roundRect(36, height - 110, width - 72, 56, 14, fill=1, stroke=0)
    pdf.setFillColorRGB(1, 1, 1)
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(52, height - 80, "CDIPD Employee Asset Agreement")
    pdf.setFont("Helvetica", 10)
    pdf.drawString(52, height - 96, f"Document {document_number} | Generated {now_label}")

    y = height - 136
    pdf.setFillColorRGB(0.12, 0.2, 0.28)
    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(44, y, "Employee")
    pdf.drawString(300, y, "Issued Asset")
    y -= 16
    pdf.setFont("Helvetica", 10)
    pdf.drawString(44, y, f"{allocation.employee.full_name} ({allocation.employee.employee_code})")
    pdf.drawString(300, y, f"{allocation.asset.asset_code} - {allocation.asset.name}")
    y -= 14
    pdf.drawString(44, y, allocation.employee.email)
    pdf.drawString(300, y, f"{allocation.asset.model} | {allocation.asset.serial_number}")
    y -= 14
    pdf.drawString(44, y, f"Department: {allocation.employee.department}")
    pdf.drawString(300, y, f"Location: {allocation.asset.location.name}")

    y -= 28
    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(44, y, "Policy and Declaration")
    y -= 16
    pdf.setFont("Helvetica", 10)
    policy_label = f"{allocation.policy.title if allocation.policy else 'Policy'} | Version {allocation.policy.version if allocation.policy else 'N/A'}"
    pdf.drawString(44, y, policy_label[:110])
    y -= 16
    for line in re.findall(r".{1,105}(?:\s|$)", allocation.declaration_text.strip()):
        if not line.strip():
            continue
        pdf.drawString(44, y, line.strip())
        y -= 14

    y -= 10
    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(44, y, "Terms")
    y -= 16
    pdf.setFont("Helvetica", 9)
    for idx, term in enumerate(POLICY_TERMS[:8], start=1):
        for line in re.findall(r".{1,112}(?:\s|$)", f"{idx}. {term}"):
            if not line.strip():
                continue
            pdf.drawString(44, y, line.strip())
            y -= 12
            if y < 120:
                pdf.showPage()
                y = height - 56
                pdf.setFont("Helvetica", 9)

    y -= 8
    pdf.setFillColorRGB(0.91, 0.96, 0.95)
    pdf.roundRect(36, max(44, y - 54), width - 72, 54, 12, fill=1, stroke=0)
    pdf.setFillColorRGB(0.12, 0.2, 0.28)
    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(48, max(60, y - 18), "Digital Evidence")
    pdf.setFont("Helvetica", 9)
    pdf.drawString(48, max(48, y - 32), f"OTP verified in demo mode: {DEMO_OTP_MODE} | OTP: {otp_code}")
    pdf.drawString(48, max(36, y - 44), f"Approved by: {allocation.approved_by.full_name if allocation.approved_by else 'Pending'}")
    pdf.save()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return f"pdf/{filename}", digest


def create_signed_document_record(db: Session, allocation: Allocation, otp_code: str, actor_name: str) -> SignedDocument:
    document_number = generate_document_number(db)
    file_path, digest = generate_signed_pdf(allocation, document_number, otp_code)
    document = SignedDocument(
        allocation_id=allocation.id,
        document_number=document_number,
        file_path=file_path,
        hash_sha256=digest,
        evidence=f"OTP validated by {actor_name} in demo mode.",
    )
    db.add(document)
    db.flush()
    return document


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


def build_otp_state(db: Session, allocations: list[Allocation]) -> dict[int, dict]:
    state = {}
    for item in allocations:
        challenge = db.scalar(
            select(OTPChallenge)
            .where(OTPChallenge.allocation_id == item.id, OTPChallenge.consumed == False)
            .order_by(OTPChallenge.created_at.desc())
        )
        if challenge and challenge.expires_at >= datetime.utcnow():
            resend_at = challenge.created_at + timedelta(seconds=OTP_RESEND_COOLDOWN_SECONDS)
            state[item.id] = {
                "expires_at": challenge.expires_at.strftime("%Y-%m-%d %H:%M UTC"),
                "otp_code": challenge.otp_code if DEMO_OTP_MODE else None,
                "resend_available_at": resend_at.isoformat(),
                "cooldown_remaining": max(0, int((resend_at - datetime.utcnow()).total_seconds())),
            }
    return state


def parse_change_payload(value: str) -> dict:
    if not value:
        return {}
    parsed = {}
    for part in value.split(";"):
        if "=" in part:
            key, raw = part.split("=", 1)
            parsed[key.strip()] = raw.strip()
    return parsed


@app.get("/", response_class=HTMLResponse)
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


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user:
        return RedirectResponse("/dashboard", status_code=303)
    return render(request, "login.html", {"error": None})


@app.post("/login", response_class=HTMLResponse)
async def login(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == email))
    if not user or not verify_password(password, user.password_hash):
        return render(request, "login.html", {"error": "Invalid credentials"})
    response = redirect_with_flash("/dashboard", f"Welcome back, {user.full_name}.", "success")
    response.set_cookie("session", serializer.dumps({"user_id": user.id}), httponly=True, samesite="lax")
    return response


@app.get("/logout")
async def logout():
    response = redirect_with_flash("/login", "You have been signed out.", "success")
    response.delete_cookie("session")
    return response


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_user)):
    dashboard_context = build_role_dashboard(db, current_user)
    return render(
        request,
        "dashboard.html",
        dashboard_context,
        current_user,
    )


@app.get("/users", response_class=HTMLResponse)
@require_roles("super_admin")
async def users_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    users = db.scalars(select(User).order_by(User.full_name)).all()
    return render(request, "users.html", {"users": users}, current_user)


@app.post("/users")
@require_roles("super_admin")
async def create_user(
    request: Request,
    full_name: str = Form(...),
    email: str = Form(...),
    employee_code: str = Form(...),
    role: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if db.scalar(select(User).where(User.email == email)):
        return redirect_with_flash("/users", f"The email {email} already exists.", "error")
    if db.scalar(select(User).where(User.employee_code == employee_code)):
        return redirect_with_flash("/users", f"The employee code {employee_code} already exists.", "error")
    db.add(User(full_name=full_name, email=email, employee_code=employee_code, role=role, password_hash=hash_password(password)))
    db.commit()
    log_event(db, "users", "create", current_user.full_name, email, new_value=role)
    return redirect_with_flash("/users", f"User {full_name} created successfully.")


@app.get("/masters", response_class=HTMLResponse)
@require_roles("super_admin")
async def masters_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    return render(
        request,
        "masters.html",
        {
            "categories": db.scalars(select(Category)).all(),
            "vendors": db.scalars(select(Vendor)).all(),
            "locations": db.scalars(select(Location)).all(),
        },
        current_user,
    )


@app.post("/masters/{master_type}")
@require_roles("super_admin")
async def create_master(
    request: Request,
    master_type: str,
    name: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if db.scalar(select(model_map := {"categories": Category, "vendors": Vendor, "locations": Location}[master_type]).where(model_map.name == name)):
        return redirect_with_flash("/masters", f"{name} already exists in {master_type}.", "error")
    model = model_map
    db.add(model(name=name))
    db.commit()
    log_event(db, "masters", "create", current_user.full_name, master_type, new_value=name)
    return redirect_with_flash("/masters", f"{name} added to {master_type}.")


@app.get("/policies", response_class=HTMLResponse)
@require_roles("super_admin", "hr_admin")
async def policies_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    policies = db.scalars(select(PolicyVersion).order_by(PolicyVersion.created_at.desc())).all()
    return render(request, "policies.html", {"policies": policies, "active_policy": get_published_policy(db)}, current_user)


@app.post("/policies")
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


@app.post("/policies/{policy_id}/publish")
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


@app.post("/policies/{policy_id}/clone")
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


@app.get("/workflows", response_class=HTMLResponse)
@require_roles("super_admin")
async def workflows_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    workflows = db.scalars(select(WorkflowSetting).order_by(WorkflowSetting.category_name)).all()
    return render(request, "workflows.html", {"workflows": workflows}, current_user)


@app.post("/workflows/{workflow_id}")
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


@app.get("/numbering", response_class=HTMLResponse)
@require_roles("super_admin")
async def numbering_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    return render(request, "numbering.html", {"setting": get_numbering_setting(db)}, current_user)


@app.post("/numbering")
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


@app.get("/assets", response_class=HTMLResponse)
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


@app.post("/assets")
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


@app.post("/assets/bulk-upload")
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


@app.get("/allocations", response_class=HTMLResponse)
@require_roles("hardware_admin", "hr_admin", "super_admin", "employee")
async def allocations_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    query = select(Allocation).order_by(Allocation.created_at.desc())
    if current_user.role == "employee":
        query = query.where(Allocation.employee_id == current_user.id)
    allocations = db.scalars(query).all()
    assets = db.scalars(select(Asset).where(Asset.status.in_(["available", "active", "under_maintenance"]))).all()
    employees = db.scalars(select(User).where(User.role == "employee")).all()
    policies = db.scalars(select(PolicyVersion).where(PolicyVersion.published == True)).all()
    documents = db.scalars(select(SignedDocument)).all()
    return render(
        request,
        "allocations.html",
        {
            "allocations": allocations,
            "assets": assets,
            "employees": employees,
            "policies": policies,
            "demo_otp_mode": DEMO_OTP_MODE,
            "active_policy": policies[0] if policies else None,
            "otp_state": build_otp_state(db, allocations),
            "document_map": {item.allocation_id: item for item in documents},
            "policy_terms": POLICY_TERMS[:5],
        },
        current_user,
    )


@app.post("/allocations")
@require_roles("hardware_admin", "super_admin")
async def create_allocation(
    request: Request,
    asset_id: int = Form(...),
    employee_id: int = Form(...),
    remarks: str = Form(""),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    asset = db.get(Asset, asset_id)
    allocation = Allocation(asset_id=asset_id, employee_id=employee_id, requested_by_id=current_user.id, status="submitted", remarks=remarks)
    asset.status = "pending_allocation"
    db.add(allocation)
    db.commit()
    log_event(db, "allocation", "submit", current_user.full_name, str(allocation.id), new_value=f"{asset.asset_code}->{employee_id}")
    return redirect_with_flash("/allocations", f"Allocation for {asset.asset_code} submitted for HR approval.")


@app.post("/allocations/{allocation_id}/decision")
@require_roles("hr_admin", "super_admin")
async def allocation_decision(
    request: Request,
    allocation_id: int,
    decision: str = Form(...),
    policy_id: Optional[int] = Form(None),
    remarks: str = Form(""),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    allocation = db.get(Allocation, allocation_id)
    old_status = allocation.status
    allocation.approved_by_id = current_user.id
    allocation.remarks = remarks
    if decision == "approve":
        allocation.status = "pending_signature"
        if policy_id:
            allocation.policy_id = policy_id
    elif decision == "send_back":
        allocation.status = "sent_back"
    else:
        allocation.status = "rejected"
        allocation.asset.status = "available"
    allocation.updated_at = datetime.utcnow()
    db.commit()
    log_event(
        db,
        "allocation",
        decision,
        current_user.full_name,
        str(allocation.id),
        old_value=f"status={old_status};remarks={allocation.remarks or '-'}",
        new_value=f"status={allocation.status};remarks={remarks or '-'}",
    )
    decision_text = {"approve": "approved", "send_back": "sent back", "reject": "rejected"}[decision]
    level = "success" if decision == "approve" else "warning"
    return redirect_with_flash("/allocations", f"Allocation #{allocation.id} {decision_text}.", level)


@app.post("/allocations/{allocation_id}/send-otp")
@require_roles("employee", "hardware_admin", "hr_admin", "super_admin")
async def send_otp(
    request: Request,
    allocation_id: int,
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    allocation = db.get(Allocation, allocation_id)
    if current_user.role == "employee" and allocation.employee_id != current_user.id:
        raise HTTPException(status_code=403)
    latest_challenge = db.scalar(
        select(OTPChallenge)
        .where(OTPChallenge.allocation_id == allocation.id)
        .order_by(OTPChallenge.created_at.desc())
    )
    if latest_challenge:
        resend_at = latest_challenge.created_at + timedelta(seconds=OTP_RESEND_COOLDOWN_SECONDS)
        remaining = int((resend_at - datetime.utcnow()).total_seconds())
        if remaining > 0:
            return redirect_with_flash("/allocations", f"Please wait {remaining} seconds before requesting another OTP.", "warning")
    otp_code = f"{secrets.randbelow(1000000):06d}"
    db.add(OTPChallenge(allocation_id=allocation.id, otp_code=otp_code, expires_at=datetime.utcnow() + timedelta(minutes=10)))
    db.commit()
    log_event(db, "otp", "generate", current_user.full_name, str(allocation.id), new_value=otp_code if DEMO_OTP_MODE else "generated")
    message = f"OTP generated for allocation #{allocation.id}."
    if DEMO_OTP_MODE:
        message += f" Demo OTP: {otp_code}"
    return redirect_with_flash("/allocations", message)


@app.post("/allocations/{allocation_id}/sign")
@require_roles("employee")
async def sign_allocation(
    request: Request,
    allocation_id: int,
    otp_code: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    allocation = db.get(Allocation, allocation_id)
    if allocation.employee_id != current_user.id:
        raise HTTPException(status_code=403)
    challenge = db.scalar(
        select(OTPChallenge)
        .where(OTPChallenge.allocation_id == allocation_id, OTPChallenge.consumed == False)
        .order_by(OTPChallenge.created_at.desc())
    )
    if not challenge or challenge.expires_at < datetime.utcnow() or challenge.otp_code != otp_code:
        return redirect_with_flash("/allocations", "OTP is invalid or expired. Generate a new code and try again.", "error")
    challenge.consumed = True
    old_status = allocation.status
    allocation.status = "signed"
    allocation.asset.status = "active"
    document = create_signed_document_record(db, allocation, otp_code, current_user.full_name)
    db.commit()
    log_event(
        db,
        "allocation",
        "sign",
        current_user.full_name,
        str(allocation.id),
        old_value=f"status={old_status};asset_status=pending_signature",
        new_value=f"status={allocation.status};document={document.document_number};asset_status={allocation.asset.status}",
    )
    return redirect_with_flash("/allocations", f"Allocation signed successfully. Document {document.document_number} is ready.")


@app.get("/documents/{document_id}")
async def view_document(document_id: int, request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_user)):
    document = db.get(SignedDocument, document_id)
    if not document:
        raise HTTPException(status_code=404)
    if current_user.role == "employee" and document.allocation.employee_id != current_user.id:
        raise HTTPException(status_code=403)
    log_event(db, "document", "download", current_user.full_name, document.document_number, new_value=document.hash_sha256)
    return FileResponse(STORAGE_DIR / document.file_path, filename=Path(document.file_path).name)


@app.get("/documents", response_class=HTMLResponse)
@require_roles("employee", "auditor", "super_admin", "hr_admin", "hardware_admin", "director")
async def documents_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    query = select(SignedDocument).join(Allocation, SignedDocument.allocation_id == Allocation.id).order_by(SignedDocument.created_at.desc())
    if current_user.role == "employee":
        query = query.where(Allocation.employee_id == current_user.id)
    documents = db.scalars(query).all()
    return render(request, "documents.html", {"documents": documents}, current_user)


@app.get("/documents/{document_id}/view", response_class=HTMLResponse)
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


@app.get("/policy/current")
async def current_policy_file():
    if not POLICY_SAMPLE_FILE.exists():
        raise HTTPException(status_code=404, detail="Policy PDF not available.")
    response = FileResponse(POLICY_SAMPLE_FILE, media_type="application/pdf")
    response.headers["Content-Disposition"] = f'inline; filename="{POLICY_SAMPLE_FILE.name}"'
    return response


@app.get("/policy/reader", response_class=HTMLResponse)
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


@app.get("/assets/{asset_id}/history", response_class=HTMLResponse)
@require_roles("super_admin", "hardware_admin", "hr_admin", "director", "auditor")
async def asset_history_page(request: Request, asset_id: int, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    asset = db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404)
    return render(request, "asset_history.html", {"asset": asset, "events": build_asset_history(db, asset)}, current_user)


@app.get("/maintenance", response_class=HTMLResponse)
@require_roles("employee", "hardware_admin", "super_admin")
async def maintenance_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    tickets = db.scalars(select(MaintenanceTicket).order_by(MaintenanceTicket.created_at.desc())).all()
    assets_query = select(Asset)
    if current_user.role == "employee":
        allocations = db.scalars(select(Allocation).where(Allocation.employee_id == current_user.id, Allocation.status.in_(["pending_signature", "signed"]))).all()
        asset_ids = [allocation.asset_id for allocation in allocations]
        assets = db.scalars(assets_query.where(Asset.id.in_(asset_ids) if asset_ids else Asset.id == -1)).all()
    else:
        assets = db.scalars(assets_query).all()
    return render(request, "maintenance.html", {"tickets": tickets, "assets": assets}, current_user)


@app.post("/maintenance")
@require_roles("employee", "hardware_admin", "super_admin")
async def create_ticket(
    request: Request,
    asset_id: int = Form(...),
    issue_type: str = Form(...),
    description: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    ticket = MaintenanceTicket(asset_id=asset_id, raised_by_id=current_user.id, issue_type=issue_type, description=description)
    asset = db.get(Asset, asset_id)
    asset.status = "under_maintenance"
    db.add(ticket)
    db.commit()
    log_event(db, "maintenance", "raise", current_user.full_name, str(ticket.id), new_value=issue_type)
    return redirect_with_flash("/maintenance", f"Maintenance ticket #{ticket.id} created.")


@app.post("/maintenance/{ticket_id}/update")
@require_roles("hardware_admin", "super_admin")
async def update_ticket(
    request: Request,
    ticket_id: int,
    status: str = Form(...),
    resolution_notes: str = Form(""),
    replacement_asset_id: Optional[int] = Form(None),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    ticket = db.get(MaintenanceTicket, ticket_id)
    old_status = ticket.status
    ticket.status = status
    ticket.assigned_to_id = current_user.id
    ticket.resolution_notes = resolution_notes
    ticket.updated_at = datetime.utcnow()
    if status == "closed":
        ticket.asset.status = "active"
    if status == "replaced" and replacement_asset_id:
        replacement = db.get(Asset, replacement_asset_id)
        ticket.replacement_asset_id = replacement_asset_id
        replacement.status = "pending_allocation"
        ticket.asset.status = "retired"
        db.add(
            Allocation(
                asset_id=replacement_asset_id,
                employee_id=ticket.raised_by_id,
                requested_by_id=current_user.id,
                status="submitted",
                remarks="Replacement asset requires fresh signing.",
            )
        )
    db.commit()
    log_event(
        db,
        "maintenance",
        status,
        current_user.full_name,
        str(ticket.id),
        old_value=f"status={old_status};replacement_asset={ticket.replacement_asset_id or '-'}",
        new_value=f"status={ticket.status};notes={resolution_notes or '-'};replacement_asset={ticket.replacement_asset_id or '-'}",
    )
    return redirect_with_flash("/maintenance", f"Ticket #{ticket.id} updated to {status.replace('_', ' ')}.")


@app.get("/travel", response_class=HTMLResponse)
@require_roles("employee", "director", "super_admin")
async def travel_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    query = select(TravelRequest).order_by(TravelRequest.created_at.desc())
    if current_user.role == "employee":
        query = query.where(TravelRequest.employee_id == current_user.id)
        allocations = db.scalars(select(Allocation).where(Allocation.employee_id == current_user.id, Allocation.status == "signed")).all()
        assets = [allocation.asset for allocation in allocations]
    else:
        assets = db.scalars(select(Asset)).all()
    travel_requests = db.scalars(query).all()
    return render(request, "travel.html", {"travel_requests": travel_requests, "assets": assets}, current_user)


@app.get("/requests", response_class=HTMLResponse)
@require_roles("employee")
async def request_history_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    history = build_request_history(db, current_user)
    return render(request, "requests.html", {"history": history}, current_user)


@app.post("/travel")
@require_roles("employee")
async def create_travel_request(
    request: Request,
    asset_id: int = Form(...),
    destination_country: str = Form(...),
    purpose: str = Form(...),
    departure_date: date = Form(...),
    return_date: date = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    travel = TravelRequest(
        asset_id=asset_id,
        employee_id=current_user.id,
        destination_country=destination_country,
        purpose=purpose,
        departure_date=departure_date,
        return_date=return_date,
    )
    db.add(travel)
    db.commit()
    log_event(db, "travel", "submit", current_user.full_name, str(travel.id), new_value=destination_country)
    return redirect_with_flash("/travel", f"Travel request #{travel.id} submitted for approval.")


@app.post("/travel/{travel_id}/decision")
@require_roles("director", "super_admin")
async def travel_decision(
    request: Request,
    travel_id: int,
    decision: str = Form(...),
    director_comment: str = Form(""),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    travel = db.get(TravelRequest, travel_id)
    travel.status = "approved" if decision == "approve" else "rejected"
    travel.director_comment = director_comment
    db.commit()
    log_event(db, "travel", decision, current_user.full_name, str(travel.id), new_value=director_comment)
    return redirect_with_flash("/travel", f"Travel request #{travel.id} {travel.status}.", "success" if travel.status == "approved" else "warning")


@app.get("/returns", response_class=HTMLResponse)
@require_roles("employee", "hardware_admin", "hr_admin", "super_admin")
async def returns_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    returns = db.scalars(select(ReturnRequest).order_by(ReturnRequest.created_at.desc())).all()
    if current_user.role == "employee":
        allocations = db.scalars(select(Allocation).where(Allocation.employee_id == current_user.id, Allocation.status == "signed")).all()
        assets = [allocation.asset for allocation in allocations]
    else:
        assets = db.scalars(select(Asset)).all()
    return render(request, "returns.html", {"returns": returns, "assets": assets}, current_user)


@app.post("/returns")
@require_roles("employee", "hardware_admin", "hr_admin", "super_admin")
async def create_return(
    request: Request,
    asset_id: int = Form(...),
    reason: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    employee_id = current_user.id
    if current_user.role != "employee":
        latest = db.scalar(select(Allocation).where(Allocation.asset_id == asset_id).order_by(Allocation.created_at.desc()))
        employee_id = latest.employee_id if latest else current_user.id
    item = ReturnRequest(asset_id=asset_id, employee_id=employee_id, initiated_by_role=current_user.role, reason=reason)
    db.add(item)
    db.commit()
    log_event(db, "return", "initiate", current_user.full_name, str(item.id), new_value=reason)
    return redirect_with_flash("/returns", f"Return request #{item.id} initiated.")


@app.post("/returns/{return_id}/verify")
@require_roles("hardware_admin", "hr_admin", "super_admin")
async def verify_return(
    request: Request,
    return_id: int,
    condition_notes: str = Form(...),
    qr_verified: Optional[str] = Form(None),
    liability_amount: int = Form(0),
    exit_clearance_status: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    item = db.get(ReturnRequest, return_id)
    old_status = item.status
    old_clearance = item.exit_clearance_status
    item.condition_notes = condition_notes
    item.qr_verified = bool(qr_verified)
    item.liability_amount = liability_amount
    item.exit_clearance_status = exit_clearance_status
    item.status = "verified"
    item.asset.status = "available" if liability_amount == 0 else "liability_hold"
    latest_allocation = db.scalar(select(Allocation).where(Allocation.asset_id == item.asset_id).order_by(Allocation.created_at.desc()))
    if latest_allocation and exit_clearance_status == "completed":
        latest_allocation.status = "returned"
    db.commit()
    log_event(
        db,
        "return",
        "verify",
        current_user.full_name,
        str(item.id),
        old_value=f"status={old_status};clearance={old_clearance};liability={item.liability_amount}",
        new_value=f"status={item.status};clearance={item.exit_clearance_status};liability={item.liability_amount};notes={condition_notes}",
    )
    return redirect_with_flash("/returns", f"Return request #{item.id} verified with clearance status {exit_clearance_status.replace('_', ' ')}.")


@app.get("/scanner", response_class=HTMLResponse)
@require_roles("hardware_admin", "auditor", "super_admin")
async def scanner_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    found_asset = None
    asset_code = request.query_params.get("asset_code")
    if asset_code:
        found_asset = db.scalar(select(Asset).where(Asset.asset_code == asset_code))
    recent_verifications = db.scalars(select(AuditVerification).order_by(AuditVerification.created_at.desc()).limit(10)).all()
    status_counts = {
        "matched": db.scalar(select(func.count(AuditVerification.id)).where(AuditVerification.result == "matched")) or 0,
        "mismatch": db.scalar(select(func.count(AuditVerification.id)).where(AuditVerification.result == "mismatch")) or 0,
        "missing": db.scalar(select(func.count(AuditVerification.id)).where(AuditVerification.result == "missing")) or 0,
    }
    return render(
        request,
        "scanner.html",
        {"found_asset": found_asset, "recent_verifications": recent_verifications, "status_counts": status_counts},
        current_user,
    )


@app.post("/scanner/verify")
@require_roles("hardware_admin", "auditor", "super_admin")
async def scanner_verify(
    request: Request,
    asset_code: str = Form(...),
    result: str = Form(...),
    notes: str = Form(""),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    asset = db.scalar(select(Asset).where(Asset.asset_code == asset_code))
    if asset:
        db.add(AuditVerification(asset_id=asset.id, verified_by_id=current_user.id, result=result, notes=notes))
        db.commit()
        log_event(db, "scanner", "verify", current_user.full_name, asset_code, new_value=result)
    return redirect_with_flash(f"/scanner?asset_code={asset_code}", f"Verification recorded for {asset_code}: {result}.")


@app.get("/reports", response_class=HTMLResponse)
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


@app.get("/management/reports", response_class=HTMLResponse)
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


@app.get("/reports/export/{report_name}")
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


@app.get("/audit", response_class=HTMLResponse)
@require_roles("super_admin", "auditor", "hardware_admin")
async def audit_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    logs = db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(250)).all()
    documents = db.scalars(select(SignedDocument).order_by(SignedDocument.created_at.desc())).all()
    return render(request, "audit.html", {"logs": logs, "documents": documents}, current_user)


seed_data()
