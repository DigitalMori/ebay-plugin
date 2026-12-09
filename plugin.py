from typing import Any, Dict, List, Optional

from fastapi import APIRouter
from sqlalchemy.orm import Session

from app.core.background import PeriodicJob
from app.core.i18n import N_
from app.core.plugins import BasePlugin
from app.plugins.ebay import runtime
from app.plugins.ebay.config import (
    CLIENT_ID_KEY, CLIENT_SECRET_KEY, DEFAULT_MARKETPLACE, MARKETPLACE_KEY, REFRESH_TOKEN_KEY, SANDBOX_KEY,
)
from app.plugins.ebay.core_adapter import sync_orders
from app.plugins.ebay.models import EbayFulfillmentORM, EbaySyncStateORM
from app.plugins.ebay.router import MANAGE_PERMISSION, router as ebay_router

ADMIN_TEMPLATE = "ebay/templates/admin.jinja2"
SYNC_INTERVAL_SECONDS = 600


class EbayPlugin(BasePlugin):
    """Imports eBay orders into the store and sends the tracking number back to eBay."""

    id = "ebay"
    name = "eBay"
    version = "1.0.0"
    description = "Import paid eBay orders as store orders and confirm shipments with their tracking number."
    author = "ZenShop Team"

    def __init__(self) -> None:
        runtime.subscribe()

    def on_uninstall(self, session: Session) -> None:
        runtime.unsubscribe()

    def get_models(self) -> List[Any]:
        return [EbaySyncStateORM, EbayFulfillmentORM]

    def get_api_router(self) -> Optional[APIRouter]:
        return ebay_router

    def get_background_jobs(self) -> List[Any]:
        """The core runs the sync on one worker per period, only while the plugin is enabled."""
        return [PeriodicJob(name="ebay-order-sync", run=sync_orders, interval_seconds=SYNC_INTERVAL_SECONDS, first_delay_seconds=120)]

    def get_navigation_items(self) -> List[Dict[str, Any]]:
        return [{
            "url": "/backoffice/plugins/ebay/orders", "title": N_("eBay"), "icon": "ti ti-brand-ebay",
            "active_view": "ebay", "permission": MANAGE_PERMISSION,
        }]

    def get_backoffice_pages(self) -> List[Dict[str, Any]]:
        return [{"slug": "orders", "template": ADMIN_TEMPLATE, "permission": MANAGE_PERMISSION, "active_view": "ebay"}]

    def get_extra_settings_schema(self) -> List[Dict[str, Any]]:
        return [
            {"key": CLIENT_ID_KEY, "label": N_("eBay App ID (Client ID)"), "type": "text", "default": "",
             "description": N_("App ID of your eBay developer application (developer.ebay.com). Stored encrypted.")},
            {"key": CLIENT_SECRET_KEY, "label": N_("eBay Cert ID (Client Secret)"), "type": "password", "default": "",
             "description": N_("Cert ID of the same application. Stored encrypted.")},
            {"key": REFRESH_TOKEN_KEY, "label": N_("eBay refresh token"), "type": "password", "default": "",
             "description": N_("Refresh token of the seller account, granted the sell.fulfillment scope. Stored encrypted.")},
            {"key": MARKETPLACE_KEY, "label": N_("eBay marketplace"), "type": "text", "default": DEFAULT_MARKETPLACE,
             "description": N_("Marketplace ID of your eBay site, e.g. EBAY_DE, EBAY_FR, EBAY_IT, EBAY_ES, EBAY_NL, EBAY_GB.")},
            {"key": SANDBOX_KEY, "label": N_("Use the eBay sandbox"), "type": "boolean", "default": False,
             "description": N_("Talk to api.sandbox.ebay.com with sandbox keys instead of the live eBay site.")},
        ]
