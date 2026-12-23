"""Async HTTP client for ``/metrics``.

A single :class:`MetricsFetcher` wraps one ``httpx.AsyncClient`` (keep-alive
connection reuse) and turns every outcome into a :class:`FetchResult` —
callers never see exceptions. The fetch is awaited sequentially by the app's
poll loop, so requests can never overlap.
"""

from __future__ import annotations

import json
from typing import Protocol

import httpx

from .history import FetchError
from .models import MetricsSnapshot, parse_metrics

# A-11: hard cap on one /metrics response, enforced *while loading* (decoded
# bytes as they arrive — never trusting Content-Length alone). 10 MiB is far
# above any genuine answer (the full 500-record history is a few hundred KB)
# and protects the monitor from a broken or hostile endpoint exhausting
# memory. An oversized answer is a normal transient error (``response_too_large``)
# — it never crashes the poll loop and never disables full history (A-02).
MAX_RESPONSE_BYTES = 10 * 1024 * 1024


class FetchResult:
    """Outcome of one ``/metrics`` fetch."""

    __slots__ = ("snapshot", "error", "raw")

    def __init__(
        self,
        snapshot: MetricsSnapshot | None = None,
        error: FetchError | None = None,
        raw: object | None = None,
    ) -> None:
        self.snapshot = snapshot
        self.error = error
        self.raw = raw

    @property
    def ok(self) -> bool:
        return self.error is None and self.snapshot is not None


# A-07 (tightened by B-02): root keys a Strata / XeStrata ``/metrics`` answer
# carries, with the data type each one must have. A payload counts as a
# compatible metrics response only when it is a JSON object holding at least
# one of these keys *with its expected type* — valid JSON from an unrelated
# service ({"status": "ok"}), an empty object, a bare timestamp, or a right
# key with a wrong value ({"history": null}, {"hardware": "x"}) is rejected
# as ``bad_payload``, so Test connection never calls a foreign HTTP endpoint
# a compatible server. Optional sub-metrics may be missing (the parser is
# defensive); no field specific to a single engine version is ever required.
METRICS_ROOT_TYPES = {
    "engine": dict,
    "live": dict,
    "totals": dict,
    "requests": list,
    "conversation_cache": dict,
    "hardware": dict,
    "hardware_static": dict,
    "history": dict,
}


def is_metrics_payload(payload: object) -> bool:
    """True when *payload* has the recognizable structure of a Strata /
    XeStrata metrics answer (A-07; B-02: root-key types are checked too)."""
    return isinstance(payload, dict) and any(
        isinstance(payload.get(key), typ) for key, typ in METRICS_ROOT_TYPES.items()
    )


class MetricsFetcher(Protocol):
    async def fetch(self, url: str, server: str = "", full: bool = False) -> FetchResult: ...
    async def aclose(self) -> None: ...


class HttpxMetricsFetcher:
    """Default fetcher backed by a persistent ``httpx.AsyncClient``."""

    def __init__(self, timeout: float = 2.0, connect_timeout: float = 1.0) -> None:
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(connect_timeout, timeout)),
            follow_redirects=False,
            headers={"Accept": "application/json"},
        )

    async def fetch(self, url: str, server: str = "", full: bool = False) -> FetchResult:
        metrics_url = url.rstrip("/") + "/metrics"
        if full:
            # The server keeps the last 500 finished requests in a bounded
            # deque; ``?requests=all`` returns every one (the default answer
            # carries only the newest 12). A server that does not know the
            # parameter answers with the standard response — the app detects
            # that (fewer requests than ``requests_kept``) and stops asking.
            metrics_url += "?requests=all"
        try:
            async with self._client.stream("GET", metrics_url) as response:
                if response.status_code != 200:
                    # a responding server that rejects the request — distinct
                    # from an unreachable one ("offline") so the Servers screen
                    # can tell "down" from "wrong endpoint / HTTP error"
                    return FetchResult(
                        error=FetchError("http_error", f"HTTP {response.status_code}"),
                    )
                # A-11: count decoded bytes while they stream in; the early
                # return leaves the context manager, which closes the stream.
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:
                        return FetchResult(
                            error=FetchError(
                                "response_too_large",
                                "response exceeds the "
                                f"{MAX_RESPONSE_BYTES // (1024 * 1024)} MiB limit",
                            )
                        )
                    chunks.append(chunk)
                body = b"".join(chunks)
        except httpx.TimeoutException:
            return FetchResult(error=FetchError("timeout", "request timed out"))
        except httpx.HTTPError as exc:
            return FetchResult(error=FetchError("offline", str(exc)))
        except Exception as exc:  # noqa: BLE001 - never let the poll loop die
            return FetchResult(error=FetchError("offline", f"{type(exc).__name__}: {exc}"))

        try:
            payload = json.loads(body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return FetchResult(error=FetchError("bad_json", "response is not valid JSON"))
        if not isinstance(payload, dict):
            return FetchResult(error=FetchError("bad_payload", "JSON root is not an object"))
        if not is_metrics_payload(payload):
            # valid JSON, but not a Strata/XeStrata metrics answer (A-07)
            return FetchResult(
                error=FetchError(
                    "bad_payload",
                    "response is not a recognized Strata/XeStrata metrics payload",
                )
            )
        return FetchResult(snapshot=parse_metrics(payload, server=server), raw=payload)

    async def aclose(self) -> None:
        await self._client.aclose()