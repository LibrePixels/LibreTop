"""Requests-screen revision tests.

Covers the reworked layout at the priority size 102x50 (full column set
without horizontal scrolling, table getting the vertical space, compact
multi-column detail), the Status -> Finish rename with its colour semantics,
the responsive column tiers, selection/scroll behaviour across refreshes,
empty history, missing metrics and large values. Synthetic/stored data only —
no inference is performed.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest
from textual.widgets import DataTable

from libretop import derived as d
from libretop.app import StrataMonitor
from libretop.client import FetchResult
from libretop.config import MonitorConfig, ServerConfig
from libretop.models import parse_metrics
from libretop.themes import MACCHIATO, MOCHA
from libretop.widgets import KvRow
from libretop.screens.requests_screen import REQ_FULL, RequestsView

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "strata_metrics.json").read_text())


class FakeFetcher:
    def __init__(self, raw=None):
        self.raw = raw if raw is not None else FIXTURE

    async def fetch(self, url, server="", full=False):
        return FetchResult(snapshot=parse_metrics(self.raw, server=server), raw=self.raw)

    async def aclose(self):
        pass


def make_app(fetcher=None) -> StrataMonitor:
    cfg = MonitorConfig(
        servers={"strata": ServerConfig("strata", "Strata", "http://127.0.0.1:8081")},
        default_server="strata",
    )
    return StrataMonitor(config=cfg, fetcher=fetcher or FakeFetcher())


def screen_text(app) -> str:
    return "\n".join(s.text for s in app.screen._compositor.render_strips())


def headers(table: DataTable) -> list[str]:
    return [c.label.plain for c in table.columns.values()]


def row_cells(table: DataTable, row: int = 0) -> list:
    """Cell values of one rendered row, in column order."""
    row_keys = list(table._data.keys())
    col_keys = list(table.columns.keys())
    return [table._data[row_keys[row]][ck] for ck in col_keys]


def single_request_raw(**overrides) -> dict:
    """The stored capture reduced to one request with field overrides."""
    raw = copy.deepcopy(FIXTURE)
    rec = dict(FIXTURE["requests"][0])
    rec.update(overrides)
    raw["requests"] = [rec]
    return raw


def bulk_requests_raw(n: int = 40) -> dict:
    raw = copy.deepcopy(FIXTURE)
    base = FIXTURE["requests"][0]
    reqs = []
    for i in range(n):
        r = dict(base)
        r["id"] = f"bulk-{i:03d}"
        r["time"] = FIXTURE["time"] - i * 30.0
        reqs.append(r)
    raw["requests"] = reqs
    return raw


async def open_requests(app, pilot):
    await pilot.pause()
    await pilot.pause()
    await pilot.pause()
    app.screen.show_view("requests")
    await pilot.pause()
    await pilot.pause()
    return app.screen.query_one("#req-table", DataTable)


class TestRequestsTableLayout:
    """The table must use the available space: every column visible without
    horizontal scrolling at the priority size, responsive tiers below it."""

    @pytest.mark.parametrize(
        "size,expected_cols",
        [((80, 35), 7), ((102, 50), 10), ((120, 60), 10)],
    )
    @pytest.mark.asyncio
    async def test_no_horizontal_scroll_at_any_size(self, size, expected_cols):
        app = make_app()
        async with app.run_test(size=size) as pilot:
            table = await open_requests(app, pilot)
            assert len(table.columns) == expected_cols
            assert table.virtual_size.width <= table.container_size.width, (
                f"horizontal scrolling needed at {size}: "
                f"{table.virtual_size.width} > {table.container_size.width}"
            )
            assert table.scroll_x == 0

    @pytest.mark.asyncio
    async def test_full_tier_fits_102_exactly(self):
        """At 102x50 the ten columns fill the interior exactly: no dead
        space, no scroll (sum(widths) + 2*padding == 98)."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            table = await open_requests(app, pilot)
            assert headers(table) == [
                "Time", "Finish", "Gen", "Prompt", "Reuse", "Output",
                "tok/s", "TTFT", "MTP", "Duration",
            ]
            assert table.virtual_size.width == table.container_size.width == 98

    @pytest.mark.asyncio
    async def test_compact_tier_drops_least_critical_metrics(self):
        """80 columns: Gen/TTFT/MTP drop out (they remain in the detail),
        the rest stays readable without scrolling."""
        app = make_app()
        async with app.run_test(size=(80, 35)) as pilot:
            table = await open_requests(app, pilot)
            hs = headers(table)
            assert hs == ["Time", "Finish", "Prompt", "Reuse", "Output", "tok/s", "Dur"]
            for dropped in ("Gen", "TTFT", "MTP"):
                assert dropped not in hs

    @pytest.mark.asyncio
    async def test_table_gets_the_vertical_space(self):
        """Regression: the detail used to stretch over ~40 rows and squeeze
        the table to 4. Now the table takes the space and the detail is a
        compact block; all stored requests fit without vertical scrolling."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            table = await open_requests(app, pilot)
            assert table.region.height >= 30, table.region
            detail = app.screen.query_one("#req-panel-detail")
            assert detail.region.height <= 9, detail.region
            # all 11 stored requests + header visible at once
            assert table.row_count == 11
            assert table.virtual_size.height <= table.container_size.height

    @pytest.mark.asyncio
    async def test_resize_switches_tiers_immediately(self):
        app = make_app()
        async with app.run_test(size=(120, 60)) as pilot:
            table = await open_requests(app, pilot)
            assert len(table.columns) == 10
            await pilot.resize_terminal(80, 35)
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            assert len(table.columns) == 7
            assert table.virtual_size.width <= table.container_size.width
            await pilot.resize_terminal(102, 50)
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            assert len(table.columns) == 10
            assert table.virtual_size.width <= table.container_size.width


class TestRequestsValues:
    """Cell content: alignment, units, the Finish rename and colours,
    large values and missing metrics."""

    @pytest.mark.asyncio
    async def test_numeric_cells_right_aligned_time_left_aligned(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            table = await open_requests(app, pilot)
            hs = headers(table)
            toks = row_cells(table, 0)[hs.index("tok/s")]
            # right-aligned: leading padding, value at the end
            assert toks.startswith(" ") and toks.strip() == "154.9"
            time_cell = row_cells(table, 0)[hs.index("Time")]
            assert not time_cell.startswith(" ")  # left-aligned clock
            assert time_cell.rstrip() == d.fmt_clock(FIXTURE["requests"][0]["time"])

    @pytest.mark.asyncio
    async def test_finish_header_renamed_with_colour_semantics(self):
        """The column shows the finish_reason, not a success state: header
        'Finish'; stop green, length yellow (a benchmark limit is not an
        error)."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            table = await open_requests(app, pilot)
            hs = headers(table)
            assert "Finish" in hs and "Status" not in hs
            fi = hs.index("Finish")
            stop_cell = row_cells(table, 0)[fi]  # req-0001: stop
            assert stop_cell.plain == "stop"
            assert MOCHA["green"] in str(stop_cell.style)
            length_cell = row_cells(table, 3)[fi]  # req-0004: length
            assert length_cell.plain == "length"
            assert MOCHA["yellow"] in str(length_cell.style)

    @pytest.mark.asyncio
    async def test_overview_recent_requests_header_renamed(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            table = app.screen.query_one("#ov-table", DataTable)
            hs = headers(table)
            assert "Finish" in hs and "Status" not in hs

    @pytest.mark.asyncio
    async def test_finish_colours_follow_the_theme(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            table = await open_requests(app, pilot)
            fi = headers(table).index("Finish")
            await pilot.press("t")  # mocha -> macchiato
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            # the guard rebuilds the rows on a theme change, so the baked
            # colours follow the active theme
            table = app.screen.query_one("#req-table", DataTable)
            stop_cell = row_cells(table, 0)[fi]
            assert MACCHIATO["green"] in str(stop_cell.style)
            assert stop_cell.plain == "stop"

    @pytest.mark.asyncio
    async def test_large_values_and_long_finish_reason(self):
        raw = single_request_raw(
            id="big",
            finish="disconnect",
            output_tokens=1_234_567,
            prompt_tokens=12_345_678,
            prompt_total=12_345_678,
            decode_tok_s=1234.5,
            first_engine_token_s=123.45,
            duration_s=86_399.0,
        )
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            table = await open_requests(app, pilot)
            hs = headers(table)
            cells = row_cells(table, 0)
            assert cells[hs.index("Finish")].plain == "disconnect"  # fits width 10
            assert cells[hs.index("Output")].strip() == "1.23M"
            assert cells[hs.index("Prompt")].strip() == "12.35M"
            assert cells[hs.index("tok/s")].strip() == "1234.5"
            assert cells[hs.index("TTFT")].strip() == "123.45s"
            assert cells[hs.index("Duration")].strip() == "23h59m"
            # nothing truncated away
            for i, (_k, _label, width) in enumerate(REQ_FULL):
                assert len(str(cells[i])) <= width, (i, cells[i])

    @pytest.mark.asyncio
    async def test_missing_metrics_render_as_dash(self):
        raw = single_request_raw(
            id="bare",
            time=None,
            finish=None,
            gen=None,
            prompt_tokens=None,
            prompt_total=None,
            reused=None,
            prompt_read=None,
            output_tokens=None,
            decode_tok_s=None,
            first_engine_token_s=None,
            duration_s=None,
            drafts_offered=None,
            drafts_accepted=None,
            hit_rate=None,
            pcie_share=None,
            ram_blobs=None,
            file_blobs=None,
        )
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            table = await open_requests(app, pilot)
            assert table.row_count == 1
            cells = [str(c.plain if hasattr(c, "plain") else c) for c in row_cells(table, 0)]
            assert all("—" in c for c in cells), cells
            detail = app.screen
            assert detail.query_one("#rd-finish", KvRow)._value == "—"
            assert detail.query_one("#rd-prefill", KvRow)._value == "—"
            assert detail.query_one("#rd-blobs", KvRow)._value == "—/—"


class TestRequestsDetail:
    """The compact detail: selection, token distinction, prefill speed."""

    @pytest.mark.asyncio
    async def test_selection_updates_the_detail(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            table = await open_requests(app, pilot)
            table.move_cursor(row=2)
            await pilot.pause()
            await pilot.pause()
            title = app.screen.query_one("#req-detail-title").render().plain
            assert "req-0003" in title
            assert app.screen.query_one("#rd-finish", KvRow)._value == "stop"
            assert app.screen.query_one(
                "#rd-started", KvRow
            )._value == d.fmt_clock(FIXTURE["requests"][2]["time"])

    @pytest.mark.asyncio
    async def test_arrow_key_navigation_moves_the_detail(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            table = await open_requests(app, pilot)
            table.focus()
            await pilot.pause()
            await pilot.press("down")
            await pilot.pause()
            await pilot.pause()
            title = app.screen.query_one("#req-detail-title").render().plain
            assert "req-0002" in title

    @pytest.mark.asyncio
    async def test_token_breakdown_distinguishes_total_cache_processed(self):
        """req-0001: 13 719 total, 11 448 from cache, 2 271 processed —
        three distinct numbers in the detail."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_requests(app, pilot)
            rec = FIXTURE["requests"][0]
            assert app.screen.query_one("#rd-prompt-total", KvRow)._value == d.fmt_tokens(rec["prompt_total"])
            assert app.screen.query_one("#rd-cache", KvRow)._value == d.fmt_tokens(rec["reused"])
            assert app.screen.query_one("#rd-processed", KvRow)._value == d.fmt_tokens(rec["prompt_read"])
            values = {
                app.screen.query_one(sel, KvRow)._value
                for sel in ("#rd-prompt-total", "#rd-cache", "#rd-processed")
            }
            assert len(values) == 3, values

    @pytest.mark.asyncio
    async def test_prefill_speed_uses_processed_tokens_only(self):
        """req-0001: 2271 processed / 1.752 s = 1296 tok/s — the cache-served
        tokens must not enter the numerator (that would give ~7831)."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_requests(app, pilot)
            rec = FIXTURE["requests"][0]
            expected = d.fmt_num(rec["prompt_read"] / (rec["prompt_ms"] / 1000.0), 0)
            value = app.screen.query_one("#rd-prefill", KvRow)._value
            assert value == f"{expected} tok/s"
            inflated = d.fmt_num(rec["prompt_tokens"] / (rec["prompt_ms"] / 1000.0), 0)
            assert inflated not in value


class TestRequestsScrollAndRefresh:
    """Pagination replaces table scrolling: a page holds exactly the rows
    that fit, the table never scrolls, and updates keep the reader's place."""

    @pytest.mark.asyncio
    async def test_paged_table_never_scrolls_and_survives_refresh(self):
        app = make_app(fetcher=FakeFetcher(raw=bulk_requests_raw(40)))
        async with app.run_test(size=(102, 50)) as pilot:
            table = await open_requests(app, pilot)
            view = app.screen.query_one("#view-requests", RequestsView)
            # 40 requests over two pages; the table fits its page exactly
            assert table.row_count < 40
            assert table.virtual_size.height <= table.container_size.height
            view.page_step(1)
            await pilot.pause()
            await pilot.pause()
            assert view._page == 1
            assert table.row_count == 40 - view._rows_per_page(table)
            table.move_cursor(row=2)
            await pilot.pause()
            await pilot.pause()
            page, row = view._page, table.cursor_coordinate.row
            app._apply_current()  # simulate the next poll (data unchanged)
            await pilot.pause()
            await pilot.pause()
            assert view._page == page, "unchanged data must keep the page"
            assert table.cursor_coordinate.row == row, "unchanged data must keep the selection"

    @pytest.mark.asyncio
    async def test_new_request_appears_at_the_top(self):
        fetcher = FakeFetcher()
        app = make_app(fetcher=fetcher)
        async with app.run_test(size=(102, 50)) as pilot:
            table = await open_requests(app, pilot)
            assert table.row_count == 11
            raw2 = copy.deepcopy(FIXTURE)
            new_rec = dict(FIXTURE["requests"][0])
            new_rec["id"] = "req-new"
            new_rec["time"] = FIXTURE["time"] + 60.0
            raw2["requests"].insert(0, new_rec)
            fetcher.raw = raw2
            result = await fetcher.fetch("http://x", "strata")
            app.sessions.get("strata").observe(result.snapshot)
            app._apply_current()
            await pilot.pause()
            await pilot.pause()
            table = app.screen.query_one("#req-table", DataTable)
            assert table.row_count == 12
            first_key = str(list(table._data.keys())[0].value)
            assert first_key == "req-new"  # the newest stays on page one, on top
            # the previously selected request (row 0) survives the arrival: it
            # keeps the selection and the detail, shifted down one row
            title = app.screen.query_one("#req-detail-title").render().plain
            assert "req-0001" in title

    @pytest.mark.asyncio
    async def test_empty_history(self):
        raw = copy.deepcopy(FIXTURE)
        raw["requests"] = []
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            table = await open_requests(app, pilot)
            assert table.row_count == 0
            assert "No requests recorded." in screen_text(app)
            assert app.screen.query_one("#req-detail").styles.display == "none"

    @pytest.mark.asyncio
    async def test_both_themes_render_the_screen(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_requests(app, pilot)
            assert "REQUEST HISTORY" in screen_text(app)
            await pilot.press("t")  # macchiato
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            assert "REQUEST HISTORY" in screen_text(app)
            await pilot.press("t")  # back to mocha
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            assert "REQUEST HISTORY" in screen_text(app)

# ---------------------------------------------------------------------------
# pagination (replaces table scrolling)
# ---------------------------------------------------------------------------


def paged_app(tmp_path, raw, servers=None, fetcher=None):
    """A wake-driven app (the poll loop only ticks on demand) so the paging
    tests control every data change; the config lives in tmp_path."""
    cfg = MonitorConfig(
        servers=servers or {"strata": ServerConfig("strata", "Strata", "http://x:8081")},
        refresh_interval=30.0,
    )
    return StrataMonitor(
        config=cfg, fetcher=fetcher or FakeFetcher(raw=raw),
        config_path=tmp_path / "config.toml",
    )


async def first_tick(app):
    """The poll loop's first iteration runs immediately on mount."""
    await asyncio.sleep(0.05)


async def open_paged(app, pilot):
    await pilot.pause()
    await pilot.pause()
    app.screen.show_view("requests")
    await pilot.pause()
    await pilot.pause()
    await pilot.pause()
    return (
        app.screen.query_one("#req-table", DataTable),
        app.screen.query_one("#view-requests", RequestsView),
    )


class TestRequestsPaging:
    """The table is paged, not scrolled: the page holds exactly the rows that
    fit the real table height, a one-line pager navigates (keys + mouse), and
    data updates keep the reader's place."""

    # -- page sizes: 0 / 1 / 12 / 300 / 500 ----------------------------------

    @pytest.mark.asyncio
    async def test_zero_requests_empty_state_hides_pager(self, tmp_path):
        app = paged_app(tmp_path, bulk_requests_raw(0))
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            table, view = await open_paged(app, pilot)
            assert table.row_count == 0
            assert "No requests recorded." in screen_text(app)
            assert app.screen.query_one("#req-pager").styles.display == "none"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("count", [1, 12])
    async def test_single_page_for_small_histories(self, tmp_path, count):
        app = paged_app(tmp_path, bulk_requests_raw(count))
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            table, view = await open_paged(app, pilot)
            assert table.row_count == count
            assert view._page == 0
            info = app.screen.query_one("#req-pager-info").render().plain
            assert info == "Page 1/1"
            # both arrows dimmed + inert on a single page
            assert "-off" in app.screen.query_one("#req-pager-prev").classes
            assert "-off" in app.screen.query_one("#req-pager-next").classes
            await pilot.press("right")
            await pilot.pause()
            await pilot.pause()
            assert view._page == 0  # inert at the end

    @pytest.mark.asyncio
    @pytest.mark.parametrize("count", [300, 500])
    async def test_range_text_and_page_count(self, tmp_path, count):
        app = paged_app(tmp_path, bulk_requests_raw(count))
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            table, view = await open_paged(app, pilot)
            rpp = view._rows_per_page(table)
            pages = -(-count // rpp)
            assert table.row_count == min(count, rpp)
            rng = app.screen.query_one("#req-pager-range").render().plain
            assert rng == f"1–{min(count, rpp)} of {count}"
            info = app.screen.query_one("#req-pager-info").render().plain
            assert info == f"Page 1/{pages}"
            # first page: prev dimmed, next live
            assert "-off" in app.screen.query_one("#req-pager-prev").classes
            assert "-off" not in app.screen.query_one("#req-pager-next").classes

    # -- first / middle / last page, keys and mouse, detail everywhere --------

    @pytest.mark.asyncio
    async def test_pages_navigation_keys_and_mouse_with_detail(self, tmp_path):
        app = paged_app(tmp_path, bulk_requests_raw(500))
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            table, view = await open_paged(app, pilot)
            rpp = view._rows_per_page(table)
            pages = -(-500 // rpp)

            def row_id(row):
                return str(list(table._data.keys())[row].value)

            def detail_id():
                return app.screen.query_one("#req-detail-title").render().plain

            # --- first page: newest on top, detail on row 0
            assert row_id(0) == "bulk-000"
            assert "bulk-000" in detail_id()

            # --- keyboard: right/j = older, k/left = newer
            await pilot.press("right")
            await pilot.pause()
            await pilot.pause()
            assert view._page == 1
            assert row_id(0) == f"bulk-{rpp:03d}"
            await pilot.press("j")
            await pilot.pause()
            await pilot.pause()
            assert view._page == 2
            await pilot.press("k")
            await pilot.pause()
            await pilot.pause()
            assert view._page == 1
            await pilot.press("left")
            await pilot.pause()
            await pilot.pause()
            assert view._page == 0

            # --- mouse: click the arrows
            await pilot.click("#req-pager-next")
            await pilot.pause()
            await pilot.pause()
            assert view._page == 1
            await pilot.click("#req-pager-prev")
            await pilot.pause()
            await pilot.pause()
            assert view._page == 0

            # --- middle page: select a row, detail follows
            view.page_step((pages // 2))
            await pilot.pause()
            await pilot.pause()
            mid = view._page
            table.move_cursor(row=3)
            await pilot.pause()
            await pilot.pause()
            assert f"bulk-{mid * rpp + 3:03d}" in detail_id()

            # --- last page: select the oldest row, detail matches
            view.page_step(pages - 1 - mid)
            await pilot.pause()
            await pilot.pause()
            assert view._page == pages - 1
            last_rows = 500 - (pages - 1) * rpp
            assert table.row_count == last_rows
            table.move_cursor(row=last_rows - 1)
            await pilot.pause()
            await pilot.pause()
            assert "bulk-499" in detail_id()  # the oldest request
            # next arrow dimmed + inert at the last page
            assert "-off" in app.screen.query_one("#req-pager-next").classes
            await pilot.click("#req-pager-next")
            await pilot.pause()
            await pilot.pause()
            assert view._page == pages - 1

            # --- mouse row selection updates the detail
            table.move_cursor(row=0)
            await pilot.pause()
            await pilot.pause()
            # offset y=3 -> body row 2 (the header occupies y=0)
            await pilot.click("#req-table", offset=(5, 3))
            await pilot.pause()
            await pilot.pause()
            assert table.cursor_coordinate.row == 2
            assert f"bulk-{(pages - 1) * rpp + 2:03d}" in detail_id()

    @pytest.mark.asyncio
    async def test_up_down_select_within_page(self, tmp_path):
        app = paged_app(tmp_path, bulk_requests_raw(500))
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            table, view = await open_paged(app, pilot)
            table.focus()
            await pilot.press("down")
            await pilot.pause()
            await pilot.pause()
            assert table.cursor_coordinate.row == 1
            assert "bulk-001" in app.screen.query_one("#req-detail-title").render().plain
            await pilot.press("up")
            await pilot.press("up")
            await pilot.pause()
            await pilot.pause()
            assert table.cursor_coordinate.row == 0
            assert "bulk-000" in app.screen.query_one("#req-detail-title").render().plain

    # -- updates keep the reader's place --------------------------------------

    @pytest.mark.asyncio
    async def test_new_request_while_browsing_does_not_jump_to_page_one(self, tmp_path):
        fetcher = FakeFetcher(raw=bulk_requests_raw(500))
        app = paged_app(tmp_path, None, fetcher=fetcher)
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            table, view = await open_paged(app, pilot)
            view.page_step(2)
            await pilot.pause()
            await pilot.pause()
            table.move_cursor(row=4)
            await pilot.pause()
            await pilot.pause()
            selected = view._rendered[table.cursor_coordinate.row].id
            page_before = view._page
            # a brand-new request arrives; the buffer is at capacity, so the
            # oldest record is evicted as the new one is appended
            raw2 = copy.deepcopy(FIXTURE)
            base = FIXTURE["requests"][0]
            fresh = dict(base, id="fresh-1", time=FIXTURE["time"] + 60.0)
            old = [dict(base, id=f"bulk-{i:03d}", time=FIXTURE["time"] - i * 30.0)
                   for i in range(500)]
            raw2["requests"] = [fresh] + old
            raw2["requests_kept"] = 501
            fetcher.raw = raw2
            result = await fetcher.fetch("http://x")
            app.sessions.get("strata").observe(result.snapshot)
            app._apply_current()
            await pilot.pause()
            await pilot.pause()
            # the reader stays on their page; the selection follows the request
            assert view._page == page_before
            assert view._rendered[table.cursor_coordinate.row].id == selected
            assert selected in app.screen.query_one("#req-detail-title").render().plain
            # the newest request is on page one, on top
            view.page_step(-page_before)
            await pilot.pause()
            await pilot.pause()
            assert str(list(table._data.keys())[0].value) == "fresh-1"

    @pytest.mark.asyncio
    async def test_eviction_of_oldest_adjusts_page_and_selection(self, tmp_path):
        fetcher = FakeFetcher(raw=bulk_requests_raw(500))
        app = paged_app(tmp_path, None, fetcher=fetcher)
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            table, view = await open_paged(app, pilot)
            rpp = view._rows_per_page(table)
            pages = -(-500 // rpp)
            # browse to the last page and select the oldest request
            view.page_step(pages - 1)
            await pilot.pause()
            await pilot.pause()
            last_rows = 500 - (pages - 1) * rpp
            table.move_cursor(row=last_rows - 1)
            await pilot.pause()
            await pilot.pause()
            assert view._rendered[table.cursor_coordinate.row].id == "bulk-499"
            # a new request arrives: the buffer is full, bulk-499 is evicted
            raw2 = copy.deepcopy(FIXTURE)
            base = FIXTURE["requests"][0]
            fresh = dict(base, id="fresh-1", time=FIXTURE["time"] + 60.0)
            old = [dict(base, id=f"bulk-{i:03d}", time=FIXTURE["time"] - i * 30.0)
                   for i in range(500)]
            raw2["requests"] = [fresh] + old
            raw2["requests_kept"] = 501
            fetcher.raw = raw2
            result = await fetcher.fetch("http://x")
            app.sessions.get("strata").observe(result.snapshot)
            app._apply_current()
            await pilot.pause()
            await pilot.pause()
            # the evicted selection falls back to the page's newest row; the
            # page count is unchanged and the view stays valid
            assert "bulk-499" not in {r.id for r in app.sessions.get("strata").request_records}
            assert view._page <= pages - 1
            assert table.row_count > 0
            assert table.cursor_coordinate.row < table.row_count
            title = app.screen.query_one("#req-detail-title").render().plain
            assert "bulk-" in title  # a valid request is selected again

    # -- server switch / theme / resize ---------------------------------------

    @pytest.mark.asyncio
    async def test_server_switch_restarts_at_the_newest_page(self, tmp_path):
        cfg = MonitorConfig(
            servers={"strata": ServerConfig("strata", "Strata", "http://x:8081")},
            refresh_interval=30.0,
        )
        app = StrataMonitor(
            config=cfg, fetcher=FakeFetcher(raw=bulk_requests_raw(500)),
            config_path=tmp_path / "config.toml",
        )
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            table, view = await open_paged(app, pilot)
            view.page_step(2)
            await pilot.pause()
            await pilot.pause()
            assert view._page == 2
            # switch to a second server with a short history
            app.config.servers["beta"] = ServerConfig("beta", "Beta", "http://y:8082")
            app.active_key = "beta"
            app.sessions.get("beta").observe(
                parse_metrics(bulk_requests_raw(5), server="beta")
            )
            app._apply_current()
            await pilot.pause()
            await pilot.pause()
            assert view._page == 0
            assert table.row_count == 5

    @pytest.mark.asyncio
    async def test_theme_change_keeps_page_and_selection(self, tmp_path):
        app = paged_app(tmp_path, bulk_requests_raw(500))
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            table, view = await open_paged(app, pilot)
            view.page_step(1)
            await pilot.pause()
            await pilot.pause()
            table.move_cursor(row=2)
            await pilot.pause()
            await pilot.pause()
            selected = view._rendered[table.cursor_coordinate.row].id
            page = view._page
            await pilot.press("t")  # macchiato
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            assert view._page == page
            assert view._rendered[table.cursor_coordinate.row].id == selected
            assert table.row_count == view._rows_per_page(table) or table.row_count <= view._rows_per_page(table)

    @pytest.mark.asyncio
    async def test_resize_recomputes_page_size_and_keeps_selection(self, tmp_path):
        app = paged_app(tmp_path, bulk_requests_raw(500))
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)
            table, view = await open_paged(app, pilot)
            view.page_step(1)
            await pilot.pause()
            await pilot.pause()
            table.move_cursor(row=3)
            await pilot.pause()
            await pilot.pause()
            selected = view._rendered[table.cursor_coordinate.row].id
            rpp_small = view._rows_per_page(table)
            await pilot.resize_terminal(120, 60)
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            rpp_big = view._rows_per_page(table)
            assert rpp_big > rpp_small  # a taller terminal pages more rows
            # the selected request is still selected (its page may shift)
            assert view._rendered[table.cursor_coordinate.row].id == selected
            assert table.row_count <= rpp_big

    # -- real render: no scrollbars, every column visible ---------------------

    @pytest.mark.asyncio
    @pytest.mark.parametrize("size", [(80, 35), (102, 50), (120, 60)])
    async def test_render_no_scrollbars_all_columns_visible(self, tmp_path, size):
        app = paged_app(tmp_path, bulk_requests_raw(500))
        async with app.run_test(size=size) as pilot:
            await first_tick(app)
            table, view = await open_paged(app, pilot)
            # nothing to scroll on either axis -> no scrollbar can appear
            assert table.virtual_size.width <= table.container_size.width
            assert table.virtual_size.height <= table.container_size.height
            assert table.scroll_x == 0 and table.scroll_y == 0
            # the pager line renders inside the panel
            text = screen_text(app)
            assert "Page 1/" in text
            assert "of 500" in text
            # every column header renders whole — the regression this task
            # fixes: a vertical scrollbar used to steal a cell and clip the
            # Duration header to "Duratio"
            header_text = screen_text(app).split("\n")[table.region.y]
            full_tier = size[0] >= 102
            expected = ["Duration"] if full_tier else ["Dur"]
            for label in expected:
                assert label in header_text, (size, header_text)
            # and no clipped variant anywhere
            assert "Duratio " not in header_text
            # the rendered header labels match the active column tier
            rendered_labels = [c.label.plain for c in table.columns.values()]
            assert ("Duration" in rendered_labels) == full_tier
