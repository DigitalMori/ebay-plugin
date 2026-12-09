import json
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.collaborators import external_order_importer_for
from app.db.models import Base, ProductORM, ProductVariantORM
from app.plugins.ebay.client import EbayClient
from app.plugins.ebay.config import EbayConfig
from app.plugins.ebay.errors import EbayAPIError, EbayAuthError, EbayNotConfiguredError, OrderSkipped
from app.plugins.ebay.importer import EbayOrderImporter
from app.plugins.ebay.mapper import to_external_order
from app.plugins.ebay.models import EbayFulfillmentORM
from app.plugins.ebay.repository import FulfillmentRepository, SyncStateRepository
from app.plugins.ebay.shipments import ShipmentConfirmer

CONFIG = EbayConfig(client_id="id", client_secret="sec", refresh_token="rt", marketplace="EBAY_IT")


def order_json(order_id="11-111-111", sku="MUG-1", qty=2, price="12.50", payment="PAID", cancel="NONE_REQUESTED", phone=True, currency="EUR", **extra):
    ship_to = {"fullName": "Mario Rossi", "email": "m@x.it",
               "contactAddress": {"addressLine1": "Via Roma 1", "addressLine2": "Int. 4", "city": "Milano", "postalCode": "20100", "countryCode": "it"}}
    if phone:
        ship_to["primaryPhone"] = {"phoneNumber": "+39 02 123"}
    data = {
        "orderId": order_id, "creationDate": "2026-12-01T10:00:00.000Z", "orderPaymentStatus": payment,
        "cancelStatus": {"cancelState": cancel},
        "fulfillmentStartInstructions": [{"shippingStep": {"shipTo": ship_to}}],
        "lineItems": [{"lineItemId": "L1", "sku": sku, "quantity": qty, "lineItemCost": {"value": price, "currency": currency}}],
        "pricingSummary": {"deliveryCost": {"value": "4.90", "currency": currency}, "total": {"value": "29.90", "currency": currency}},
    }
    data.update(extra)
    return data


def token_response():
    return httpx.Response(200, json={"access_token": "AT", "expires_in": 7200})


def client_with(handler, clock=lambda: 1000.0, config=CONFIG, sleeps=None):
    return EbayClient(config, transport=httpx.MockTransport(handler), clock=clock, sleep=(sleeps.append if sleeps is not None else (lambda s: None)))


# ---- config -------------------------------------------------------------------------

def test_config_defaults_and_parsing():
    assert not EbayConfig.from_settings({}).configured
    config = EbayConfig.from_settings({"ebay_api_key": "a", "ebay_api_secret": "b", "ebay_refresh_token": "c",
                                       "ebay_sandbox": "true", "ebay_marketplace": "ebay_fr"})
    assert config.configured and config.sandbox and config.marketplace == "EBAY_FR"
    assert config.api_base == "https://api.sandbox.ebay.com"
    assert EbayConfig.from_settings({"ebay_marketplace": "MOON"}).marketplace == "EBAY_DE"
    assert EbayConfig().api_base == "https://api.ebay.com"


def test_credential_keys_are_encrypted_by_name():
    from app.plugins.ebay.config import CLIENT_ID_KEY, CLIENT_SECRET_KEY, REFRESH_TOKEN_KEY
    assert all(any(w in key for w in ("api_key", "secret", "token")) for key in (CLIENT_ID_KEY, CLIENT_SECRET_KEY, REFRESH_TOKEN_KEY))


# ---- auth / client ------------------------------------------------------------------

def test_token_is_cached_then_refreshed_after_expiry():
    now = [1000.0]
    calls = {"token": 0}

    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            calls["token"] += 1
            body = request.content.decode()
            assert "grant_type=refresh_token" in body and "refresh_token=rt" in body
            assert request.headers["authorization"].startswith("Basic ")
            return token_response()
        assert request.headers["authorization"] == "Bearer AT"
        assert request.headers["x-ebay-c-marketplace-id"] == "EBAY_IT"
        return httpx.Response(200, json={})

    client = client_with(handler, clock=lambda: now[0])
    client.get_order("1"); client.get_order("2")
    assert calls["token"] == 1
    now[0] += 7200
    client.get_order("3")
    assert calls["token"] == 2


