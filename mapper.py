"""eBay order JSON -> the core's ``ExternalOrder`` (pure: no I/O)."""

from typing import Any, Mapping

from app.plugins.ebay.errors import OrderSkipped
from app.services.marketplace.models import ExternalBuyer, ExternalLine, ExternalOrder

SOURCE = "ebay"
PAID = "PAID"
CANCEL_STATES_SKIPPED = {"CANCELED", "CANCELLED"}


def _amount(node: Any) -> float:
    try:
        return float((node or {}).get("value"))
    except (TypeError, ValueError, AttributeError):
        return 0.0


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _ship_to(order: Mapping[str, Any]) -> Mapping[str, Any]:
    for instruction in order.get("fulfillmentStartInstructions") or []:
        ship_to = ((instruction or {}).get("shippingStep") or {}).get("shipTo")
        if ship_to:
            return ship_to
    return {}


def _buyer(order: Mapping[str, Any]) -> ExternalBuyer:
    ship_to = _ship_to(order)
    contact = ship_to.get("contactAddress") or {}
    registration = (order.get("buyer") or {}).get("buyerRegistrationAddress") or {}
    street = ", ".join(p for p in (_text(contact.get("addressLine1")), _text(contact.get("addressLine2"))) if p)
    phone = ((ship_to.get("primaryPhone") or registration.get("primaryPhone")) or {}).get("phoneNumber")
    return ExternalBuyer(
        name=_text(ship_to.get("fullName") or registration.get("fullName")),
        address=street, city=_text(contact.get("city")), postal_code=_text(contact.get("postalCode")),
        country=_text(contact.get("countryCode")).upper(),
        email=_text(ship_to.get("email") or registration.get("email")) or None,
        phone=_text(phone) or None,
    )


def check_importable(order: Mapping[str, Any]) -> None:
    """Raises ``OrderSkipped`` for orders that are not paid or were cancelled."""
    cancel = ((order.get("cancelStatus") or {}).get("cancelState") or "").upper()
    if cancel in CANCEL_STATES_SKIPPED:
        raise OrderSkipped("cancelled")
    payment = str(order.get("orderPaymentStatus") or "").upper()
    if payment != PAID:
        raise OrderSkipped(f"payment {payment.lower() or 'unknown'}")


def to_external_order(order: Mapping[str, Any]) -> ExternalOrder:
    """The core order for an eBay order. Prices are per unit as the buyer paid (``lineItemCost``)."""
    check_importable(order)
    reference = _text(order.get("orderId"))
    lines = tuple(
        ExternalLine(sku=_text(item.get("sku")), quantity=int(item.get("quantity") or 0), unit_price=_amount(item.get("lineItemCost")))
        for item in order.get("lineItems") or []
    )
    summary = order.get("pricingSummary") or {}
    shipping = _amount(summary.get("deliveryCost")) - _amount(summary.get("deliveryDiscount"))
    currency = (_text((summary.get("total") or {}).get("currency")) or _text(((order.get("lineItems") or [{}])[0].get("lineItemCost") or {}).get("currency")) or "EUR").upper()
    return ExternalOrder(source=SOURCE, reference=reference, buyer=_buyer(order), lines=lines,
                         shipping_cost=round(max(shipping, 0.0), 2), currency=currency)


def line_item_ids(order: Mapping[str, Any]) -> list:
    return [str(item["lineItemId"]) for item in order.get("lineItems") or [] if item.get("lineItemId")]
