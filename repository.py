import json
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.core.utils import utc_now
from app.plugins.ebay.models import EbayFulfillmentORM, EbaySyncStateORM

STATE_ID = 1


class SyncStateRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self) -> Optional[EbaySyncStateORM]:
        return self.db.get(EbaySyncStateORM, STATE_ID)

    def cursor(self) -> Optional[str]:
        row = self.get()
        return row.cursor if row else None

    def save(self, cursor: Optional[str], summary: Any) -> None:
        row = self.get() or self.db.merge(EbaySyncStateORM(id=STATE_ID))
        if cursor is not None:
            row.cursor = cursor
        row.last_run_at = utc_now()
        row.last_imported, row.last_duplicates, row.last_skipped = summary.imported, summary.duplicates, summary.skipped
        row.last_unmatched = json.dumps(summary.unmatched)
        row.last_failed = json.dumps(summary.failed)
        row.last_error = (summary.error or None) and summary.error[:300]
        self.db.commit()

    def status(self) -> Dict[str, Any]:
        row = self.get()
        if row is None:
            return {"synced": False, "cursor": None, "last_run_at": None, "imported": 0, "duplicates": 0, "skipped": 0,
                    "unmatched": [], "failed": [], "error": None}
        return {
            "synced": row.last_run_at is not None, "cursor": row.cursor,
            "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
            "imported": row.last_imported or 0, "duplicates": row.last_duplicates or 0, "skipped": row.last_skipped or 0,
            "unmatched": _loads(row.last_unmatched), "failed": _loads(row.last_failed), "error": row.last_error,
        }


def _loads(raw: Optional[str]) -> List[Any]:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return []
    return value if isinstance(value, list) else []


class FulfillmentRepository:
    def __init__(self, db: Session):
        self.db = db

    def for_order(self, order_id: int) -> Optional[EbayFulfillmentORM]:
        return self.db.query(EbayFulfillmentORM).filter(EbayFulfillmentORM.order_id == order_id).first()

    def add(self, row: EbayFulfillmentORM) -> EbayFulfillmentORM:
        self.db.add(row)
        self.db.commit()
        return row
