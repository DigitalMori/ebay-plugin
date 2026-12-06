"""Tells eBay an order shipped, with the tracking the carrier plugin produced (SRP: one use case)."""

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Protocol

from app.plugins.ebay.errors import EbayAPIError
from app.plugins.ebay.mapper import SOURCE, line_item_ids
from app.plugins.ebay.models import EbayFulfillmentORM

logger = logging.getLogger(__name__)


class IFulfillmentClient(Protocol):
    def get_order(self, order_id: str) -> Dict[str, Any]: ...
    def create_shipping_fulfillment(self, order_id: str, line_item_ids: List[str], tracking_number: str, carrier: str,
                                    shipped_date: Optional[str] = None) -> str: ...


class IFulfillmentLedger(Protocol):
    def for_order(self, order_id: int) -> Optional[Any]: ...
    def add(self, row: EbayFulfillmentORM) -> Any: ...


class ShipmentConfirmer:
    def __init__(self, client: IFulfillmentClient, ledger: IFulfillmentLedger,
                 order_lookup: Callable[[int], Any], tracking_for: Callable[[int], Optional[Dict[str, str]]],
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self._client, self._ledger, self._order, self._tracking, self._clock = client, ledger, order_lookup, tracking_for, clock

    def confirm(self, order_id: int) -> bool:
        """True when eBay was told. False when the order is not an eBay one, has no tracking, or was already confirmed."""
        order = self._order(order_id)
        if order is None or getattr(order, "external_source", None) != SOURCE or not getattr(order, "external_reference", None):
            return False
        if self._ledger.for_order(order_id) is not None:
            return False
        tracking = self._tracking(order_id)
        code = str((tracking or {}).get("tracking_code") or "").strip()
        if not code:
            return False
        carrier = str(tracking.get("carrier_name") or "").strip() or "Other"
        reference = order.external_reference
        try:
            lines = line_item_ids(self._client.get_order(reference))
            if not lines:
                return False
            fulfillment_id = self._client.create_shipping_fulfillment(
                reference, lines, code, carrier, self._clock().strftime("%Y-%m-%dT%H:%M:%S.000Z"))
        except EbayAPIError as exc:
            logger.warning("eBay shipment confirmation of order %s failed: %s", order_id, exc)
            return False
        self._ledger.add(EbayFulfillmentORM(order_id=order_id, ebay_order_id=reference, tracking_number=code[:120],
                                            carrier=carrier[:80], fulfillment_id=fulfillment_id[:80] or None))
        return True
