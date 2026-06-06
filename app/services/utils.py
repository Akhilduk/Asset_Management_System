import re
from datetime import datetime, timedelta
from functools import lru_cache
from pypdf import PdfReader
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import OTP_RESEND_COOLDOWN_SECONDS, DEMO_OTP_MODE, POLICY_SAMPLE_FILE
from app.core.templates import NAV_ITEMS, POLICY_SECTIONS
from app.models.domain import Asset, Allocation, NumberingSetting, PolicyVersion, OTPChallenge, User

def generate_asset_code(db: Session) -> str:
    count = db.scalar(select(func.count(Asset.id))) or 0
    setting = db.get(NumberingSetting, 1)
    prefix = setting.asset_prefix if setting else "AST"
    return f"{prefix}-{count + 1:04d}"

def generate_document_number(db: Session) -> str:
    from app.models.domain import SignedDocument
    count = db.scalar(select(func.count(SignedDocument.id))) or 0
    setting = db.get(NumberingSetting, 1)
    prefix = setting.document_prefix if setting else "CDIPD-SIGN"
    return f"{prefix}-{count + 1:05d}"

def build_nav_items(user: User | None) -> list[dict]:
    if not user:
        return []
    return NAV_ITEMS.get(user.role, [])

def get_published_policy(db: Session) -> PolicyVersion | None:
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
