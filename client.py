"""Minimal eBay REST client: OAuth2 refresh-token flow, Sell Fulfillment API, backoff on throttling.

The clock, the sleep function and the HTTP transport are injectable, so tests never touch the network or wait.
Secrets (keys, refresh token, access token) are never logged and never put in error messages.
"""

import base64
import logging
import time
from typing import Any, Callable, Dict, Iterator, List, Optional

import httpx

from app.plugins.ebay.config import EbayConfig
from app.plugins.ebay.errors import EbayAPIError, EbayAuthError, EbayNotConfiguredError

logger = logging.getLogger(__name__)

TOKEN_PATH = "/identity/v1/oauth2/token"
FULFILLMENT_PATH = "/sell/fulfillment/v1"
SCOPES = "https://api.ebay.com/oauth/api_scope/sell.fulfillment"
TIMEOUT_SECONDS = 20.0
PAGE_SIZE = 200          # getOrders maximum
MAX_PAGES = 100          # hard stop against a runaway pagination loop
MAX_RETRIES = 3
MAX_BACKOFF_SECONDS = 30.0
TOKEN_SAFETY_SECONDS = 60


class EbayClient:
    def __init__(
        self,
        config: EbayConfig,
        transport: Optional[httpx.BaseTransport] = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._config = config
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._token: Optional[str] = None
        self._token_expires_at = 0.0

    @property
    def is_configured(self) -> bool:
        return self._config.configured

    # ---- auth ----------------------------------------------------------------------

    def _http(self) -> httpx.Client:
        return httpx.Client(timeout=TIMEOUT_SECONDS, transport=self._transport)

    def _access_token(self, force: bool = False) -> str:
        if not self._config.configured:
            raise EbayNotConfiguredError("eBay is not configured.")
        if not force and self._token and self._clock() < self._token_expires_at:
            return self._token
        basic = base64.b64encode(f"{self._config.client_id}:{self._config.client_secret}".encode()).decode()
        data = {"grant_type": "refresh_token", "refresh_token": self._config.refresh_token, "scope": SCOPES}
        try:
            with self._http() as http:
                response = http.post(self._config.api_base + TOKEN_PATH, data=data, headers={
                    "Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"})
        except httpx.HTTPError as exc:
            raise EbayAPIError(f"eBay is unreachable ({type(exc).__name__}).", retryable=True) from exc
        if response.status_code in (400, 401):
            raise EbayAuthError("eBay refused the credentials: check the keys and reconnect the account.", response.status_code)
        if response.status_code >= 400:
            raise EbayAPIError(f"eBay token request failed (HTTP {response.status_code}).", response.status_code, response.status_code >= 500)
        body = self._json(response)
        token = body.get("access_token") if isinstance(body, dict) else None
        if not token:
            raise EbayAPIError("eBay returned no access token.", response.status_code)
        self._token = token
        self._token_expires_at = self._clock() + max(float(body.get("expires_in") or 0) - TOKEN_SAFETY_SECONDS, 0.0)
        return token

    # ---- transport -----------------------------------------------------------------

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            return {}

    @staticmethod
    def _error_message(response: httpx.Response) -> str:
        body = EbayClient._json(response)
        errors = body.get("errors") if isinstance(body, dict) else None
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            text = errors[0].get("longMessage") or errors[0].get("message")
            if text:
                return f"eBay: {str(text)[:300]}"
        return f"eBay request failed (HTTP {response.status_code})."

    def _delay(self, response: Optional[httpx.Response], attempt: int) -> float:
        retry_after = response.headers.get("Retry-After") if response is not None else None
        try:
            if retry_after:
                return min(max(float(retry_after), 0.0), MAX_BACKOFF_SECONDS)
        except ValueError:
            pass
        return min(float(2 ** attempt), MAX_BACKOFF_SECONDS)

    def _request(self, method: str, path: str, params: Optional[Dict[str, Any]] = None, json: Any = None) -> httpx.Response:
        refreshed = False
        for attempt in range(MAX_RETRIES + 1):
            headers = {"Authorization": f"Bearer {self._access_token()}", "Accept": "application/json",
                       "X-EBAY-C-MARKETPLACE-ID": self._config.marketplace}
            response: Optional[httpx.Response] = None
            try:
                with self._http() as http:
                    response = http.request(method, self._config.api_base + path, params=params, json=json, headers=headers)
            except httpx.HTTPError as exc:
                if attempt >= MAX_RETRIES:
                    raise EbayAPIError(f"eBay is unreachable ({type(exc).__name__}).", retryable=True) from exc
                self._sleep(self._delay(None, attempt))
                continue
            if response.status_code == 401 and not refreshed:
                refreshed = True
                self._access_token(force=True)
                continue
            if response.status_code == 401:
                raise EbayAuthError("eBay refused the access token.", 401)
            if response.status_code == 429 or response.status_code >= 500:
                if attempt >= MAX_RETRIES:
                    raise EbayAPIError(self._error_message(response), response.status_code, retryable=True)
                logger.warning("eBay answered HTTP %s on %s, retrying", response.status_code, path)
                self._sleep(self._delay(response, attempt))
                continue
            if response.status_code >= 400:
                raise EbayAPIError(self._error_message(response), response.status_code)
            return response
        raise EbayAPIError("eBay request failed.", retryable=True)  # pragma: no cover

    # ---- Sell Fulfillment API ------------------------------------------------------

    def iter_orders(self, created_since: str, statuses: str = "{NOT_STARTED|IN_PROGRESS}") -> Iterator[Dict[str, Any]]:
        """Orders created since the ISO-8601 instant, following the ``next`` pagination links lazily."""
        offset = 0
        for _ in range(MAX_PAGES):
            params = {"filter": f"creationdate:[{created_since}..],orderfulfillmentstatus:{statuses}",
                      "limit": PAGE_SIZE, "offset": offset}
            body = self._json(self._request("GET", f"{FULFILLMENT_PATH}/order", params=params))
            orders = body.get("orders") if isinstance(body, dict) else None
            for order in orders or []:
                yield order
            if not orders or not body.get("next"):
                return
            offset += len(orders)

    def get_order(self, order_id: str) -> Dict[str, Any]:
        body = self._json(self._request("GET", f"{FULFILLMENT_PATH}/order/{order_id}"))
        return body if isinstance(body, dict) else {}

    def create_shipping_fulfillment(self, order_id: str, line_item_ids: List[str], tracking_number: str, carrier: str,
                                    shipped_date: Optional[str] = None) -> str:
        """Marks the lines shipped with their tracking; returns eBay's fulfillment id (from the Location header)."""
        payload: Dict[str, Any] = {
            "lineItems": [{"lineItemId": line_id} for line_id in line_item_ids],
            "shippingCarrierCode": carrier, "trackingNumber": tracking_number,
        }
        if shipped_date:
            payload["shippedDate"] = shipped_date
        response = self._request("POST", f"{FULFILLMENT_PATH}/order/{order_id}/shipping_fulfillment", json=payload)
        return (response.headers.get("Location") or "").rstrip("/").rsplit("/", 1)[-1]
