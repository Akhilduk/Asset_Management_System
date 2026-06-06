import qrcode
from app.models.domain import Asset
from app.core.config import QR_DIR

def save_qr(asset: Asset) -> str:
    payload = f"asset:{asset.asset_code}"
    image = qrcode.make(payload)
    filename = f"{asset.asset_code}.png"
    path = QR_DIR / filename
    image.save(path)
    return f"qr/{filename}"
