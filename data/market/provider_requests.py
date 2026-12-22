"""SDK entry points. The host supplies a workspace policy, never credentials."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, TypeVar

_T = TypeVar("_T")
_RequestHandler = Callable[[str, Callable[[], Any]], Any]
# API scheduler threads and the request pool serve one workspace per process.
_handler: _RequestHandler | None = None


class ProviderRequestDeferred(RuntimeError):
    """No new I/O for this operation before the indicated instant."""

    def __init__(self, endpoint: str, reason: str, retry_at: datetime):
        self.endpoint = endpoint
        self.retry_at = retry_at
        self.reason = reason
        super().__init__(reason)


@contextmanager
def bind_provider_requests(handler: _RequestHandler) -> Iterator[None]:
    global _handler
    previous, _handler = _handler, handler
    try:
        yield
    finally:
        _handler = previous


def provider_call(
    operation: str, method: Callable[..., _T], /, *args: Any, **kwargs: Any
) -> _T:
    handler = _handler
    if handler is None:
        return method(*args, **kwargs)
    return handler(operation, lambda: method(*args, **kwargs))


def request_deferral(error: BaseException) -> ProviderRequestDeferred | None:
    """Adapters may wrap I/O failures to preserve their provider fallback contract."""
    cause: BaseException | None = error
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, ProviderRequestDeferred):
            return cause
        cause = cause.__cause__
    return None


@dataclass(frozen=True)
class RequestProgress:
    # A worker binds these to its exact leased range job. Direct reads and
    # independent observations never see another request's partial captures.
    read: Callable[[str], dict[str, Any] | None]
    save: Callable[[str, dict[str, Any]], None]


range_progress: ContextVar[RequestProgress | None] = ContextVar(
    "range_progress", default=None
)


def check_provider_request(endpoint: str) -> None:
    check = getattr(_handler, "check", None)
    if check is not None:
        check(endpoint)


def deprioritized_endpoints(endpoints: set[str]) -> frozenset[str]:
    """Read local transport health only when a managed handler is active."""
    reader = getattr(_handler, "deprioritized", None)
    return reader(endpoints) if callable(reader) else frozenset()


def daily_request_endpoints(descriptor, request) -> set[str]:
    return {
        f"{descriptor.upstream_group}.{cap.endpoint}"
        for cap in descriptor.daily_bar_capabilities
        if any(k.instrument_type in cap.instrument_types for k in request.instruments)
    }


def check_daily_requests(descriptor, request) -> None:
    if descriptor.upstream_group == "baostock":
        check_provider_request("baostock.login")
    for endpoint in sorted(daily_request_endpoints(descriptor, request)):
        check_provider_request(endpoint)


class BatchProgress:
    """Resume individual symbols in an unfinished batch of an exact job.

    Reused frames pass through the normal parser. A multi-attempt batch spans
    the first retained request through the actual last response.
    """

    def __init__(self, descriptor, started_at: datetime, *, sdk_version: str = ""):
        self.started_at = started_at
        self._now = started_at
        self._key = f"response:{descriptor.provider}:{descriptor.adapter_version}:{sdk_version}:"
        self._progress = range_progress.get()

    def read(self, symbol: str) -> dict[str, Any] | None:
        if self._progress is None:
            return None
        saved = self._progress.read(self._key + symbol)
        if not saved:
            return None
        stamp = datetime.fromisoformat(saved["started_at"])
        if stamp > self._now:
            raise ValueError("market_range_progress_from_future")
        if self._now - stamp >= timedelta(days=1):
            return None
        self.started_at = min(stamp, self.started_at)
        return saved["response"]

    def save(self, symbol: str, response: dict[str, Any]) -> None:
        if self._progress is not None:
            self._progress.save(
                self._key + symbol,
                {"started_at": self._now.isoformat(), "response": response},
            )
