import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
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
