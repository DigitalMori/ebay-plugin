"""Pulls eBay orders and hands them to the core marketplace port (SRP: the sync use case, no I/O of its own).

Idempotency is the core's: ``(source, reference)`` is unique, so overlapping windows and retries are harmless.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Protocol

from app.core.exceptions import BusinessRuleViolationError, DomainValidationError
from app.plugins.ebay.errors import EbayAPIError, OrderSkipped
from app.plugins.ebay.mapper import to_external_order
from app.services.marketplace.models import ExternalOrder, ImportResult, UnmatchedSkuError

logger = logging.getLogger(__name__)

DEFAULT_LOOKBACK_DAYS = 30
OVERLAP = timedelta(minutes=10)      # re-read a little of the previous window: the import is idempotent
MAX_CURSOR_LAG = timedelta(days=14)  # an order stuck on an unknown SKU holds the cursor back at most this long


class IOrderSource(Protocol):
    def iter_orders(self, created_since: str) -> Iterable[Dict[str, Any]]: ...


class IOrderImportPort(Protocol):
    def import_order(self, external: ExternalOrder) -> ImportResult: ...


class ISyncState(Protocol):
    def cursor(self) -> Optional[str]: ...
    def save(self, cursor: Optional[str], summary: Any) -> None: ...


@dataclass
class SyncSummary:
    imported: int = 0
    duplicates: int = 0
    skipped: int = 0
    unmatched: List[Dict[str, Any]] = field(default_factory=list)
    failed: List[Dict[str, str]] = field(default_factory=list)
    error: Optional[str] = None


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _parse(value: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


class EbayOrderImporter:
    def __init__(self, source: IOrderSource, port: IOrderImportPort, state: ISyncState,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 lookback_days: int = DEFAULT_LOOKBACK_DAYS):
        self._source, self._port, self._state, self._clock, self._lookback = source, port, state, clock, lookback_days

    def run(self, days: Optional[int] = None) -> SyncSummary:
        """One sync. ``days`` forces a fresh window of that many days (staff re-import after fixing SKUs)."""
        started = self._clock()
        since = iso(started - timedelta(days=days)) if days else (self._state.cursor() or iso(started - timedelta(days=self._lookback)))
        summary, held_back = SyncSummary(), []
        try:
            for raw in self._source.iter_orders(since):
                held = self._import_one(raw, summary)
                if held:
                    held_back.append(held)
        except EbayAPIError as exc:
            summary.error = str(exc)
            logger.warning("eBay order sync stopped: %s", exc)
        cursor = None if summary.error else self._next_cursor(started, held_back)
        self._state.save(cursor, summary)
        return summary

    def _import_one(self, raw: Dict[str, Any], summary: SyncSummary) -> Optional[datetime]:
        """Imports one order; returns its creation time when it must be looked at again on the next run."""
        reference = str(raw.get("orderId") or "?")
        created = _parse(raw.get("creationDate", ""))
        try:
            result = self._port.import_order(to_external_order(raw))
        except OrderSkipped:
            summary.skipped += 1
            return None
        except UnmatchedSkuError as exc:
            summary.unmatched.append({"reference": reference, "skus": exc.skus})
            return created
        except (DomainValidationError, BusinessRuleViolationError) as exc:
            summary.failed.append({"reference": reference, "error": str(exc)[:200]})
            return created
        except Exception:  # one bad order must never stop the batch
            logger.exception("eBay order %s could not be imported", reference)
            summary.failed.append({"reference": reference, "error": "Unexpected error, see the server log."})
            return created
        if result.duplicate:
            summary.duplicates += 1
        else:
            summary.imported += 1
        return None

    def _next_cursor(self, started: datetime, held_back: List[Optional[datetime]]) -> str:
        cursor = started - OVERLAP
        oldest = min((moment for moment in held_back if moment), default=None)
        if oldest is not None:
            cursor = max(min(cursor, oldest), started - MAX_CURSOR_LAG)
        return iso(cursor)
