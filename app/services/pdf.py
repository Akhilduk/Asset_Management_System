import hashlib
import re
from datetime import datetime
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlalchemy.orm import Session

from app.models.domain import Allocation, SignedDocument
from app.core.config import PDF_DIR, DEMO_OTP_MODE
from app.core.templates import POLICY_TERMS
from app.services.utils import generate_document_number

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
