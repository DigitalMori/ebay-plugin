"""HTTP adapter of the eBay plugin, mounted under /api/v1/plugins/ebay."""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.permissions import require_permission
from app.db.session import get_db
from app.plugins.ebay.client import EbayClient
from app.plugins.ebay.config import EbayConfig
from app.plugins.ebay.core_adapter import config_for, importer_for
from app.plugins.ebay.repository import SyncStateRepository

router = APIRouter(prefix="/ebay", tags=["Plugin: eBay"])

MANAGE_PERMISSION = "orders:manage"
MAX_DAYS = 90


def get_ebay_config(db: Session = Depends(get_db)) -> EbayConfig:
    return config_for(db)


def get_ebay_client(config: EbayConfig = Depends(get_ebay_config)) -> EbayClient:
    return EbayClient(config)


@router.get("/status", dependencies=[Depends(require_permission(MANAGE_PERMISSION))])
def sync_status(db: Session = Depends(get_db), config: EbayConfig = Depends(get_ebay_config)) -> Dict[str, Any]:
    """Configuration state and the result of the last sync."""
    return {"configured": config.configured, "sandbox": config.sandbox, "marketplace": config.marketplace,
            **SyncStateRepository(db).status()}


@router.post("/import", dependencies=[Depends(require_permission(MANAGE_PERMISSION))])
def import_orders(
    days: Optional[int] = Query(None, ge=1, le=MAX_DAYS, description="Re-read this many days instead of continuing from the cursor."),
    db: Session = Depends(get_db),
    client: EbayClient = Depends(get_ebay_client),
) -> Dict[str, Any]:
    """Imports the new eBay orders now (the background job does the same every few minutes)."""
    if not client.is_configured:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="eBay is not configured.")
    summary = importer_for(db, client).run(days=days)
    return {"imported": summary.imported, "duplicates": summary.duplicates, "skipped": summary.skipped,
            "unmatched": summary.unmatched, "failed": summary.failed, "error": summary.error}
