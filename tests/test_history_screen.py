"""History-screen revision tests.

Two levels:

* **shared request history** — the single bounded per-server sequence feeding
  all four charts: seed/dedup, idle silence, bounds, restart/model-change
  handling, server separation, and the exact metric semantics (decode,
  processed-token prefill, MTP gap-vs-zero, context incl. cache tokens);
* **screen** — chart alignment on the shared sequence, values, scales,
  colors, stable column widths, the compact note, freeze, responsiveness
  and both themes.

Synthetic/stored data only — no inference is performed.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest

from libretop.app import StrataMonitor
from libretop.client import FetchResult
from libretop.config import MonitorConfig, ServerConfig
from libretop.history import ServerSession
from libretop.models import (
    ConversationCache,
    EngineInfo,
    MetricsSnapshot,
    RequestRecord,
    parse_metrics,
)
from libretop.themes import SEMANTIC_COLORS as SEM
from libretop.widgets import BrailleChart

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "strata_metrics.json").read_text())


class FakeFetcher:
    def __init__(self, raw=None):
        self.raw = raw if raw is not None else FIXTURE

    async def fetch(self, url, server="", full=False):
        return FetchResult(snapshot=parse_metrics(self.raw, server=server), raw=self.raw)

    async def aclose(self):
        pass


def make_app(fetcher=None, **cfg_kwargs) -> StrataMonitor:
    cfg = MonitorConfig(
        servers={"strata": ServerConfig("strata", "Strata", "http://127.0.0.1:8081")},
        default_server="strata",
        **cfg_kwargs,
    )
    return StrataMonitor(config=cfg, fetcher=fetcher or FakeFetcher())


def screen_text(app) -> str:
    return "\n".join(s.text for s in app.screen._compositor.render_strips())


def make_snap(cc_kwargs=None, requests=None, gen=1, model="m1", time=1000.0) -> MetricsSnapshot:
    snap = MetricsSnapshot(server="s")
    snap.time = time
    snap.engine = EngineInfo(gen=gen, model=model)
    cc = ConversationCache()
    for k, v in (cc_kwargs or {}).items():
        setattr(cc, k, v)
    snap.conversation_cache = cc
    if requests:
        snap.requests = requests
    return snap


def rec(rid="r1", **kw) -> RequestRecord:
    return RequestRecord(id=rid, **kw)


async def open_history(app, pilot):
    await pilot.pause()
    await pilot.pause()
    await pilot.pause()
    app.screen.show_view("history")
    await pilot.pause()
    await pilot.pause()


def dot_grid(text: str) -> list[list[int]]:
    """Decode rendered braille into grid[braille_row][dot_col] (0/1).

    Only the leading contiguous braille run is decoded — the scale labels on
    the right are plain text, not braille cells.
    """
    lines = text.split("\n")
    plot_w = 0
    for ch in lines[0]:
        if 0x2800 <= ord(ch) <= 0x28FF:
            plot_w += 1
        else:
            break
    grid = [[0] * (plot_w * 2) for _ in range(len(lines) * 4)]
    left = (0x01, 0x02, 0x04, 0x40)
    right = (0x08, 0x10, 0x20, 0x80)
    for ry, line in enumerate(lines):
        for cx in range(plot_w):
            bits = ord(line[cx]) - 0x2800
            for dy in range(4):
                if bits & left[dy]:
                    grid[ry * 4 + dy][cx * 2] = 1
                if bits & right[dy]:
                    grid[ry * 4 + dy][cx * 2 + 1] = 1
    return grid


def above_baseline(grid: list[list[int]]) -> list[int]:
    base = len(grid) - 1
    return [c for c in range(len(grid[0])) if any(grid[r][c] for r in range(base))]


# ---------------------------------------------------------------------------
# shared request history (session level)
# ---------------------------------------------------------------------------


class TestSharedRequestHistory:
    def test_seed_oldest_first_and_dedup(self):
        s = ServerSession("s")
        reqs = [rec("new", decode_tok_s=200.0), rec("old", decode_tok_s=100.0)]
        s.observe(make_snap(requests=reqs), mono=1.0)
        samples = list(s.request_history)
        # seeded oldest-first, one sample per request
        assert [sm.id for sm in samples] == ["old", "new"]
        assert samples[0].decode == 100.0 and samples[1].decode == 200.0
        # the same snapshot polled again adds nothing
        for i in range(2, 5):
            s.observe(make_snap(requests=reqs), mono=float(i))
        assert len(s.request_history) == 2
        # a genuinely new request appends exactly one sample
        s.observe(make_snap(requests=[rec("newer", decode_tok_s=300.0)] + reqs), mono=5.0)
        assert [sm.id for sm in s.request_history] == ["old", "new", "newer"]

    def test_idle_adds_no_samples(self):
        s = ServerSession("s")
        reqs = [rec("a", decode_tok_s=100.0)]
        s.observe(make_snap(requests=reqs), mono=1.0)
        for i in range(2, 12):  # idle polls, same request list
            s.observe(make_snap(requests=reqs), mono=float(i))
        assert len(s.request_history) == 1

    def test_bounded_capacity(self):
        # the per-request sequence is bounded by request_capacity (the
        # time-based rings use history_capacity instead)
        s = ServerSession("s", request_capacity=50)
        for i in range(80):
            s.observe(make_snap(requests=[rec(f"r{i}", decode_tok_s=100.0)]), mono=float(i))
        assert len(s.request_history) == 50
        # the record buffer stays in lockstep with the samples
        assert len(s.request_records) == 50
        # the newest samples survive
        assert list(s.request_history)[-1].id == "r79"
        assert s.request_records[-1].id == "r79"
        assert list(s.request_history)[0].id == "r30"

    def test_restart_clears_request_history(self):
        s = ServerSession("s")
        s.observe(make_snap(requests=[rec("a", decode_tok_s=1.0)], gen=1), mono=1.0)
        event = s.observe(make_snap(requests=[], gen=2), mono=2.0)
        assert event == "restart"
        assert len(s.request_history) == 0
        # post-restart requests seed a fresh sequence
        s.observe(make_snap(requests=[rec("b", decode_tok_s=2.0)], gen=2), mono=3.0)
        assert [sm.id for sm in s.request_history] == ["b"]

    def test_model_change_clears_request_history_only(self):
        s = ServerSession("s")
        reqs = [rec("a", decode_tok_s=1.0)]
        s.observe(make_snap(requests=reqs, model="m1"), mono=1.0)
        s.observe(make_snap({"bytes": 100}, requests=reqs, model="m1"), mono=2.0)
        assert len(s.cc_usage_ring) == 1
        s.observe(
            make_snap({"bytes": 200}, requests=[rec("b", decode_tok_s=2.0)], model="m2"),
            mono=3.0,
        )
        # request-scoped history restarted for the new workload ...
        assert [sm.id for sm in s.request_history] == ["b"]
        # ... while the cache usage history survived
        assert list(s.cc_usage_ring.values) == [100.0, 200.0]

    def test_servers_never_share_request_history(self):
        s1, s2 = ServerSession("one"), ServerSession("two")
        s1.observe(make_snap(requests=[rec("a", decode_tok_s=1.0)]), mono=1.0)
        s2.observe(make_snap(requests=[rec("b", decode_tok_s=2.0)]), mono=1.0)
        s1.observe(make_snap(requests=[rec("c", decode_tok_s=3.0)]), mono=2.0)
        assert [sm.id for sm in s1.request_history] == ["a", "c"]
        assert [sm.id for sm in s2.request_history] == ["b"]

    def test_metric_semantics(self):
        """decode = decode_tok_s; prefill = processed tokens / prefill time;
        mtp = None without speculation but 0.0 for a real zero; context =
        total input tokens *including* the cache-served part."""
        s = ServerSession("s")
        reqs = [
            rec(
                "high-cache",
                decode_tok_s=150.0,
                # 99% prefix reuse: only 100 of 10000 tokens were processed
                prompt_tokens=10_000,
                prompt_total=10_000,
                prompt_read=100,
                prompt_ms=500.0,
                drafts_accepted=0,
                drafts_offered=5,
            ),
            rec(
                "no-spec",
                decode_tok_s=None,
                prompt_tokens=500,
                prompt_total=500,
                prompt_read=500,
                prompt_ms=1000.0,
                drafts_accepted=0,
                drafts_offered=0,  # no speculation -> gap, not 0 %
            ),
        ]
        s.observe(make_snap(requests=reqs), mono=1.0)
        # seeded oldest-first: the list is newest-first, so reversed
        no_spec, high = list(s.request_history)
        assert high.decode == 150.0
        # 100 processed tokens / 0.5 s = 200 tok/s — NOT 10000/0.5 = 20000
        assert high.prefill == pytest.approx(200.0)
        assert high.mtp == 0.0  # offered 5, accepted 0 -> a true zero
        assert high.context == 10_000  # incl. the 9900 cache-served tokens
        assert no_spec.decode is None
        assert no_spec.mtp is None  # no speculation -> missing, not 0 %
        assert no_spec.context == 500


# ---------------------------------------------------------------------------
# screen: the four charts
# ---------------------------------------------------------------------------


class TestHistoryCharts:
    @pytest.mark.asyncio
    async def test_all_charts_share_one_sequence(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            n = len(FIXTURE["requests"])
            decode = app.screen.query_one("#hist-chart-decode-graph", BrailleChart)._series
            prefill = app.screen.query_one("#hist-chart-prefill-graph", BrailleChart)._series
            mtp = app.screen.query_one("#hist-chart-mtp-graph", BrailleChart)._series
            context = app.screen.query_one("#hist-chart-context-graph", BrailleChart)._series
            assert len(decode) == len(prefill) == len(mtp) == len(context) == n

    @pytest.mark.asyncio
    async def test_charts_share_horizontal_positions(self):
        """One request maps to the *same* horizontal dot-column position in
        all four charts — the shared scale width keeps the plot grids equal."""
        raw = copy.deepcopy(FIXTURE)
        raw["requests"] = [{
            "id": "solo", "time": 1700000000.0, "decode_tok_s": 150.0,
            "prompt_tokens": 50000, "prompt_total": 50000, "prompt_read": 5000,
            "prompt_ms": 2000.0, "drafts_accepted": 40, "drafts_offered": 50,
            "finish": "stop",
        }]
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            positions = []
            for sel in ("#hist-chart-decode-graph", "#hist-chart-prefill-graph",
                        "#hist-chart-mtp-graph", "#hist-chart-context-graph"):
                chart = app.screen.query_one(sel, BrailleChart)
                cols = above_baseline(dot_grid(chart.render().plain))
                assert len(cols) == 1, f"{sel}: expected one column, got {cols}"
                positions.append(cols[0])
            assert len(set(positions)) == 1, f"positions differ: {positions}"

    @pytest.mark.asyncio
    async def test_missing_metric_keeps_its_position(self):
        """A request without decode_tok_s stays in place: its decode slot is
        a gap (None) while the other charts still carry values there."""
        raw = copy.deepcopy(FIXTURE)
        raw["requests"][0]["decode_tok_s"] = None  # the newest request
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            decode = app.screen.query_one("#hist-chart-decode-graph", BrailleChart)._series
            context = app.screen.query_one("#hist-chart-context-graph", BrailleChart)._series
            assert decode[-1] is None  # gap, not a removed sample
            assert context[-1] is not None  # same position, other chart has data
            assert len(decode) == len(context)

    @pytest.mark.asyncio
    async def test_decode_values_and_color(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            chart = app.screen.query_one("#hist-chart-decode-graph", BrailleChart)
            # oldest first; missing decode values stay None (gaps in place)
            expected = [r["decode_tok_s"] for r in reversed(FIXTURE["requests"])]
            assert chart._series == [
                pytest.approx(v) if v is not None else None for v in expected
            ]
            assert chart._color_var == SEM["decode"] == "green"
            assert chart._scale_max is None  # automatic scale from zero
            val = app.screen.query_one("#hist-chart-decode-val").render().plain
            assert "last 154.9 tok/s" in val and "11 req" in val

    @pytest.mark.asyncio
    async def test_prefill_uses_processed_tokens_not_cache(self):
        """req-0001: 2271 processed of 13719 total over 1.752 s -> 1296 tok/s;
        the cache-served tokens must not inflate it (that would give ~7830)."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            chart = app.screen.query_one("#hist-chart-prefill-graph", BrailleChart)
            r0 = FIXTURE["requests"][0]
            assert chart._series[-1] == pytest.approx(r0["prompt_read"] / (r0["prompt_ms"] / 1000.0))
            assert chart._color_var == SEM["prefill"] == "blue"
            val = app.screen.query_one("#hist-chart-prefill-val").render().plain
            assert "1296 tok/s" in val
            assert "7830" not in val

    @pytest.mark.asyncio
    async def test_prefill_tiny_positive_stays_visible(self):
        """A short/low prefill next to a high one still shows one dot above
        the zero axis (min_positive_height)."""
        raw = copy.deepcopy(FIXTURE)
        reqs = raw["requests"]
        # newest: tiny prefill (50 tokens / 3 s = 16.7 tok/s); older: a big one
        reqs[0].update({"prompt_read": 50, "prompt_ms": 3000.0, "prompt_tokens": 50,
                        "prompt_total": 50, "decode_tok_s": 100.0})
        reqs[1].update({"prompt_read": 20_000, "prompt_ms": 10_000.0, "prompt_tokens": 20_000,
                        "prompt_total": 20_000, "decode_tok_s": 100.0})
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            chart = app.screen.query_one("#hist-chart-prefill-graph", BrailleChart)
            grid = dot_grid(chart.render().plain)
            cols = above_baseline(grid)
            assert cols, "prefill activity must be visible"
            # the tiny (newest, rightmost) request shows exactly one dot row
            # above the axis — never invisible, never exaggerated
            tiny_col = cols[-1]
            rows = len(grid) - 1
            above = [r for r in range(rows) if grid[r][tiny_col]]
            assert len(above) == 1, f"tiny prefill must show exactly one dot: {above}"

    @pytest.mark.asyncio
    async def test_mtp_fixed_scale_gap_vs_zero(self):
        raw = copy.deepcopy(FIXTURE)
        reqs = raw["requests"]
        reqs[0].update({"drafts_accepted": 0, "drafts_offered": 5})    # true zero
        reqs[1].update({"drafts_accepted": 0, "drafts_offered": 0})    # no speculation
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            chart = app.screen.query_one("#hist-chart-mtp-graph", BrailleChart)
            assert chart._scale_max == 100.0  # fixed 0..100 %
            mtp = chart._series
            assert mtp[-1] == 0.0  # a real 0 % acceptance stays zero
            assert mtp[-2] is None  # no drafts -> missing, not 0 %
            assert chart._color_var == "mauve"  # contrast colour from the palette

    @pytest.mark.asyncio
    async def test_context_includes_cache_tokens_and_uses_max_scale(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            chart = app.screen.query_one("#hist-chart-context-graph", BrailleChart)
            r0 = FIXTURE["requests"][0]
            # total input tokens *including* the 11448 cache-served ones
            assert chart._series[-1] == r0["prompt_tokens"]
            assert chart._series[-1] != r0["prompt_read"]
            assert chart._scale_max == pytest.approx(float(FIXTURE["engine"]["max_context"]))
            assert chart._color_var == SEM["context"]
            val = app.screen.query_one("#hist-chart-context-val").render().plain
            assert "last 13.7K" in val and "max 524.3K" in val

    @pytest.mark.asyncio
    async def test_context_falls_back_to_labelled_auto_scale(self):
        raw = copy.deepcopy(FIXTURE)
        raw["engine"]["max_context"] = None
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            chart = app.screen.query_one("#hist-chart-context-graph", BrailleChart)
            assert chart._scale_max is None
            val = app.screen.query_one("#hist-chart-context-val").render().plain
            assert "auto scale" in val

    @pytest.mark.asyncio
    async def test_column_width_stable_across_shifts(self):
        """An isolated tall sample keeps exactly one dot-column width while
        the history scrolls left (stable_columns, whole-position shifts)."""
        empty = copy.deepcopy(FIXTURE)
        empty["requests"] = []  # start with an empty shared history
        fetcher = FakeFetcher(raw=empty)
        app = make_app(fetcher=fetcher)

        def req(rid, decode):
            return {"id": rid, "time": 1700000000.0, "decode_tok_s": decode,
                    "prompt_tokens": 1000, "prompt_total": 1000, "prompt_read": 1000,
                    "prompt_ms": 1000.0, "finish": "stop"}

        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            chart = app.screen.query_one("#hist-chart-decode-graph", BrailleChart)
            positions = []
            seq = [req("spike", 1000.0)]
            for i in range(3):
                if i:
                    # a new (decode-less) request pushes the spike one slot older
                    seq = [req(f"f{i}", None)] + seq
                raw = copy.deepcopy(empty)
                raw["requests"] = seq
                fetcher.raw = raw
                result = await fetcher.fetch("http://x", "strata")
                app.sessions.get("strata").observe(result.snapshot)
                app._apply_current()
                await pilot.pause()
                await pilot.pause()
                cols = above_baseline(dot_grid(chart.render().plain))
                assert len(cols) == 1, f"expected one isolated column, got {cols}"
                positions.append(cols[0])
            # the spike column moved left by whole dot columns as the
            # sequence grew; its width stayed a single column
            assert positions == sorted(positions, reverse=True)
            assert len(set(positions)) == 3

    @pytest.mark.asyncio
    async def test_empty_history(self):
        raw = copy.deepcopy(FIXTURE)
        raw["requests"] = []
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            text = screen_text(app)
            assert text.count("no request samples yet") == 4

    @pytest.mark.asyncio
    async def test_panels_kept_and_compact_note(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            text = screen_text(app)
            # both info panels and their time semantics survive
            assert "MONITOR SESSION" in text and "SERVER TOTALS" in text
            for row in ("Uptime", "Polls ok/total", "Restarts detected", "Decode mean",
                        "Prefill mean", "Since", "Reuse share", "Decode avg",
                        "Prefill avg", "MTP acceptance"):
                assert row in text
            # the NOTE panel is gone; a compact 1-2 line note replaces it
            with pytest.raises(Exception):
                app.screen.query_one("#hist-note")
            note = app.screen.query_one("#hist-note-text").render().plain
            assert len(note.split("\n")) <= 2
            assert "Session = from monitor start" in note
            assert "Server totals = from server start" in note
            assert "in-memory only" in note and "bounded buffers" in note
            assert "reset on exit or restart" in note

    @pytest.mark.asyncio
    async def test_freeze_holds_the_charts(self):
        fetcher = FakeFetcher()
        app = make_app(fetcher=fetcher, refresh_interval=0.05)
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            before = app.screen.query_one("#hist-chart-decode-val").render().plain
            await pilot.press("space")  # freeze
            await pilot.pause()
            raw2 = copy.deepcopy(FIXTURE)
            raw2["requests"].insert(0, {**FIXTURE["requests"][0], "id": "req-extra",
                                        "decode_tok_s": 999.0})
            fetcher.raw = raw2
            await asyncio.sleep(0.2)  # polls keep running
            await pilot.pause()
            held = app.screen.query_one("#hist-chart-decode-val").render().plain
            assert held == before, "frozen display must not change"
            await pilot.press("space")  # unfreeze
            await pilot.pause()
            await pilot.pause()
            after = app.screen.query_one("#hist-chart-decode-val").render().plain
            assert "999.0" in after  # the new request is charted after unfreeze

    @pytest.mark.asyncio
    async def test_responsive_sizes(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            assert app.screen.virtual_size.height <= 50
            assert app.screen.query_one("#hist-chartrow1").region.height >= 9
            assert app.screen.query_one("#hist-chartrow2").region.height >= 9
        app2 = make_app()
        async with app2.run_test(size=(120, 60)) as pilot:
            await open_history(app2, pilot)
            assert app2.screen.virtual_size.height <= 60
            assert app2.screen.query_one("#hist-chartrow1").region.height >= 14
        app3 = make_app()
        async with app3.run_test(size=(80, 35)) as pilot:
            await open_history(app3, pilot)
            # short terminal: panels stay, the chart grid yields
            for sel in ("#hist-chartrow1", "#hist-chartrow2"):
                assert app3.screen.query_one(sel).styles.display == "none"
            text = screen_text(app3)
            assert "MONITOR SESSION" in text and "SERVER TOTALS" in text

    @pytest.mark.asyncio
    async def test_both_themes_render(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            assert "DECODE tok/s · PER REQ" in screen_text(app)
            await pilot.press("t")  # macchiato
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            assert "DECODE tok/s · PER REQ" in screen_text(app)
            await pilot.press("t")  # back to mocha
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            assert "DECODE tok/s · PER REQ" in screen_text(app)


class TestCacheEventsScale:
    """The event mini-charts must show their (independent) scale maxima."""

    @pytest.mark.asyncio
    async def test_event_charts_show_scale_maxima(self):
        fetcher = FakeFetcher()
        app = make_app(fetcher=fetcher)
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            app.screen.show_view("cache")
            await pilot.pause()
            await pilot.pause()
            # different event bursts -> different, visible scale maxima
            raw = copy.deepcopy(FIXTURE)
            raw["conversation_cache"].update({"parks": 12, "evictions": 11})
            fetcher.raw = raw
            result = await fetcher.fetch("http://x", "strata")
            app.sessions.get("strata").observe(result.snapshot)
            app._apply_current()
            await pilot.pause()
            await pilot.pause()
            parks = app.screen.query_one("#cache-chart-ev-parks", BrailleChart)
            evicts = app.screen.query_one("#cache-chart-ev-evicts", BrailleChart)
            parks_text = parks.render().plain
            evicts_text = evicts.render().plain
            # parks delta 2, evictions delta 5 — each chart labels its own max
            assert "2.0" in parks_text, parks_text
            assert "5.0" in evicts_text, evicts_text
            # the charts fit their row (scale labels are not clipped away)
            assert parks.size.width < 47


def plot_gap_ok(text: str) -> bool:
    """Every rendered line keeps >= 1 blank char between the braille plot and
    the trailing scale-label field."""
    for line in text.split("\n"):
        pw = 0
        for ch in line:
            if 0x2800 <= ord(ch) <= 0x28FF:
                pw += 1
            else:
                break
        if pw == 0 or pw == len(line):
            continue  # no plot / no label field on this line
        if line[pw] != " ":
            return False
    return True


def braille_free(text: str) -> bool:
    return not any(0x2800 <= ord(c) <= 0x28FF for c in text)


class TestChartSpacing:
    """Visual separation between a chart's parts (purely graphical — scales,
    values, positions and colours are untouched):

    * >= 1 blank terminal char between the plot's right edge and the vertical
      scale labels — even when a label fills its whole label column;
    * one blank terminal line between each chart's value readout (last / max /
      request count) and the plot top — a sample at 100 % of the scale must
      never touch the text above it.
    """

    @pytest.mark.asyncio
    async def test_history_scale_label_gap(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            for name in ("decode", "prefill", "mtp", "context"):
                chart = app.screen.query_one(f"#hist-chart-{name}-graph", BrailleChart)
                text = chart.render().plain
                assert plot_gap_ok(text), f"{name}: label touches the plot:\n{text}"
            # the reported case: context's 6-char labels (524.3k / 262.1k)
            # fill the whole 6-column label field
            ctx = app.screen.query_one("#hist-chart-context-graph", BrailleChart)
            lines = ctx.render().plain.split("\n")
            top = next(l for l in lines if l.rstrip().endswith("524.3k"))
            assert top.endswith(" 524.3k")
            assert 0x2800 <= ord(top[-8]) <= 0x28FF  # plot cell, then the gap
            mid = next(l for l in lines if l.rstrip().endswith("262.1k"))
            assert mid.endswith(" 262.1k")
            assert 0x2800 <= ord(mid[-8]) <= 0x28FF

    @pytest.mark.asyncio
    async def test_history_value_readout_has_blank_line_above_plot(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            strips = app.screen._compositor.render_strips()
            for name in ("decode", "prefill", "mtp", "context"):
                val = app.screen.query_one(f"#hist-chart-{name}-val")
                chart = app.screen.query_one(f"#hist-chart-{name}-graph", BrailleChart)
                # exactly one blank terminal line between readout and plot top
                assert chart.region.y == val.region.y + val.region.height + 1
                assert braille_free(strips[chart.region.y - 1].text)
                # the readout itself carries the value text
                assert val.render().plain.strip() != ""

    @pytest.mark.asyncio
    async def test_full_scale_sample_keeps_blank_line_and_right_edge_gap(self):
        """A 100 % MTP sample reaches the topmost plot row and the newest
        sample sits at the right edge — both stay separated (blank line above,
        blank char beside the labels)."""
        raw = copy.deepcopy(FIXTURE)
        raw["requests"] = [{
            "id": "full", "time": 1700000000.0, "decode_tok_s": 120.0,
            "prompt_tokens": 50000, "prompt_total": 50000, "prompt_read": 5000,
            "prompt_ms": 2000.0, "drafts_accepted": 50, "drafts_offered": 50,
            "finish": "stop",
        }]
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_history(app, pilot)
            mtp = app.screen.query_one("#hist-chart-mtp-graph", BrailleChart)
            assert mtp._series[-1] == pytest.approx(100.0)
            grid = dot_grid(mtp.render().plain)
            cols = above_baseline(grid)
            assert cols and grid[0][cols[-1]], "100 % must touch the scale top"
            strips = app.screen._compositor.render_strips()
            assert braille_free(strips[mtp.region.y - 1].text)
            # every chart: right-edge sample visible, labels kept clear
            for name in ("decode", "prefill", "mtp", "context"):
                chart = app.screen.query_one(f"#hist-chart-{name}-graph", BrailleChart)
                text = chart.render().plain
                assert plot_gap_ok(text), f"{name}: label touches the plot:\n{text}"
                g = dot_grid(text)
                c = above_baseline(g)
                assert c and c[-1] >= len(g[0]) - 2, f"{name}: right-edge sample"

    @pytest.mark.asyncio
    async def test_cache_charts_have_the_same_separation(self):
        """The cache screen got the same treatment: scale-label gap on every
        chart, blank line under each panel's value readout."""
        fetcher = FakeFetcher()
        app = make_app(fetcher=fetcher)
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            app.screen.show_view("cache")
            await pilot.pause()
            await pilot.pause()
            raw = copy.deepcopy(FIXTURE)
            raw["conversation_cache"].update({"parks": 57, "evictions": 35})
            fetcher.raw = raw
            result = await fetcher.fetch("http://x", "strata")
            app.sessions.get("strata").observe(result.snapshot)
            app._apply_current()
            await pilot.pause()
            await pilot.pause()
            for sel in ("#cache-chart-cc-graph", "#cache-chart-ec-graph",
                        "#cache-chart-prefix-graph", "#cache-chart-ev-parks",
                        "#cache-chart-ev-restores", "#cache-chart-ev-evicts"):
                chart = app.screen.query_one(sel, BrailleChart)
                text = chart.render().plain
                assert plot_gap_ok(text), f"{sel}: label touches the plot:\n{text}"
            strips = app.screen._compositor.render_strips()
            pairs = (
                ("#cache-chart-cc-val", "#cache-chart-cc-graph"),
                ("#cache-chart-ec-val", "#cache-chart-ec-graph"),
                ("#cache-chart-prefix-val", "#cache-chart-prefix-graph"),
                ("#cache-chart-events-val", "#cache-chart-ev-parks"),
            )
            for val_sel, graph_sel in pairs:
                val = app.screen.query_one(val_sel)
                chart = app.screen.query_one(graph_sel, BrailleChart)
                assert chart.region.y == val.region.y + val.region.height + 1
                assert braille_free(strips[chart.region.y - 1].text)