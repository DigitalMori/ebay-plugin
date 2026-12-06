"""Plugin-owned tables: the single sync-state row and one shipment confirmation per order."""

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text

from app.core.utils import utc_now
from app.db.base import Base


class EbaySyncStateORM(Base):
    __tablename__ = "ebay_sync_state"

    id = Column(Integer, primary_key=True, autoincrement=False)  # always 1
    cursor = Column(String(40), nullable=True)                   # ISO-8601 instant orders are fetched from
    last_run_at = Column(DateTime, nullable=True)
    last_imported = Column(Integer, nullable=False, default=0)
    last_duplicates = Column(Integer, nullable=False, default=0)
    last_skipped = Column(Integer, nullable=False, default=0)
    last_unmatched = Column(Text, nullable=True)                 # JSON: [{"reference", "skus"}]
    last_failed = Column(Text, nullable=True)                    # JSON: [{"reference", "error"}]
    last_error = Column(String(300), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)


class EbayFulfillmentORM(Base):
    """Tracking already sent to eBay for an order, so a repeated "shipped" event never duplicates it."""

    __tablename__ = "ebay_fulfillments"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    order_id = Column(Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    ebay_order_id = Column(String(80), nullable=False)
    tracking_number = Column(String(120), nullable=False)
    carrier = Column(String(80), nullable=True)
    fulfillment_id = Column(String(80), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utc_now)
