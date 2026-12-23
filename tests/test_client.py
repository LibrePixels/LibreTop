"""Tests for the HTTP fetcher: timeouts, offline, bad JSON, bad payload.

Uses ``httpx.MockTransport`` so no real server is needed.
"""

from __future__ import annotations

import httpx
import pytest

from libretop.client import HttpxMetricsFetcher


def make_fetcher(handler) -> HttpxMetricsFetcher:
    fetcher = HttpxMetricsFetcher.__new__(HttpxMetricsFetcher)
    fetcher._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return fetcher


class TestFetcher:
    @pytest.mark.asyncio
    async def test_ok(self):
        payload = {"engine": {"model": "m"}, "live": {"state": "idle"}}

        def handler(request):
            assert request.url.path == "/metrics"
            return httpx.Response(200, json=payload)

        fetcher = make_fetcher(handler)
        result = await fetcher.fetch("http://x:8081", "strata")
        await fetcher.aclose()
        assert result.ok
        assert result.snapshot is not None
        assert result.snapshot.engine.model == "m"
        assert result.snapshot.server == "strata"

    @pytest.mark.asyncio
    async def test_timeout_is_offline_kind(self):
        def handler(request):
            raise httpx.TimeoutException("timed out")

        fetcher = make_fetcher(handler)
        result = await fetcher.fetch("http://x:8081")
        await fetcher.aclose()
        assert not result.ok
        assert result.error is not None
        assert result.error.kind == "timeout"

    @pytest.mark.asyncio
    async def test_connect_error_is_offline(self):
        def handler(request):
            raise httpx.ConnectError("refused")

        fetcher = make_fetcher(handler)
        result = await fetcher.fetch("http://x:8081")
        await fetcher.aclose()
        assert not result.ok
        assert result.error.kind == "offline"

    @pytest.mark.asyncio
    async def test_bad_json(self):
        def handler(request):
            return httpx.Response(200, text="{not valid json")

        fetcher = make_fetcher(handler)
        result = await fetcher.fetch("http://x:8081")
        await fetcher.aclose()
        assert not result.ok
        assert result.error.kind == "bad_json"

    @pytest.mark.asyncio
    async def test_bad_payload_root(self):
        def handler(request):
            return httpx.Response(200, json=["not", "a", "dict"])

        fetcher = make_fetcher(handler)
        result = await fetcher.fetch("http://x:8081")
        await fetcher.aclose()
        assert not result.ok
        assert result.error.kind == "bad_payload"

    @pytest.mark.asyncio
    async def test_http_error_status(self):
        def handler(request):
            return httpx.Response(503, text="unavailable")

        fetcher = make_fetcher(handler)
        result = await fetcher.fetch("http://x:8081")
        await fetcher.aclose()
        assert not result.ok
        # a responding server with an error status is distinct from an
        # unreachable one ("offline") — the Servers screen tells them apart
        assert result.error.kind == "http_error"
        assert "503" in result.error.message

    @pytest.mark.asyncio
    async def test_url_join(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            return httpx.Response(200, json={})

        fetcher = make_fetcher(handler)
        await fetcher.fetch("http://x:8081/")  # trailing slash
        await fetcher.aclose()
        assert seen["url"] == "http://x:8081/metrics"

    @pytest.mark.asyncio
    async def test_full_flag_requests_the_whole_history(self):
        """``full=True`` asks for every request the server keeps (its 500
        record deque) via ``?requests=all``; the default stays the standard
        newest-12 endpoint."""
        seen = []

        def handler(request):
            seen.append(str(request.url))
            return httpx.Response(200, json={})

        fetcher = make_fetcher(handler)
        await fetcher.fetch("http://x:8081", "strata", full=True)
        await fetcher.fetch("http://x:8081", "strata")
        await fetcher.fetch("http://x:8081", "strata", full=False)
        await fetcher.aclose()
        assert seen == [
            "http://x:8081/metrics?requests=all",
            "http://x:8081/metrics",
            "http://x:8081/metrics",
        ]