def test_401_triggers_one_token_refresh_and_retry():
    state = {"tokens": 0, "api": 0}

    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            state["tokens"] += 1
            return token_response()
        state["api"] += 1
        return httpx.Response(401) if state["api"] == 1 else httpx.Response(200, json={"orderId": "x"})

    assert client_with(handler).get_order("x") == {"orderId": "x"}
    assert state == {"tokens": 2, "api": 2}


def test_refused_credentials_raise_auth_error_without_leaking_secrets():
    client = client_with(lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
    with pytest.raises(EbayAuthError) as info:
        client.get_order("x")
    assert "rt" not in str(info.value).split() and "sec" not in str(info.value)


def test_unconfigured_client_refuses():
    with pytest.raises(EbayNotConfiguredError):
        client_with(lambda r: httpx.Response(200), config=EbayConfig()).get_order("x")


def test_pagination_follows_next_and_sends_the_filter():
    pages = {0: {"orders": [{"orderId": "a"}, {"orderId": "b"}], "next": "https://x/next"}, 2: {"orders": [{"orderId": "c"}]}}
    seen = []

    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            return token_response()
        seen.append(request.url.params)
        return httpx.Response(200, json=pages[int(request.url.params["offset"])])

    ids = [o["orderId"] for o in client_with(handler).iter_orders("2026-12-01T00:00:00.000Z")]
    assert ids == ["a", "b", "c"]
    assert "creationdate:[2026-12-01T00:00:00.000Z..]" in seen[0]["filter"] and len(seen) == 2


def test_throttling_backs_off_with_retry_after_then_succeeds():
    sleeps, calls = [], {"n": 0}

    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            return token_response()
        calls["n"] += 1
        return httpx.Response(429, headers={"Retry-After": "3"}) if calls["n"] < 3 else httpx.Response(200, json={"orderId": "ok"})

    assert client_with(handler, sleeps=sleeps).get_order("ok") == {"orderId": "ok"}
    assert sleeps == [3.0, 3.0]


def test_persistent_server_errors_become_retryable_api_error():
    sleeps = []

    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            return token_response()
        return httpx.Response(503)

    with pytest.raises(EbayAPIError) as info:
        client_with(handler, sleeps=sleeps).get_order("x")
    assert info.value.retryable and len(sleeps) == 3


def test_client_error_message_comes_from_ebay_errors_and_is_not_retried():
    sleeps = []

    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            return token_response()
        return httpx.Response(404, json={"errors": [{"longMessage": "Order not found"}]})

    with pytest.raises(EbayAPIError, match="Order not found") as info:
        client_with(handler, sleeps=sleeps).get_order("x")
    assert not info.value.retryable and info.value.status_code == 404 and sleeps == []


def test_network_failure_is_mapped():
    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            return token_response()
        raise httpx.ConnectError("boom")

    with pytest.raises(EbayAPIError) as info:
        client_with(handler).get_order("x")
    assert info.value.retryable


def test_create_shipping_fulfillment_payload_and_location_id():
    captured = {}

    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            return token_response()
        captured.update(json.loads(request.content), path=request.url.path)
        return httpx.Response(201, headers={"Location": "https://api.ebay.com/sell/fulfillment/v1/order/1/shipping_fulfillment/F99"})

    assert client_with(handler).create_shipping_fulfillment("1", ["L1"], "TRK", "BRT") == "F99"
    assert captured["trackingNumber"] == "TRK" and captured["shippingCarrierCode"] == "BRT"
    assert captured["lineItems"] == [{"lineItemId": "L1"}] and captured["path"].endswith("/order/1/shipping_fulfillment")


# ---- mapper -------------------------------------------------------------------------

def test_mapper_maps_buyer_lines_totals_and_currency():
    external = to_external_order(order_json())
    assert (external.source, external.reference, external.currency) == ("ebay", "11-111-111", "EUR")
    assert external.shipping_cost == 4.9
    assert [(l.sku, l.quantity, l.unit_price) for l in external.lines] == [("MUG-1", 2, 12.5)]
    buyer = external.buyer
    assert (buyer.name, buyer.address, buyer.city, buyer.postal_code, buyer.country) == ("Mario Rossi", "Via Roma 1, Int. 4", "Milano", "20100", "IT")
    assert buyer.phone == "+39 02 123" and buyer.email == "m@x.it"


def test_mapper_missing_phone_and_multiple_lines_and_currency():
    raw = order_json(phone=False, currency="GBP")
    raw["lineItems"].append({"lineItemId": "L2", "sku": "CUP-1", "quantity": 1, "lineItemCost": {"value": "3.00", "currency": "GBP"}})
    external = to_external_order(raw)
    assert external.buyer.phone is None and external.currency == "GBP"
    assert [l.sku for l in external.lines] == ["MUG-1", "CUP-1"]


@pytest.mark.parametrize("raw", [order_json(payment="PENDING"), order_json(payment="FAILED"), order_json(cancel="CANCELED"), order_json(payment="")])
def test_mapper_skips_unpaid_and_cancelled(raw):
    with pytest.raises(OrderSkipped):
        to_external_order(raw)


def test_mapper_tolerates_missing_pricing():
    raw = order_json()
    del raw["pricingSummary"]
    assert to_external_order(raw).shipping_cost == 0.0


# ---- importer against the real core port --------------------------------------------

@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _product(db, sku, stock=10):
    product = ProductORM(name="Mug", price=10.0, is_active=True)
    db.add(product)
    db.flush()
    variant = ProductVariantORM(product_id=product.id, name="Standard", stock=stock, sku=sku)
    db.add(variant)
    db.commit()
    return variant


class FakeSource:
    def __init__(self, orders=(), error=None):
        self.orders, self.error, self.since = list(orders), error, []

    def iter_orders(self, created_since):
        self.since.append(created_since)
        yield from self.orders
        if self.error:
            raise self.error


NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


def _importer(db, source):
    return EbayOrderImporter(source, external_order_importer_for(db), SyncStateRepository(db), clock=lambda: NOW)


def test_import_is_idempotent_and_deducts_stock_once(db):
    variant = _product(db, "MUG-1")
    source = FakeSource([order_json()])
    first = _importer(db, source).run()
    second = _importer(db, source).run()
    assert (first.imported, first.duplicates) == (1, 0)
    assert (second.imported, second.duplicates) == (0, 1)
    db.expire_all()
    assert db.get(ProductVariantORM, variant.id).stock == 8


def test_batch_survives_unmatched_skus_skips_and_bad_orders(db):
    _product(db, "MUG-1")
    orders = [order_json("A", sku="NOPE"), order_json("B", payment="PENDING"), order_json("C"), order_json("D", currency="USD"),
              order_json("E", sku="")]
    summary = _importer(db, FakeSource(orders)).run()
    assert summary.imported == 1 and summary.skipped == 1
    assert summary.unmatched == [{"reference": "A", "skus": ["NOPE"]}]
    assert {f["reference"] for f in summary.failed} == {"D", "E"}
    status = SyncStateRepository(db).status()
    assert status["imported"] == 1 and status["unmatched"][0]["reference"] == "A" and status["synced"]


def test_cursor_advances_with_overlap_and_is_held_by_unmatched_orders(db):
    _product(db, "MUG-1")
    _importer(db, FakeSource([order_json("C")])).run()
    assert SyncStateRepository(db).cursor() == "2026-12-06T11:50:00.000Z"
    source = FakeSource([order_json("A", sku="NOPE")])
    _importer(db, source).run()
    assert SyncStateRepository(db).cursor() == "2026-12-01T10:00:00.000Z"  # held at the unresolved order
    follow = FakeSource([])
    _importer(db, follow).run()
    assert follow.since == ["2026-12-01T10:00:00.000Z"]


def test_first_run_looks_back_30_days_and_days_override(db):
    source = FakeSource([])
    _importer(db, source).run()
    _importer(db, source).run(days=3)
    assert source.since == ["2026-11-06T12:00:00.000Z", "2026-12-03T12:00:00.000Z"]


def test_api_error_is_reported_and_cursor_is_not_advanced(db):
    _product(db, "MUG-1")
    summary = _importer(db, FakeSource([order_json()], error=EbayAPIError("eBay down", 503, True))).run()
    assert summary.error == "eBay down" and summary.imported == 1
    assert SyncStateRepository(db).cursor() is None
    assert SyncStateRepository(db).status()["error"] == "eBay down"


# ---- shipment confirmation ----------------------------------------------------------

class FakeClient:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def get_order(self, order_id):
        return {"lineItems": [{"lineItemId": "L1"}, {"lineItemId": "L2"}]}

    def create_shipping_fulfillment(self, order_id, line_ids, tracking, carrier, shipped_date=None):
        if self.fail:
            raise EbayAPIError("nope", 500)
        self.calls.append((order_id, line_ids, tracking, carrier))
        return "F1"


def _confirmer(db, client, order, tracking):
    return ShipmentConfirmer(client, FulfillmentRepository(db), lambda oid: order, lambda oid: tracking)


def test_shipment_confirmation_sends_tracking_once(db):
    client, order = FakeClient(), SimpleNamespace(id=1, external_source="ebay", external_reference="11-111-111")
    tracking = {"carrier_name": "BRT", "tracking_code": "TRK1"}
    confirmer = _confirmer(db, client, order, tracking)
    # the ledger needs an order row only on databases enforcing the FK: SQLite does not
    assert confirmer.confirm(1) is True
    assert confirmer.confirm(1) is False
    assert client.calls == [("11-111-111", ["L1", "L2"], "TRK1", "BRT")]
    assert db.query(EbayFulfillmentORM).count() == 1


@pytest.mark.parametrize("order,tracking", [
    (None, {"tracking_code": "T"}),
    (SimpleNamespace(external_source="bol", external_reference="1"), {"tracking_code": "T"}),
    (SimpleNamespace(external_source="ebay", external_reference="1"), None),
    (SimpleNamespace(external_source="ebay", external_reference="1"), {"tracking_code": ""}),
])
def test_shipment_confirmation_ignores_other_orders_and_missing_tracking(db, order, tracking):
    client = FakeClient()
    assert _confirmer(db, client, order, tracking).confirm(1) is False
    assert client.calls == []


def test_failed_confirmation_is_not_recorded_so_it_can_be_retried(db):
    order = SimpleNamespace(external_source="ebay", external_reference="1")
    assert _confirmer(db, FakeClient(fail=True), order, {"tracking_code": "T"}).confirm(1) is False
    assert db.query(EbayFulfillmentORM).count() == 0


# ---- plugin / router ----------------------------------------------------------------

def test_plugin_declares_job_models_and_schema():
    from app.plugins.ebay.plugin import EbayPlugin
    plugin = EbayPlugin()
    assert plugin.id == "ebay" and plugin.version == "1.0.0"
    assert plugin.get_background_jobs()[0].name == "ebay-order-sync"
    keys = {item["key"] for item in plugin.get_extra_settings_schema()}
    assert keys >= {"ebay_api_key", "ebay_api_secret", "ebay_refresh_token", "ebay_sandbox", "ebay_marketplace"}
    assert {m.__tablename__ for m in plugin.get_models()} == {"ebay_sync_state", "ebay_fulfillments"}


def test_event_handler_ignores_other_statuses():
    from app.plugins.ebay.core_adapter import on_order_status_changed
    on_order_status_changed(order_id=1, new_status="pending")  # returns before touching the database


def test_secret_settings_are_password_fields_the_core_encrypts():
    from app.core.security import is_sensitive_key
    from app.plugins.ebay.plugin import EbayPlugin

    for item in EbayPlugin().get_extra_settings_schema():
        if item["key"].endswith(("_secret", "_refresh_token")):
            assert item["type"] == "password" and is_sensitive_key(item["key"]), item["key"]
