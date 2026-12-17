from sqlalchemy.orm import Session

from app.models import AppSettings
from app.services.clock import is_valid_timezone

_ROW_ID = 1


def get_timezone(db: Session, default: str) -> str:
    row = db.get(AppSettings, _ROW_ID)
    return row.timezone if row else default


def set_timezone(db: Session, name: str) -> None:
    if not is_valid_timezone(name):
        raise ValueError(f"Unknown timezone: {name}")
    row = db.get(AppSettings, _ROW_ID)
    if row is None:
        db.add(AppSettings(id=_ROW_ID, timezone=name))
    else:
        row.timezone = name
    db.commit()


def get_barcode_scan(db: Session) -> bool:
    row = db.get(AppSettings, _ROW_ID)
    return row.barcode_scan if row else True


def set_barcode_scan(db: Session, enabled: bool, default_timezone: str) -> None:
    row = db.get(AppSettings, _ROW_ID)
    if row is None:
        db.add(AppSettings(id=_ROW_ID, timezone=default_timezone, barcode_scan=enabled))
    else:
        row.barcode_scan = enabled
    db.commit()
