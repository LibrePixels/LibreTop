"""Cache-screen revision tests.

Two levels:

* **session rings** — the bounded per-server histories (usage samples, event
  deltas, per-request metrics): dedup, true zeros vs missing data, restart /
  counter-reset handling, server separation, bounded memory;
* **screen** — deduplicated panels, capacity gauges, coverage vs hit rate,
  the four charts (data source, axes, scales), freeze, responsiveness and
  both themes.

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
from libretop.widgets import BrailleChart, GaugeBar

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


async def open_cache(app, pilot):
    await pilot.pause()
    await pilot.pause()
    await pilot.pause()
    app.screen.show_view("cache")
    await pilot.pause()
    await pilot.pause()


# ---------------------------------------------------------------------------
# session rings
# ---------------------------------------------------------------------------


class TestCacheSessionRings:
    """The bounded per-server histories feeding the cache charts."""

    def test_usage_samples_bytes_per_poll(self):
        s = ServerSession("s")
        s.observe(make_snap({"bytes": 1024 ** 3}), mono=1.0)
        s.observe(make_snap({"bytes": 2 * 1024 ** 3}), mono=2.0)
        assert s.cc_usage_ring.values == [float(1024 ** 3), float(2 * 1024 ** 3)]

    def test_usage_skips_missing_never_fabricates(self):
        s = ServerSession("s")
        s.observe(make_snap({"bytes": None}), mono=1.0)
        assert s.cc_usage_ring.values == []
        s.observe(make_snap({"bytes": 0}), mono=2.0)
        # a real zero *is* a sample — distinct from missing data
        assert s.cc_usage_ring.values == [0.0]

    def test_event_deltas_not_cumulative(self):
        s = ServerSession("s")
        s.observe(make_snap({"parks": 10, "restores": 0, "evictions": 6}), mono=1.0)
        # first sight baselines the counters — no delta yet
        assert s.cc_parks_ring.values == []
        s.observe(make_snap({"parks": 12, "restores": 1, "evictions": 7}), mono=2.0)
        assert s.cc_parks_ring.values == [2.0]
        assert s.cc_restores_ring.values == [1.0]
        assert s.cc_evictions_ring.values == [1.0]
        # the cumulative values (12/1/7) are never charted as events
        assert 12.0 not in s.cc_parks_ring.values

    def test_event_counter_reset_skips_delta_and_rebaselines(self):
        s = ServerSession("s")
        s.observe(make_snap({"parks": 10, "restores": 0, "evictions": 0}), mono=1.0)
        s.observe(make_snap({"parks": 12, "restores": 0, "evictions": 0}), mono=2.0)
        assert s.cc_parks_ring.values == [2.0]
        # counters went backwards without a detected restart: skip the delta
        s.observe(make_snap({"parks": 3, "restores": 0, "evictions": 0}), mono=3.0)
        assert s.cc_parks_ring.values == [2.0]
        # and delta from the new baseline
        s.observe(make_snap({"parks": 5, "restores": 0, "evictions": 0}), mono=4.0)
        assert s.cc_parks_ring.values == [2.0, 2.0]

    def test_event_incomplete_counters_rebaseline(self):
        s = ServerSession("s")
        s.observe(make_snap({"parks": 10, "restores": 0, "evictions": 6}), mono=1.0)
        s.observe(make_snap({"parks": 11, "restores": None, "evictions": 6}), mono=2.0)
        assert s.cc_parks_ring.values == []  # no delta across an incomplete pair
        # after the gap the next complete observation only re-baselines —
        # a delta spanning the gap would be fabricated
        s.observe(make_snap({"parks": 13, "restores": 0, "evictions": 6}), mono=3.0)
        assert s.cc_parks_ring.values == []
        s.observe(make_snap({"parks": 14, "restores": 0, "evictions": 6}), mono=4.0)
        assert s.cc_parks_ring.values == [1.0]

    def test_event_partial_reset_keeps_other_counters(self):
        """A reset of one counter must not swallow the real increments of the
        others — deltas are tracked per counter."""
        s = ServerSession("s")
        s.observe(make_snap({"parks": 10, "restores": 0, "evictions": 6}), mono=1.0)
        s.observe(make_snap({"parks": 11, "restores": 0, "evictions": 6}), mono=2.0)
        # only evictions resets (6 -> 1); parks/restores keep incrementing
        s.observe(make_snap({"parks": 12, "restores": 0, "evictions": 1}), mono=3.0)
        s.observe(make_snap({"parks": 13, "restores": 1, "evictions": 2}), mono=4.0)
        assert s.cc_parks_ring.values == [1.0, 1.0, 1.0]
        assert s.cc_restores_ring.values == [0.0, 0.0, 1.0]
        assert s.cc_evictions_ring.values == [0.0, 1.0]  # the reset delta skipped

    def test_restart_clears_every_cache_history(self):
        s = ServerSession("s")
        cc1 = {"bytes": 100, "parks": 10, "restores": 0, "evictions": 0}
        s.observe(make_snap(cc1, gen=1), mono=1.0)
        s.observe(
            make_snap({"bytes": 200, "parks": 12, "restores": 0, "evictions": 0}, gen=1),
            mono=2.0,
        )
        assert len(s.cc_usage_ring) == 2 and s.cc_parks_ring.values == [2.0]
        event = s.observe(
            make_snap({"bytes": 300, "parks": 0, "restores": 0, "evictions": 0}, gen=2),
            mono=3.0,
        )
        assert event == "restart"
        # old-instance data gone; the new snapshot re-baselines
        assert s.cc_usage_ring.values == [300.0]
        assert s.cc_parks_ring.values == []
        s.observe(
            make_snap({"bytes": 400, "parks": 1, "restores": 0, "evictions": 0}, gen=2),
            mono=4.0,
        )
        # the increment since the *new* baseline is genuine; nothing from the
        # previous instance leaked in (no -12 / +12 spike across the restart)
        assert s.cc_parks_ring.values == [1.0]

    def test_model_change_resets_request_rings_only(self):
        s = ServerSession("s")
        reqs = [rec("a", hit_rate=0.5, reused=10, prompt_tokens=100)]
        s.observe(make_snap({"bytes": 100}, requests=reqs, model="m1"), mono=1.0)
        s.observe(make_snap({"bytes": 200}, requests=reqs, model="m1"), mono=2.0)
        assert len(s.expert_hit_ring) == 1  # deduplicated
        reqs2 = [rec("b", hit_rate=0.9, reused=50, prompt_tokens=100)]
        s.observe(make_snap({"bytes": 300}, requests=reqs2, model="m2"), mono=3.0)
        # per-request series restarted for the new workload ...
        assert s.expert_hit_ring.values == [90.0]
        assert s.prefix_reuse_ring.values == [50.0]
        # ... usage history survived (it describes the cache, not the model)
        assert s.cc_usage_ring.values == [100.0, 200.0, 300.0]

    def test_per_request_seed_and_dedup(self):
        s = ServerSession("s")
        reqs = [rec("new", hit_rate=0.99), rec("old", hit_rate=0.5)]
        s.observe(make_snap(requests=reqs), mono=1.0)
        # seeded oldest-first, one sample per request
        assert s.expert_hit_ring.values == [50.0, 99.0]
        # the same snapshot polled again adds nothing
        for i in range(2, 6):
            s.observe(make_snap(requests=reqs), mono=float(i))
        assert s.expert_hit_ring.values == [50.0, 99.0]
        # a genuinely new request appends exactly one sample
        s.observe(make_snap(requests=[rec("newer", hit_rate=0.75)] + reqs), mono=6.0)
        assert s.expert_hit_ring.values == [50.0, 99.0, 75.0]

    def test_idle_never_adds_request_samples(self):
        s = ServerSession("s")
        reqs = [rec("a", hit_rate=0.5, reused=10, prompt_tokens=100)]
        s.observe(make_snap(requests=reqs), mono=1.0)
        for i in range(2, 10):  # idle polls, same request list
            s.observe(make_snap(requests=reqs), mono=float(i))
        assert len(s.expert_hit_ring) == 1
        assert len(s.prefix_reuse_ring) == 1

    def test_true_zero_vs_missing_per_request(self):
        s = ServerSession("s")
        reqs = [
            rec("zero", hit_rate=0.0, reused=0, prompt_tokens=100),  # true zeros
            rec("missing", hit_rate=None, reused=None, prompt_tokens=100),  # gaps
        ]
        s.observe(make_snap(requests=reqs), mono=1.0)
        assert s.expert_hit_ring.values == [0.0]  # 0 % is a value, None is a gap
        assert s.prefix_reuse_ring.values == [0.0]

    def test_rings_are_bounded(self):
        # time-based ring (CC usage) is bounded by history_capacity; the
        # per-request rings by request_capacity — both bounded, both per server
        s = ServerSession("s", history_capacity=50, request_capacity=50)
        for i in range(80):
            s.observe(make_snap({"bytes": i * 1000}, requests=[rec(f"r{i}")]), mono=float(i))
        assert len(s.cc_usage_ring) == 50
        assert len(s.expert_hit_ring) <= 50
        assert len(s.prefix_reuse_ring) <= 50
        assert len(s.request_records) <= 50

    def test_servers_never_share_history(self):
        s1, s2 = ServerSession("one"), ServerSession("two")
        s1.observe(make_snap({"bytes": 111, "parks": 5, "restores": 0, "evictions": 0}), mono=1.0)
        s2.observe(make_snap({"bytes": 222, "parks": 9, "restores": 0, "evictions": 0}), mono=1.0)
        s1.observe(make_snap({"bytes": 333, "parks": 7, "restores": 0, "evictions": 0}), mono=2.0)
        assert s1.cc_usage_ring.values == [111.0, 333.0]
        assert s2.cc_usage_ring.values == [222.0]
        assert s1.cc_parks_ring.values == [2.0]
        assert s2.cc_parks_ring.values == []


# ---------------------------------------------------------------------------
# screen: panels
# ---------------------------------------------------------------------------


class TestCachePanelsDeduplicated:
    @pytest.mark.asyncio
    async def test_no_duplicate_slot_rows(self):
        """'Slots occupied' is gone; the SlotStrip still carries the count."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            text = screen_text(app)
            assert "Slots occupied" not in text
            assert "Parked" in text and "4/4" in text  # fixture: 4 parked of 4

    @pytest.mark.asyncio
    async def test_expert_panel_duplicates_removed_information_kept(self):
        import re

        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            text = screen_text(app)
            for gone in ("Expert slots", "Total experts"):
                assert gone not in text
            # no "Coverage <value>" key-value row anymore — the word only
            # survives in the two-line explanatory note ("Coverage = ...")
            assert not re.search(r"Coverage\s\s+", text)
            assert "Coverage = experts resident in VRAM." in text
            # resident / total still visible in the header (9545 / 10240)
            assert "9 545" in text and "10 240" in text
            # coverage still visible as the gauge percentage
            bar = app.screen.query_one("#cache-ec-bar", GaugeBar)
            assert bar._value_text == d_pct(9545 / 10240, 1)
            # the coverage-vs-hit-rate note is exactly two lines
            note = app.screen.query_one("#cache-ec-note").render().plain
            assert len(note.split("\n")) == 2
            assert "Coverage" in note and "Hit rate" in note

    @pytest.mark.asyncio
    async def test_prefix_panel_duplicates_removed_gauges_keep_data(self):
        """The duplicate text rows are gone; the two gauges carry the exact
        percentages with unambiguous labels (cumulative vs last request)."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            text = screen_text(app)
            for label in ("Requests reused", "Reused tokens", "Prompt tokens"):
                assert label in text
            # the duplicate text rows are removed ...
            assert "Cache reuse share" not in text
            assert "Last request reuse" not in text
            # ... the gauges keep the exact percentages, distinctly labelled
            assert "cum. share" in text and "last req" in text
            assert "2.67%" in text  # cumulative: 11448 / 428426
            assert "83.45%" in text  # last request: 11448 / 13719
            share = app.screen.query_one("#cache-prefix-sharebar", GaugeBar)
            last = app.screen.query_one("#cache-prefix-lastbar", GaugeBar)
            assert share._frac == pytest.approx(11448 / 428426)
            assert last._frac == pytest.approx(11448 / 13719)
            assert share._value_text == "2.67%"
            assert last._value_text == "83.45%"

    @pytest.mark.asyncio
    async def test_disk_capacity_gauge_hidden_when_disabled(self):
        # fixture: disk cache disabled -> the gauge is not shown at all
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            bar = app.screen.query_one("#cache-disk-capbar", GaugeBar)
            assert bar.styles.display == "none"
            assert "capacity" not in screen_text(app)

    @pytest.mark.asyncio
    async def test_disk_capacity_gauge_when_enabled_with_cap(self):
        raw = copy.deepcopy(FIXTURE)
        raw["conversation_cache"].update(
            {"disk_on": True, "disk_cap_mib": 1024.0, "disk_mib": 256.0}
        )
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            bar = app.screen.query_one("#cache-disk-capbar", GaugeBar)
            assert bar.styles.display == "block"
            assert bar._frac == pytest.approx(0.25)
            assert bar._value_text == "25.0%"

    @pytest.mark.asyncio
    async def test_disk_enabled_without_cap_hides_gauge(self):
        raw = copy.deepcopy(FIXTURE)
        raw["conversation_cache"].update({"disk_on": True, "disk_cap_mib": 0.0})
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            bar = app.screen.query_one("#cache-disk-capbar", GaugeBar)
            assert bar.styles.display == "none"

    @pytest.mark.asyncio
    async def test_coverage_and_hit_rate_are_distinct(self):
        """Coverage = resident slots share; hit rate = last request's served
        share — different numbers, never conflated."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            cov = app.screen.query_one("#cache-ec-bar", GaugeBar)._frac
            hit = app.screen.query_one("#cache-ec-hit")._value
            assert cov == pytest.approx(9545 / 10240)
            assert hit == "99.6%"  # req-0001 hit_rate 0.996
            assert hit != d_pct(cov, 1)


