"""Wires the plugin's use cases to ZenShop internals (sessions, settings, the marketplace port). DIP: nothing else does."""

from typing import Any, Optional

import httpx

from app.core.collaborators import external_order_importer_for, get_plugin_manager, order_repository_for
from app.core.uow import SqlAlchemyUnitOfWork
from app.plugins.ebay.client import EbayClient
from app.plugins.ebay.config import EbayConfig
from app.plugins.ebay.importer import EbayOrderImporter
from app.plugins.ebay.repository import FulfillmentRepository, SyncStateRepository
from app.plugins.ebay.shipments import ShipmentConfirmer
from app.repositories.settings import SettingsRepository

PLUGIN_ID = "ebay"


def config_for(session: Any) -> EbayConfig:
    store = SettingsRepository(session).get_settings(1)
    return EbayConfig.from_settings(getattr(store, "extra_settings", None) or {})


def importer_for(session: Any, client: EbayClient) -> EbayOrderImporter:
    return EbayOrderImporter(client, external_order_importer_for(session), SyncStateRepository(session))


def confirmer_for(session: Any, client: EbayClient) -> ShipmentConfirmer:
    return ShipmentConfirmer(
        client, FulfillmentRepository(session), order_repository_for(session).get,
        lambda order_id: get_plugin_manager().shipment_tracking(order_id, session),
    )


def sync_orders(transport: Optional[httpx.BaseTransport] = None) -> None:
    """Background job body: one sync when the plugin is configured (a missing config is not an error)."""
    with SqlAlchemyUnitOfWork() as uow:
        config = config_for(uow.session)
        if not config.configured:
            return
        importer_for(uow.session, EbayClient(config, transport=transport)).run()


def on_order_status_changed(order_id: int, new_status: str, **_: Any) -> None:
    """Event handler: tell eBay when an eBay order ships. Never raises into the order flow."""
    if new_status != "shipped":
        return
    try:
        with SqlAlchemyUnitOfWork() as uow:
            if not get_plugin_manager().is_enabled(PLUGIN_ID, session=uow.session):
                return
            config = config_for(uow.session)
            if config.configured:
                confirmer_for(uow.session, EbayClient(config)).confirm(order_id)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("eBay shipment confirmation failed for order %s", order_id)
