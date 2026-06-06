from sqlalchemy.orm import Session
from app.models.domain import AuditLog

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