# ---------------------------------------------------------------------------
# screen: charts
# ---------------------------------------------------------------------------


def d_pct(frac, digits):
    from libretop import derived as d

    return d.fmt_pct(frac, digits)


class TestCacheCharts:
    @pytest.mark.asyncio
    async def test_cc_usage_chart_fixed_scale_and_current_value(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            chart = app.screen.query_one("#cache-chart-cc-graph", BrailleChart)
            gib = 1024.0 ** 3
            assert chart._series == [pytest.approx(FIXTURE["conversation_cache"]["bytes"] / gib)]
            # fixed 0..capacity scale
            assert chart._scale_max == pytest.approx(31232 / 1024.0)
            val = app.screen.query_one("#cache-chart-cc-val").render().plain
            assert "GiB" in val and "2.71" in val and "30.50" in val

    @pytest.mark.asyncio
    async def test_usage_chart_keeps_real_drops(self):
        fetcher = FakeFetcher()
        app = make_app(fetcher=fetcher)
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            # a release/eviction drops the usage between two polls
            raw2 = copy.deepcopy(FIXTURE)
            raw2["conversation_cache"]["bytes"] = FIXTURE["conversation_cache"]["bytes"] // 4
            fetcher.raw = raw2
            result = await fetcher.fetch("http://x", "strata")
            app.sessions.get("strata").observe(result.snapshot)
            app._apply_current()
            await pilot.pause()
            await pilot.pause()
            chart = app.screen.query_one("#cache-chart-cc-graph", BrailleChart)
            assert len(chart._series) == 2
            assert chart._series[1] < chart._series[0]  # the drop is real

    @pytest.mark.asyncio
    async def test_hit_rate_chart_per_request_fixed_scale(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            chart = app.screen.query_one("#cache-chart-ec-graph", BrailleChart)
            expected = [r * 100.0 for r in reversed([x["hit_rate"] for x in FIXTURE["requests"]])]
            assert chart._series == [pytest.approx(v) for v in expected]
            assert chart._scale_max == 100.0
            panel = app.screen.query_one("#cache-chart-ec")
            assert "PER REQ" in panel.panel_title
            val = app.screen.query_one("#cache-chart-ec-val").render().plain
            assert "99.6%" in val and "11 req" in val

    @pytest.mark.asyncio
    async def test_prefix_chart_true_zeros_and_fixed_scale(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            chart = app.screen.query_one("#cache-chart-prefix-graph", BrailleChart)
            # seeded oldest-first: ten true 0 % requests, then the 83.4 % one
            assert chart._series[:10] == [0.0] * 10
            assert chart._series[10] == pytest.approx(11448 / 13719 * 100.0)
            assert chart._scale_max == 100.0
            panel = app.screen.query_one("#cache-chart-prefix")
            assert "PER REQ" in panel.panel_title

    @pytest.mark.asyncio
    async def test_events_chart_shows_deltas_not_cumulative(self):
        fetcher = FakeFetcher()
        app = make_app(fetcher=fetcher)
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            assert len(app.screen.query_one("#cache-chart-ev-parks", BrailleChart)._series) == 0
            # a poll where parks goes 10 -> 12 and evictions 6 -> 7
            raw2 = copy.deepcopy(FIXTURE)
            raw2["conversation_cache"].update({"parks": 12, "evictions": 7})
            fetcher.raw = raw2
            result = await fetcher.fetch("http://x", "strata")
            app.sessions.get("strata").observe(result.snapshot)
            app._apply_current()
            await pilot.pause()
            await pilot.pause()
            parks = app.screen.query_one("#cache-chart-ev-parks", BrailleChart)._series
            evicts = app.screen.query_one("#cache-chart-ev-evicts", BrailleChart)._series
            assert parks == [2.0]  # the increment, not the cumulative 12
            assert evicts == [1.0]
            val = app.screen.query_one("#cache-chart-events-val").render().plain
            assert "P 2" in val and "E 1" in val

    @pytest.mark.asyncio
    async def test_empty_history_and_missing_metrics(self):
        raw = copy.deepcopy(FIXTURE)
        raw["requests"] = []  # nothing to sample per request
        raw["conversation_cache"]["bytes"] = None
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            hit = app.screen.query_one("#cache-chart-ec-graph", BrailleChart)
            prefix = app.screen.query_one("#cache-chart-prefix-graph", BrailleChart)
            usage = app.screen.query_one("#cache-chart-cc-graph", BrailleChart)
            assert hit._series == [] and prefix._series == [] and usage._series == []
            assert "no request samples yet" in screen_text(app)

    @pytest.mark.asyncio
    async def test_axis_labels_distinguish_time_from_request_order(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            titles = {
                app.screen.query_one(sel).panel_title
                for sel in ("#cache-chart-cc", "#cache-chart-ec", "#cache-chart-prefix", "#cache-chart-events")
            }
            assert any("TIME" in t for t in titles)
            assert sum("PER REQ" in t for t in titles) == 2


# ---------------------------------------------------------------------------
# screen: freeze, responsiveness, themes
# ---------------------------------------------------------------------------


class TestCacheBehaviour:
    @pytest.mark.asyncio
    async def test_freeze_holds_the_charts(self):
        fetcher = FakeFetcher()
        app = make_app(fetcher=fetcher, refresh_interval=0.05)
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            before = app.screen.query_one("#cache-cc-mem").render().plain
            await pilot.press("space")  # freeze the display
            await pilot.pause()
            raw2 = copy.deepcopy(FIXTURE)
            raw2["conversation_cache"]["bytes"] = 5 * 1024 ** 3
            fetcher.raw = raw2
            await asyncio.sleep(0.2)  # let the poll loop run
            await pilot.pause()
            held = app.screen.query_one("#cache-cc-mem").render().plain
            assert held == before, "frozen display must not change"
            await pilot.press("space")  # unfreeze
            await pilot.pause()
            await pilot.pause()
            after = app.screen.query_one("#cache-cc-mem").render().plain
            assert after != before and "5.00 GiB" in after

    @pytest.mark.asyncio
    async def test_responsive_102x50(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            assert app.screen.virtual_size.height <= 50
            for sel in ("#cache-chartrow1", "#cache-chartrow2"):
                assert app.screen.query_one(sel).region.height >= 12

    @pytest.mark.asyncio
    async def test_responsive_120x60_charts_stretch(self):
        app = make_app()
        async with app.run_test(size=(120, 60)) as pilot:
            await open_cache(app, pilot)
            assert app.screen.virtual_size.height <= 60
            assert app.screen.query_one("#cache-chartrow1").region.height >= 14

    @pytest.mark.asyncio
    async def test_responsive_80x35_charts_hidden_panels_kept(self):
        app = make_app()
        async with app.run_test(size=(80, 35)) as pilot:
            await open_cache(app, pilot)
            for sel in ("#cache-chartrow1", "#cache-chartrow2"):
                assert app.screen.query_one(sel).styles.display == "none"
            text = screen_text(app)
            assert "CONVERSATION CACHE" in text and "EXPERT CACHE" in text

    @pytest.mark.asyncio
    async def test_both_themes_render(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            assert "CACHE EVENTS" in screen_text(app)
            await pilot.press("t")  # macchiato
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            assert "CACHE EVENTS" in screen_text(app)
            await pilot.press("t")  # back to mocha
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            assert "CACHE EVENTS" in screen_text(app)

    @pytest.mark.asyncio
    async def test_no_duplicate_request_samples_across_polls(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await open_cache(app, pilot)
            chart = app.screen.query_one("#cache-chart-ec-graph", BrailleChart)
            n = len(chart._series)
            for _ in range(3):  # repeated refreshes with unchanged data
                app._apply_current()
                await pilot.pause()
            assert len(chart._series) == n