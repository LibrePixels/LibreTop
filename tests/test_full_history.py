"""Full-history fetch (``GET /metrics?requests=all``) tests.

Covers: the full-fetch triggers (first connection, server switch and
switch-back, restart, outage recovery, endpoint change), compatibility with
servers that reject or ignore the parameter (standard response retained, no
infinite full retries), the 500-record buffer bound and overlap dedup,
Monitor Session stat correctness, per-server isolation, and the Requests /
History / Cache screens initialized from a full history. All HTTP is mocked;
no inference is performed and the repository config is never touched.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from textual.widgets import DataTable

from libretop.app import StrataMonitor
from libretop.client import FetchResult
from libretop.config import MonitorConfig, ServerConfig
from libretop.history import FetchError, ServerSession, SessionStore
from libretop.models import (
    EngineInfo,
    MetricsSnapshot,
    RequestRecord,
    Totals,
)
from libretop.screens.requests_screen import RequestsView

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "strata_metrics.json").read_text())

URL_A = "http://127.0.0.1:8081"  # the fetcher appends /metrics itself


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def rec(rid: str = "r1", **kw) -> RequestRecord:
    return RequestRecord(id=rid, **kw)


def records(n: int, prefix: str = "r", decode: float = 100.0, hit: float = 0.5,
            time_base: float = 1000.0) -> list:
    """``n`` request records, newest first (``{prefix}0000`` is the newest).

    Every record carries the fields the detail panel and the cache rings read,
    so a seeded buffer renders a complete table and seeds the per-request
    cache series. ``time_base`` shifts the whole batch to newer server times
    (a batch appended after a seed must be newer than it).
    """
    out = []
    for i in range(n):
        out.append(
            rec(
                f"{prefix}{i:04d}",
                decode_tok_s=decode,
                hit_rate=hit,
                reused=10,
                prompt_tokens=100,
                prompt_total=100,
                prompt_read=90,
                prompt_ms=1000.0,
                output_tokens=50,
                duration_s=1.5,
                first_engine_token_s=0.1,
                drafts_accepted=3,
                drafts_offered=5,
                finish="stop",
                time=time_base - i * 30.0,
            )
        )
    return out


def snap(requests=None, gen: int = 1, time: float = 1000.0,
         totals_requests: int | None = None, kept: int | None = None) -> MetricsSnapshot:
    s = MetricsSnapshot(server="s")
    s.time = time
    s.engine = EngineInfo(gen=gen, model="m1")
    s.totals = Totals(requests=totals_requests)
    if requests:
        s.requests = requests
    s.requests_kept = kept if kept is not None else (len(requests) if requests else 0)
    return s


def ok(requests=None, **kw) -> FetchResult:
    return FetchResult(snapshot=snap(requests=requests, **kw), raw={})


class FetchRecorder:
    """Mock fetcher recording every call; ``standard``/``full`` answer.

    Either may be a :class:`FetchResult` or a zero-arg callable returning one
    (so a test can flip the served snapshot between ticks). ``None`` answers
    an offline error. The call list ``(url, server, full)`` is the assertion
    surface for the trigger logic.
    """

    def __init__(self, standard=None, full=None):
        self.standard = standard
        self.full = full
        self.calls: list[tuple[str, str, bool]] = []

    @staticmethod
    def _resolve(value):
        return value() if callable(value) else value

    async def fetch(self, url, server="", full=False):
        self.calls.append((url, server, full))
        result = self._resolve(self.full if full else self.standard)
        if result is None:
            return FetchResult(error=FetchError("offline", "not scripted"))
        return result

    async def aclose(self):
        pass


def make_app(tmp_path, fetcher, servers=None, default="strata"):
    if servers is None:
        servers = {"strata": ServerConfig("strata", "Strata", "http://127.0.0.1:8081")}
    cfg = MonitorConfig(
        servers=servers,
        default_server=default,
        refresh_interval=30.0,  # wake-driven: ticks only on refresh_now()
    )
    return StrataMonitor(config=cfg, fetcher=fetcher, config_path=tmp_path / "config.toml")


async def first_tick(app):
    """The poll loop's first iteration runs immediately on mount."""
    await asyncio.sleep(0.05)


