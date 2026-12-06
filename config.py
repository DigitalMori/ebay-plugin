"""Plugin configuration read from the store ``extra_settings`` (SRP: parsing only, no I/O)."""

from dataclasses import dataclass
from typing import Any, Mapping

from app.core.security import decrypt_field

CLIENT_ID_KEY = "ebay_api_key"                # eBay "App ID (Client ID)": "api_key" in the name, stored encrypted
CLIENT_SECRET_KEY = "ebay_api_secret"         # eBay "Cert ID (Client Secret)": stored encrypted
REFRESH_TOKEN_KEY = "ebay_refresh_token"      # long-lived user refresh token: stored encrypted
SANDBOX_KEY = "ebay_sandbox"
MARKETPLACE_KEY = "ebay_marketplace"

DEFAULT_MARKETPLACE = "EBAY_DE"
MARKETPLACES = ("EBAY_AT", "EBAY_BE", "EBAY_CH", "EBAY_DE", "EBAY_ES", "EBAY_FR", "EBAY_GB", "EBAY_IE", "EBAY_IT", "EBAY_NL", "EBAY_PL")

PRODUCTION_API = "https://api.ebay.com"
SANDBOX_API = "https://api.sandbox.ebay.com"


@dataclass(frozen=True)
class EbayConfig:
    client_id: str = ""
    client_secret: str = ""
    refresh_token: str = ""
    sandbox: bool = False
    marketplace: str = DEFAULT_MARKETPLACE

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.refresh_token)

    @property
    def api_base(self) -> str:
        return SANDBOX_API if self.sandbox else PRODUCTION_API

    @classmethod
    def from_settings(cls, extra: Mapping[str, Any]) -> "EbayConfig":
        marketplace = str(extra.get(MARKETPLACE_KEY) or "").strip().upper()
        return cls(
            client_id=(decrypt_field(extra.get(CLIENT_ID_KEY, "")) or "").strip(),
            client_secret=(decrypt_field(extra.get(CLIENT_SECRET_KEY, "")) or "").strip(),
            refresh_token=(decrypt_field(extra.get(REFRESH_TOKEN_KEY, "")) or "").strip(),
            sandbox=extra.get(SANDBOX_KEY) in (True, "true", "True", "1", 1),
            marketplace=marketplace if marketplace in MARKETPLACES else DEFAULT_MARKETPLACE,
        )
