"""Event subscription of the plugin (idempotent: the bus ignores duplicate handlers)."""

from typing import Any, Optional

from app.core.collaborators import get_event_bus
from app.plugins.ebay.core_adapter import on_order_status_changed

EVENT = "order.status_changed"


def subscribe(bus: Optional[Any] = None) -> None:
    (bus or get_event_bus()).subscribe(EVENT, on_order_status_changed)


def unsubscribe(bus: Optional[Any] = None) -> None:
    (bus or get_event_bus()).unsubscribe(EVENT, on_order_status_changed)