async def tick(app):
    """Run exactly one more poll-loop iteration (wake-driven)."""
    app.refresh_now()
    await asyncio.sleep(0.05)


def full_calls(recorder, server=None):
    return [c for c in recorder.calls if c[2] and (server is None or c[1] == server)]


# ---------------------------------------------------------------------------
# full-fetch triggers (poll loop)
# ---------------------------------------------------------------------------


class TestFullFetchTriggers:
    @pytest.mark.asyncio
    async def test_first_connection_fetches_full_then_standard(self, tmp_path):
        rec = FetchRecorder(standard=ok(records(12), kept=500),
                            full=ok(records(500), kept=500))
        app = make_app(tmp_path, rec)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert rec.calls[0] == (URL_A, "strata", True)  # full first
            await tick(app)
            await tick(app)
            assert [c[2] for c in rec.calls] == [True, False, False]
            # the full answer seeded the whole buffer
            session = app.sessions.get("strata")
            assert len(session.request_records) == 500

    @pytest.mark.asyncio
    async def test_switch_to_other_server_fetches_full(self, tmp_path):
        rec = FetchRecorder(standard=ok(records(12), kept=500),
                            full=ok(records(500), kept=500))
        app = make_app(tmp_path, rec, servers={
            "a": ServerConfig("a", "A", "http://a:8081"),
            "b": ServerConfig("b", "B", "http://b:8082"),
        }, default="a")
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert full_calls(rec, "a")  # a seeded on first connection
            app.cycle_server()           # -> b becomes the watched server
            await asyncio.sleep(0.05)
            assert full_calls(rec, "b")  # b's first poll is full
            # both histories coexist, isolated
            assert len(app.sessions.get("a").request_records) == 500
            assert len(app.sessions.get("b").request_records) == 500

    @pytest.mark.asyncio
    async def test_switch_back_fetches_full_again(self, tmp_path):
        """Returning to a previously watched server catches up: it may have
        finished requests while the other one was watched."""
        rec = FetchRecorder(standard=ok(records(12), kept=500),
                            full=ok(records(500), kept=500))
        app = make_app(tmp_path, rec, servers={
            "a": ServerConfig("a", "A", "http://a:8081"),
            "b": ServerConfig("b", "B", "http://b:8082"),
        }, default="a")
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            app.cycle_server()           # -> b
            await asyncio.sleep(0.05)
            app.cycle_server()           # -> back to a
            await asyncio.sleep(0.05)
            a_fulls = full_calls(rec, "a")
            assert len(a_fulls) == 2, "switch-back must re-fetch a in full"

    @pytest.mark.asyncio
    async def test_restart_fetches_full_again(self, tmp_path):
        gen = {"v": 1}
        rec = FetchRecorder(
            standard=lambda: ok(records(12), kept=500, gen=gen["v"]),
            full=lambda: ok(records(500), kept=500, gen=gen["v"]),
        )
        app = make_app(tmp_path, rec)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            session = app.sessions.get("strata")
            assert session.engine_gen == 1
            assert len(session.request_records) == 500
            gen["v"] = 2
            await tick(app)              # standard gen2 -> restart detected
            assert session.restarts == 1
            assert len(session.request_records) == 12  # reset, reseeded by poll
            await tick(app)              # full -> the new instance's history
            assert len(full_calls(rec)) == 2
            assert session.engine_gen == 2
            assert len(session.request_records) == 500

    @pytest.mark.asyncio
    async def test_outage_recovery_fetches_full_and_catches_up(self, tmp_path):
        """After a connection outage the next successful fetch is full —
        requests that finished during the outage must not be lost."""
        caught = {"reqs": records(12)}
        down = FetchResult(error=FetchError("offline", "refused"))
        fr = FetchRecorder(
            standard=ok(records(12), kept=500),
            full=lambda: ok(caught["reqs"], kept=len(caught["reqs"])),
        )
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            session = app.sessions.get("strata")
            assert len(session.request_records) == 12
            fr.standard = down                      # the server goes down
            await tick(app)
            assert session.last_error is not None
            caught["reqs"] = [rec("missed", finish="stop")] + records(12)
            fr.standard = ok(records(12), kept=500)  # it comes back
            await tick(app)
            # the recovery tick fetched in full and caught the missed request
            assert fr.calls[-1][2] is True
            ids = {r.id for r in session.request_records}
            assert "missed" in ids

    @pytest.mark.asyncio
    async def test_endpoint_change_fetches_full(self, tmp_path):
        rec = FetchRecorder(standard=ok(records(12), kept=500),
                            full=ok(records(500), kept=500))
        app = make_app(tmp_path, rec)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert len(app.sessions.get("strata").request_records) == 500
            app.update_server("strata", "Strata", "10.0.0.9", "9100")
            # the old history is gone: the session was dropped and the state
            # refresh started a fresh, empty one
            assert len(app.sessions.get("strata").request_records) == 0
            await asyncio.sleep(0.05)                # wake -> poll the new endpoint
            new_url_calls = [c for c in rec.calls if "10.0.0.9:9100" in c[0]]
            assert new_url_calls, "the new endpoint must be polled"
            assert new_url_calls[0][2] is True, "and fetched in full (fresh session)"
            assert len(app.sessions.get("strata").request_records) == 500

    @pytest.mark.asyncio
    async def test_rejecting_server_falls_back_and_stops(self, tmp_path):
        """A server answering 404 to ?requests=all: the same tick falls back
        to the standard endpoint (polling never stalls). An HTTP error carries
        no evidence about support (A-02: only a successful-but-ignored full
        response does), so the retries are *bounded* instead of permanent —
        after the budget the server settles into standard-only polling."""
        rec = FetchRecorder(
            standard=ok(records(12), kept=500),
            full=FetchResult(error=FetchError("http_error", "HTTP 404")),
        )
        app = make_app(tmp_path, rec)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            # tick 1: full attempt, then the standard fallback — both in one tick
            assert rec.calls == [(URL_A, "strata", True), (URL_A, "strata", False)]
            session = app.sessions.get("strata")
            assert session.last_snapshot is not None  # polling kept working
            assert "strata" not in app._full_unsupported  # 404 is transient (A-02)
            for _ in range(6):
                await tick(app)
            # bounded retries, then standard-only — never a per-tick full fetch
            assert len(full_calls(rec)) <= 3
            assert session.last_snapshot is not None

    @pytest.mark.asyncio
    async def test_ignored_parameter_detected_and_stops(self, tmp_path):
        """A server that answers 200 to ?requests=all but sends the standard
        newest-12 while keeping 500: detected via requests_kept, compatibility
        kept (the 12 seed the buffer), no further full attempts."""
        std = ok(records(12), kept=500)
        rec = FetchRecorder(standard=std, full=ok(records(12), kept=500))
        app = make_app(tmp_path, rec)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert "strata" in app._full_unsupported
            session = app.sessions.get("strata")
            assert len(session.request_records) == 12  # compatible seeding
            await tick(app)
            assert [c[2] for c in rec.calls] == [True, False]

    @pytest.mark.asyncio
    async def test_test_connection_uses_standard_endpoint(self, tmp_path):
        rec = FetchRecorder(standard=ok(records(12), kept=500),
                            full=ok(records(500), kept=500))
        app = make_app(tmp_path, rec)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            rec.calls.clear()
            result = await app.test_connection("strata")
            assert result.ok
            assert rec.calls == [(URL_A, "strata", False)]


# ---------------------------------------------------------------------------
# buffer: seeding, bound, dedup, stats, isolation
# ---------------------------------------------------------------------------


class TestRequestBuffer:
    def test_seed_500_records(self):
        s = ServerSession("s")
        s.observe(snap(requests=records(500), kept=500))
        assert len(s.request_records) == 500
        assert len(s.request_history) == 500
        # stored oldest first; the display reverses it
        assert s.request_records[0].id == "r0499"
        assert s.request_records[-1].id == "r0000"

    def test_buffer_capped_at_500(self):
        s = ServerSession("s")
        s.observe(snap(requests=records(500), kept=500))
        # a newer batch of 100 arrives (time_base far ahead of the seed)
        s.observe(snap(requests=records(100, prefix="n", time_base=20000.0), kept=500))
        assert len(s.request_records) == 500
        # the 100 oldest (r0499..r0400) were dropped, the newest survive
        assert s.request_records[0].id == "r0399"
        assert s.request_records[-1].id == "n0000"
        assert len(s.request_history) == 500

    def test_overlap_dedup_no_duplicates(self):
        s = ServerSession("s")
        s.observe(snap(requests=records(500), kept=500))
        # a standard poll's newest 12 are the tail of the seeded history
        s.observe(snap(requests=records(12), kept=500))
        assert len(s.request_records) == 500
        # one genuinely new request appends exactly once
        s.observe(snap(requests=[rec("fresh", finish="stop")] + records(12), kept=500))
        ids = [r.id for r in s.request_records]
        assert len(ids) == len(set(ids)), "duplicate request ids in the buffer"
        assert "fresh" in ids
        assert len(ids) == 500  # bound holds (oldest dropped)

    def test_monitor_session_stats_ignore_seeded_history(self):
        """Seeded history must not count as session work — Monitor Session
        stats stay counter-based (server totals minus baseline)."""
        s = ServerSession("s")
        s.observe(snap(requests=records(500), kept=500, totals_requests=500))
        assert s.session_totals()["requests"] == 0
        # the server counter moves -> the delta is exactly the new work
        s.observe(snap(requests=records(500), kept=500, totals_requests=505))
        assert s.session_totals()["requests"] == 5

    def test_servers_are_isolated(self):
        store = SessionStore()
        a = store.get("a")
        b = store.get("b")
        a.observe(snap(requests=records(500), kept=500))
        b.observe(snap(requests=records(10, prefix="b"), kept=10))
        assert len(a.request_records) == 500
        assert len(b.request_records) == 10
        assert all(r.id.startswith("b") for r in b.request_records)
        assert not any(r.id.startswith("b") for r in a.request_records)

    def test_restart_clears_records_and_history(self):
        s = ServerSession("s")
        s.observe(snap(requests=records(500), kept=500, gen=1))
        event = s.observe(snap(requests=[], gen=2))
        assert event == "restart"
        assert len(s.request_records) == 0
        assert len(s.request_history) == 0

    def test_time_rings_keep_history_capacity(self):
        """The time-based rings (CC usage, cache events, live samples) stay
        bounded by history_capacity — the per-request bump must not touch
        them."""
        s = ServerSession("s", history_capacity=50)
        for i in range(80):
            s.observe(
                snap(requests=[rec(f"r{i}", finish="stop")], kept=80),
                mono=float(i),
            )
        assert len(s.cc_usage_ring) <= 50
        assert len(s.cc_parks_ring) <= 50
        assert len(s.decode_ring) <= 50
        # the per-request series use request_capacity (default 500)
        assert len(s.request_records) == 80


# ---------------------------------------------------------------------------
# screens initialized from a full history
# ---------------------------------------------------------------------------


class TestScreensWithFullHistory:
    @pytest.mark.asyncio
    async def test_requests_table_paged_reaches_oldest_request(self, tmp_path):
        """The 500-request buffer is *paged*, not scrolled: one page of rows
        at a time, the oldest request reachable on the last page."""
        rec = FetchRecorder(standard=ok(records(12), kept=500),
                            full=ok(records(500), kept=500))
        app = make_app(tmp_path, rec)
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            app.screen.show_view("requests")
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            table = app.screen.query_one("#req-table", DataTable)
            view = app.screen.query_one("#view-requests", RequestsView)
            rpp = view._rows_per_page(table)
            pages = -(-500 // rpp)
            # one page of rows, the table fits exactly (no scrollbar)
            assert table.row_count == rpp
            assert table.virtual_size.height <= table.container_size.height
            # newest on top of page one
            assert str(list(table._data.keys())[0].value) == "r0000"
            # jump to the last page and select the oldest request
            view.page_step(pages - 1)
            await pilot.pause()
            await pilot.pause()
            assert view._page == pages - 1
            last_rows = 500 - (pages - 1) * rpp
            assert table.row_count == last_rows
            table.move_cursor(row=last_rows - 1)
            await pilot.pause()
            await pilot.pause()
            title = app.screen.query_one("#req-detail-title").render().plain
            assert "r0499" in title

    @pytest.mark.asyncio
    async def test_page_and_selection_survive_unchanged_poll(self, tmp_path):
        rec = FetchRecorder(standard=ok(records(12), kept=500),
                            full=ok(records(500), kept=500))
        app = make_app(tmp_path, rec)
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            app.screen.show_view("requests")
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            table = app.screen.query_one("#req-table", DataTable)
            view = app.screen.query_one("#view-requests", RequestsView)
            view.page_step(2)  # browse an older page
            await pilot.pause()
            await pilot.pause()
            assert view._page == 2
            table.move_cursor(row=3)
            await pilot.pause()
            await pilot.pause()
            page, row = view._page, table.cursor_coordinate.row
            selected = view._rendered[row].id
            # an unchanged poll must not rebuild or move the view
            app._apply_current()
            await pilot.pause()
            await pilot.pause()
            assert view._page == page, "unchanged data must keep the page"
            assert table.cursor_coordinate.row == row, "unchanged data must keep the selection"
            assert view._rendered[table.cursor_coordinate.row].id == selected

    @pytest.mark.asyncio
    async def test_overview_recent_requests_still_12(self, tmp_path):
        """The overview's Recent Requests keeps its 12-row limit even with
        500 requests in the local buffer."""
        rec = FetchRecorder(standard=ok(records(12), kept=500),
                            full=ok(records(500), kept=500))
        app = make_app(tmp_path, rec)
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            await pilot.pause()
            await pilot.pause()
            table = app.screen.query_one("#ov-table", DataTable)
            assert table.row_count == 12
            assert len(app.sessions.get("strata").request_records) == 500

    @pytest.mark.asyncio
    async def test_history_and_cache_charts_initialized(self, tmp_path):
        """The PER REQ charts and the per-request cache rings start filled
        with the real seeded history (up to 500) — nothing invented."""
        rec = FetchRecorder(standard=ok(records(12), kept=500),
                            full=ok(records(500), kept=500))
        app = make_app(tmp_path, rec)
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            session = app.sessions.get("strata")
            assert len(session.request_history) == 500
            app.screen.show_view("history")
            await pilot.pause()
            await pilot.pause()
            chart = app.screen.query_one("#hist-chart-decode-graph")
            assert len(chart._series) == 500
            # the per-request cache rings are seeded from the same history
            assert len(session.expert_hit_ring) == 500
            assert len(session.prefix_reuse_ring) == 500
            # the time-based rings are NOT seeded from history (no fabrication)
            assert len(session.cc_usage_ring) == 0

    @pytest.mark.asyncio
    async def test_prefill_backfill_not_polluted_by_seeded_history(self, tmp_path):
        """The first observation only baselines the request list — seeded
        (historical) requests never land in the overview PREFILL timeline."""
        rec = FetchRecorder(standard=ok(records(12), kept=500),
                            full=ok(records(500), kept=500))
        app = make_app(tmp_path, rec)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            session = app.sessions.get("strata")
            assert len(session._backfilled_prefills) == 0
            assert session._prefill_baselined