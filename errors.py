from app.core.exceptions import BusinessRuleViolationError


class EbayNotConfiguredError(BusinessRuleViolationError):
    pass


class EbayAPIError(Exception):
    """A failed eBay API call. ``retryable`` is True for throttling and server errors that outlasted the retries."""

    def __init__(self, message: str, status_code: int = 0, retryable: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class EbayAuthError(EbayAPIError):
    """The refresh token or the application keys were refused: staff must reconnect the account."""


class OrderSkipped(Exception):
    """An eBay order that must not become a ZenShop order (unpaid, cancelled, refunded...)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason
