"""Headless Textual tests: layout at the required sizes, navigation,
freeze, theme cycling and server switching.

A fake fetcher serves an anonymized fixture, so no inference server is needed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from libretop.app import StrataMonitor
from libretop.client import FetchResult
from libretop.config import MonitorConfig, ServerConfig
from libretop.models import parse_metrics

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "strata_metrics.json").read_text())


class FakeFetcher:
    """Serves the fixture; records which server URLs were fetched."""

    def __init__(self, raw=None):
        self.raw = raw if raw is not None else FIXTURE
        self.fetched_urls: list[str] = []

    async def fetch(self, url, server="", full=False):
        self.fetched_urls.append(url)
        return FetchResult(snapshot=parse_metrics(self.raw, server=server), raw=self.raw)

    async def aclose(self):
        pass


def make_app(servers=None, fetcher=None) -> StrataMonitor:
    if servers is None:
        servers = {"strata": ServerConfig("strata", "Strata", "http://127.0.0.1:8081")}
    cfg = MonitorConfig(servers=servers, default_server=next(iter(servers)))
    return StrataMonitor(config=cfg, fetcher=fetcher or FakeFetcher())


def screen_text(app) -> str:
    strips = app.screen._compositor.render_strips()
    return "\n".join(s.text for s in strips)


def panel_region(app, selector: str):
    w = app.screen.query_one(selector)
    return w.region


class TestLayoutSizes:
    @pytest.mark.parametrize("size", [(102, 50), (80, 35), (120, 60)])
    @pytest.mark.asyncio
    async def test_renders_without_error(self, size):
        app = make_app()
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            text = screen_text(app)
            assert "LIBRETOP" in text
            assert app.screen is not None

    @pytest.mark.asyncio
    async def test_primary_size_no_scroll_and_panels_fit(self):
        """At 102x50 every important panel must be fully visible (not clipped
        below the bottom edge) and panels must not overlap."""
        w, h = 102, 50
        app = make_app()
        async with app.run_test(size=(w, h)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()

            selectors = [
                "#topbar",
                "#ov-panel-decode",
                "#ov-panel-prefill",
                "#ov-panel-hw",
                "#ov-panel-ctx",
                "#ov-panel-cc",
                "#ov-panel-ec",
                "#ov-panel-requests",
                "#footer",
            ]
            regions = []
            for sel in selectors:
                widget = app.screen.query_one(sel)
                assert widget is not None, f"{sel} missing"
                r = widget.region
                regions.append((sel, r))
                # fully on screen
                assert r.x >= 0, f"{sel} left off-screen"
                assert r.y >= 0, f"{sel} top off-screen"
                assert r.x + r.width <= w, f"{sel} right clipped ({r.x + r.width} > {w})"
                assert r.y + r.height <= h, f"{sel} bottom clipped ({r.y + r.height} > {h})"

            # no overlap between the major row panels
            def overlap(a, b):
                return not (a.x + a.width <= b.x or b.x + b.width <= a.x or
                            a.y + a.height <= b.y or b.y + b.height <= a.y)

            ids = [s for s, _ in regions]
            for i in range(len(regions)):
                for j in range(i + 1, len(regions)):
                    si, ri = regions[i]
                    sj, rj = regions[j]
                    # topbar/footer are full-width bars; skip adjacency checks
                    # against them, but check the content panels pairwise.
                    if {si, sj} & {"#topbar", "#footer"}:
                        continue
                    assert not overlap(ri, rj), f"{si} overlaps {sj}"
            assert ids  # sanity: regions were collected

            # the screen content must fit without vertical scrolling
            assert app.screen.virtual_size.height <= h, (
                f"screen virtual height {app.screen.virtual_size.height} > {h}"
            )
            assert app.screen.scroll_offset.y == 0

    @pytest.mark.asyncio
    async def test_recent_requests_table_visible(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            text = screen_text(app)
            assert "RECENT REQUESTS" in text
            # at least one request row rendered
            assert "stop" in text or "length" in text


class TestNavigation:
    @pytest.mark.parametrize(
        "key,marker",
        [
            ("2", "REQUEST DETAIL"),
            ("3", "PREFIX REUSE"),
            ("4", "GPU TEMP"),
            ("5", "MONITOR SESSION"),
        ],
    )
    @pytest.mark.asyncio
    async def test_switch_views(self, key, marker):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.press(key)
            await pilot.pause()
            await pilot.pause()
            assert marker in screen_text(app)

    @pytest.mark.asyncio
    async def test_help_toggle(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.press("question_mark")
            await pilot.pause()
            await pilot.pause()
            assert "Metric notes" in screen_text(app)
            await pilot.press("escape")
            await pilot.pause()
            await pilot.pause()
            assert "RECENT REQUESTS" in screen_text(app)


class TestFreeze:
    @pytest.mark.asyncio
    async def test_freeze_badge_and_flag(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            assert app.frozen is False
            await pilot.press("space")
            await pilot.pause()
            await pilot.pause()
            assert app.frozen is True
            assert "FROZEN" in screen_text(app)
            await pilot.press("space")
            await pilot.pause()
            await pilot.pause()
            assert app.frozen is False

    @pytest.mark.asyncio
    async def test_frozen_does_not_stop_polling(self):
        import asyncio

        fetcher = FakeFetcher()
        servers = {"strata": ServerConfig("strata", "Strata", "http://127.0.0.1:8081")}
        cfg = MonitorConfig(servers=servers, refresh_interval=0.05)
        app = StrataMonitor(config=cfg, fetcher=fetcher)
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            before = len(fetcher.fetched_urls)
            await pilot.press("space")  # freeze display
            await pilot.pause()
            # let the poll loop run several ticks (real time, short interval)
            await asyncio.sleep(0.25)
            await pilot.pause()
            assert app.frozen is True
            assert len(fetcher.fetched_urls) > before  # still polling


class TestTheme:
    @pytest.mark.asyncio
    async def test_cycle_theme(self):
        # B-04 extended the cycle from two to eight themes; the full
        # eight-theme cycle is covered in test_themes.py.
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            assert str(app.theme) == "catppuccin-mocha"
            await pilot.press("t")
            await pilot.pause()
            assert str(app.theme) == "catppuccin-macchiato"
            await pilot.press("t")
            await pilot.pause()
            assert str(app.theme) == "dracula"


class TestServerSwitching:
    @pytest.mark.asyncio
    async def test_tab_switches_server(self):
        fetcher = FakeFetcher()
        servers = {
            "strata": ServerConfig("strata", "Strata", "http://127.0.0.1:8081"),
            "xestrata": ServerConfig("xestrata", "XeStrata", "http://127.0.0.1:8082"),
        }
        app = make_app(servers=servers, fetcher=fetcher)
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            assert app.active_server.key == "strata"
            await pilot.press("tab")
            await pilot.pause()
            await pilot.pause()
            assert app.active_server.key == "xestrata"
            # topbar reflects the new server
            assert "XeStrata" in screen_text(app)
            # wraps back around
            await pilot.press("tab")
            await pilot.pause()
            await pilot.pause()
            assert app.active_server.key == "strata"

    @pytest.mark.asyncio
    async def test_server_sessions_not_mixed(self):
        servers = {
            "strata": ServerConfig("strata", "Strata", "http://127.0.0.1:8081"),
            "xestrata": ServerConfig("xestrata", "XeStrata", "http://127.0.0.1:8082"),
        }
        app = make_app(servers=servers)
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            strata_session = app.sessions.get("strata")
            assert strata_session.last_snapshot is not None
            xex_session = app.sessions.get("xestrata")
            # xestrata has never been fetched yet -> no snapshot mixed in
            assert xex_session.last_snapshot is None


class TestOfflineHandling:
    @pytest.mark.asyncio
    async def test_offline_shows_badge_and_keeps_last(self):
        class FailingFetcher(FakeFetcher):
            async def fetch(self, url, server="", full=False):
                from libretop.history import FetchError

                self.fetched_urls.append(url)
                return FetchResult(error=FetchError("offline", "connection refused"))

        app = make_app(fetcher=FailingFetcher())
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            text = screen_text(app)
            assert "OFFLINE" in text
            # no snapshot -> placeholders render as em-dash, no crash
            assert "—" in text

    @pytest.mark.asyncio
    async def test_server_dropping_after_uptime_keeps_last_marked_stale(self):
        """Server works, then goes down: last values stay visible but the
        state is clearly marked offline/stale."""
        import asyncio

        from libretop.history import FetchError

        class FlakyFetcher(FakeFetcher):
            def __init__(self):
                super().__init__()
                self.fail = False

            async def fetch(self, url, server="", full=False):
                self.fetched_urls.append(url)
                if self.fail:
                    return FetchResult(error=FetchError("offline", "refused"))
                return await super().fetch(url, server)

        fetcher = FlakyFetcher()
        cfg = MonitorConfig(
            servers={"strata": ServerConfig("strata", "Strata", "http://x:8081")},
            refresh_interval=0.1,
        )
        app = StrataMonitor(config=cfg, fetcher=fetcher)
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await asyncio.sleep(0.3)
            await pilot.pause()
            session = app.sessions.get("strata")
            assert session.last_snapshot is not None  # came up fine
            fetcher.fail = True
            await asyncio.sleep(0.35)
            await pilot.pause()
            # last snapshot is retained, error recorded
            assert session.last_snapshot is not None
            assert session.last_error is not None
            text = screen_text(app)
            assert "OFFLINE" in text
            assert "STALE" in text
            # the last known decode speed is still shown on the panel
            assert "last 154.9" in text

class TestOverviewRevision:
    """Checks for the revised Overview: idle last-request context, expert
    hit rate row and responsive Recent-Requests column tiers."""

    @pytest.mark.asyncio
    async def test_idle_shows_last_request_context(self):
        """Idle with a completed request: the panel shows that request's
        context size, labelled 'Last request' (not presented as live KV
        residency)."""
        from libretop import derived as d

        app = make_app()  # fixture: live idle, 11 requests, req0 13719+385
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            text = screen_text(app)
            assert "Last request" in text
            assert d.fmt_tokens(13719 + 385) in text

    @pytest.mark.asyncio
    async def test_active_shows_live_context_without_label(self):
        from libretop import derived as d

        raw = json.loads(json.dumps(FIXTURE))
        raw["live"].update(
            {
                "state": "generating",
                "phase": "generating",
                "prompt_tokens": 5000,
                "generated": 250,
            }
        )
        app = make_app(fetcher=FakeFetcher(raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            text = screen_text(app)
            assert "Last request" not in text
            assert d.fmt_tokens(5250) in text

    @pytest.mark.asyncio
    async def test_expert_cache_hit_rate_row(self):
        from libretop import derived as d

        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            text = screen_text(app)
            # real hit rate of the last request (0.996), distinct from coverage
            assert "Hit rate" in text
            assert d.fmt_pct(0.996, 1) in text

    @pytest.mark.parametrize(
        "width,expected_headers,absent_headers",
        [
            (102, ["Prefill", "Expert", "MTP", "TTFT"], []),
            (80, ["Prefill", "Expert"], ["MTP", "TTFT"]),
            (60, [], ["Prefill", "Expert", "Prompt"]),
        ],
    )
    @pytest.mark.asyncio
    async def test_table_column_tiers(self, width, expected_headers, absent_headers):
        from textual.widgets import DataTable

        app = make_app()
        async with app.run_test(size=(width, 35)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            table = app.screen.query_one("#ov-table", DataTable)
            headers = [str(c.label.plain) for c in table.columns.values()]
            for h in expected_headers:
                assert h in headers, (width, headers)
            for h in absent_headers:
                assert h not in headers, (width, headers)
            # core columns always present, Dur never truncated away
            for h in ("Time", "Finish", "Output", "tok/s", "Dur"):
                assert h in headers, (width, headers)

    @pytest.mark.asyncio
    async def test_hardware_gauges_share_bar_columns(self):
        """All hardware gauges render their bar between the same columns."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            from libretop.widgets import GaugeBar

            lines = [
                app.screen.query_one(sel, GaugeBar).render().plain
                for sel in ("#ov-gpu", "#ov-vram", "#ov-ram", "#ov-power")
            ]

            def span(line):
                s = line.index("━")
                track = [i for i, ch in enumerate(line) if ch == "━"]
                return s, max(track)

            spans = [span(t) for t in lines]
            assert spans[0] == spans[1] == spans[2] == spans[3], lines


def _fill_colour(text) -> str | None:
    """Hex colour of the first ━ run (the filled part) of a rendered gauge."""
    plain = text.plain
    for span in text._spans:
        seg = plain[span.start : span.end]
        if "━" in seg:
            for tok in str(span.style).split():
                if tok.startswith("#"):
                    return tok
    return None


class TestVisualRevision:
    """Thin-bar / colour-semantics revision checks at the app level."""

    @pytest.mark.asyncio
    async def test_prefill_shows_last_from_request_history_when_idle(self):
        """Idle: the Prefill panel shows the last measured prefill speed from
        the request history, labelled 'last' (like Decode)."""
        from libretop import derived as d

        app = make_app()  # fixture: idle live, requests carry prompt_read/prompt_ms
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            text = screen_text(app)
            req0 = FIXTURE["requests"][0]
            expected = d.fmt_num(req0["prompt_read"] / (req0["prompt_ms"] / 1000.0), 0)
            assert "last" in text
            assert expected in text, (expected, text)

    @pytest.mark.asyncio
    async def test_overview_table_is_not_focusable(self):
        """The read-only Recent Requests preview never takes focus, so its body
        stays on the panel Base background (no focus tint)."""
        from textual.widgets import DataTable

        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            table = app.screen.query_one("#ov-table", DataTable)
            assert table.can_focus is False
            assert app.focused is not table

    @pytest.mark.asyncio
    async def test_theme_change_updates_widget_colours(self):
        """Cycling Mocha -> Macchiato re-colours the widgets (semantic colours
        follow the active theme's official shades)."""
        from libretop import themes as T
        from libretop.widgets import GaugeBar

        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            gauge = app.screen.query_one("#ov-gpu", GaugeBar)
            gauge.set(0.5, value_text="50%")
            mocha_fill = _fill_colour(gauge.render())
            assert mocha_fill == T.MOCHA["mauve"], mocha_fill

            await pilot.press("t")  # cycle to Macchiato
            await pilot.pause()
            await pilot.pause()
            gauge.set(0.5, value_text="50%")
            mac_fill = _fill_colour(gauge.render())
            assert mac_fill == T.MACCHIATO["mauve"], mac_fill
            assert mac_fill != mocha_fill


class TestStableScales:
    """App-level stable peak-hold chart scale behaviour."""

    @pytest.mark.asyncio
    async def test_decode_chart_uses_the_session_scale(self):
        from libretop.widgets import BrailleChart

        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            chart = app.screen.query_one("#ov-decode-chart", BrailleChart)
            sess = app.sessions.get("strata")
            assert chart._scale_max == sess.scale_max("tok_s")
            assert chart._scale_max == 200.0  # configured default

    @pytest.mark.asyncio
    async def test_scale_survives_theme_resize_and_screen_switch(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            sess = app.sessions.get("strata")
            before = sess.scale_max("tok_s")
            await pilot.press("t")  # theme cycle
            await pilot.pause()
            await pilot.pause()
            assert sess.scale_max("tok_s") == before
            await pilot.resize_terminal(80, 35)  # resize
            await pilot.pause()
            await pilot.pause()
            assert sess.scale_max("tok_s") == before
            app.screen.show_view("hardware")  # screen switch
            await pilot.pause()
            await pilot.pause()
            app.screen.show_view("overview")
            await pilot.pause()
            await pilot.pause()
            assert sess.scale_max("tok_s") == before

    @pytest.mark.asyncio
    async def test_manual_reset_key_S(self):
        import copy

        raw = copy.deepcopy(FIXTURE)
        raw["history"]["tok_s"] = [250.0] * 10 + [0.0] * 50
        # Long refresh interval: the first fetch grows the scale to 300 and no
        # later poll re-grows it between the reset and the assertion.
        cfg = MonitorConfig(
            servers={"strata": ServerConfig("strata", "Strata", "http://x:8081")},
            refresh_interval=100.0,
        )
        app = StrataMonitor(config=cfg, fetcher=FakeFetcher(raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            sess = app.sessions.get("strata")
            assert sess.scale_max("tok_s") == 300.0  # grew from 250
            await pilot.press("S")
            await pilot.pause()
            await pilot.pause()
            assert sess.scale_max("tok_s") == 200.0  # reset to the default


class TestPanelAlignment:
    """Panel content alignment: vertical centring + flush-left labels + a
    stable content position across Idle / Generating."""

    @pytest.mark.asyncio
    async def test_info_panels_vertically_centred(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            for pid in ("#ov-panel-hw", "#ov-panel-ctx", "#ov-panel-cc", "#ov-panel-ec"):
                panel = app.screen.query_one(pid)
                assert panel.styles.align_vertical == "middle", pid

    @pytest.mark.asyncio
    async def test_content_gauge_labels_flush_left(self):
        from libretop.widgets import GaugeBar

        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            for sel in ("#ov-ctx-bar", "#ov-cc-bar", "#ov-ec-bar"):
                line = app.screen.query_one(sel, GaugeBar).render().plain
                assert not line.startswith(" "), sel  # no leading indent

    @pytest.mark.asyncio
    async def test_active_context_position_stable_idle_vs_generating(self):
        import copy

        gen_raw = copy.deepcopy(FIXTURE)
        gen_raw["live"].update(
            {
                "state": "generating",
                "phase": "generating",
                "prompt_tokens": 5000,
                "generated": 250,
                "tok_s": 100.0,
                "tok_s_mean": 100.0,
            }
        )
        app = make_app()  # idle fixture
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            idle_reuse = app.screen.query_one("#ov-ctx-reuse").region
            idle_gen = app.screen.query_one("#ov-ctx-gen").region

        cfg = MonitorConfig(
            servers={"strata": ServerConfig("strata", "Strata", "http://x:8081")},
            default_server="strata",
        )
        app2 = StrataMonitor(config=cfg, fetcher=FakeFetcher(gen_raw))
        async with app2.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            gen_reuse = app2.screen.query_one("#ov-ctx-reuse").region
            gen_gen = app2.screen.query_one("#ov-ctx-gen").region

        assert idle_reuse == gen_reuse
        assert idle_gen == gen_gen


# ---------------------------------------------------------------------------
# Revision 4: geometric vertical centring + hybrid Prefill Activity chart
# ---------------------------------------------------------------------------


def _content_geometry(app, pid: str):
    """(top_free, bottom_free) of the *visible* content group inside a panel.

    Hidden widgets (``display: none`` at short breakpoints) are excluded so the
    measurement reflects what is actually rendered.
    """
    panel = app.screen.query_one(pid)
    cr = panel.content_region
    kids = sorted(
        (
            c
            for c in panel.children
            if getattr(c.styles, "display", "block") != "none" and c.region.height > 0
        ),
        key=lambda c: c.region.y,
    )
    if not kids:
        return None
    top = kids[0].region.y - cr.y
    bot = (cr.y + cr.height) - (kids[-1].region.y + kids[-1].region.height)
    return top, bot


class TestPanelCentringGeometry:
    """Geometric proof that the four info panels actually centre their content
    group — not merely that ``align-vertical: middle`` is set."""

    INFO_PANELS = ("#ov-panel-hw", "#ov-panel-ctx", "#ov-panel-cc", "#ov-panel-ec")

    @pytest.mark.parametrize("size", [(102, 50), (120, 60)])
    @pytest.mark.asyncio
    async def test_content_group_vertically_centred(self, size):
        app = make_app()
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            for pid in self.INFO_PANELS:
                geom = _content_geometry(app, pid)
                assert geom is not None, pid
                top, bot = geom
                assert abs(top - bot) <= 1, f"{pid} at {size}: free above={top} below={bot}"

    @pytest.mark.asyncio
    async def test_centring_stable_across_server_states(self):
        """Idle vs Reading vs Generating must not shift the content group."""
        import copy

        reading = copy.deepcopy(FIXTURE)
        reading["live"].update(
            {
                "state": "reading",
                "prefill_tok_s_mean": 400.0,
                "prompt_tokens": 5000,
                "prompt_read": 250,
                "prompt_total": 5000,
            }
        )
        generating = copy.deepcopy(FIXTURE)
        generating["live"].update(
            {
                "state": "generating",
                "phase": "generating",
                "prompt_tokens": 5000,
                "generated": 250,
                "tok_s": 100.0,
                "tok_s_mean": 100.0,
            }
        )
        shots = {}
        for name, raw in (("idle", FIXTURE), ("reading", reading), ("generating", generating)):
            app = make_app(fetcher=FakeFetcher(raw))
            async with app.run_test(size=(102, 50)) as pilot:
                await pilot.pause()
                await pilot.pause()
                await pilot.pause()
                shots[name] = {pid: _content_geometry(app, pid) for pid in self.INFO_PANELS}
        assert shots["idle"] == shots["reading"] == shots["generating"]

    @pytest.mark.asyncio
    async def test_horizontal_alignment_preserved(self):
        """Every content row starts at the panel's left content edge (the
        centring change must not disturb the approved horizontal alignment)."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            for pid in self.INFO_PANELS:
                panel = app.screen.query_one(pid)
                cr = panel.content_region
                for c in panel.children:
                    if getattr(c.styles, "display", "block") == "none" or c.region.height == 0:
                        continue
                    assert c.region.x == cr.x, f"{pid}: child {c.id} not flush left"

    @pytest.mark.asyncio
    async def test_visibility_wins_when_space_short(self):
        """At a short terminal the panels are tight; content stays visible and
        top-aligned rather than being pushed out by centring."""
        app = make_app()
        async with app.run_test(size=(80, 35)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            for pid in ("#ov-panel-hw", "#ov-panel-ctx", "#ov-panel-cc"):
                panel = app.screen.query_one(pid)
                cr = panel.content_region
                kids = sorted(
                    (
                        c
                        for c in panel.children
                        if getattr(c.styles, "display", "block") != "none" and c.region.height > 0
                    ),
                    key=lambda c: c.region.y,
                )
                assert kids, pid
                # first row visible at/inside the interior top; nothing above it
                assert kids[0].region.y >= cr.y, pid


class TestPrefillTimelineApp:
    """App-level wiring of the PREFILL timeline chart (server history base +
    backfilled short prefills)."""

    @pytest.mark.asyncio
    async def test_panel_titled_prefill(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            assert app.screen.query_one("#ov-panel-prefill").panel_title == "PREFILL"

    @pytest.mark.asyncio
    async def test_chart_uses_prefill_series(self):
        from libretop.widgets import BrailleChart

        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            chart = app.screen.query_one("#ov-prefill-chart", BrailleChart)
            sess = app.sessions.get("strata")
            snap = app.monitor_state().snapshot
            # the chart plots the server timeline augmented with backfills
            assert chart._series == sess.prefill_series(snap)

    @pytest.mark.asyncio
    async def test_timeline_survives_theme_screen_and_size_changes(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            sess = app.sessions.get("strata")
            before = list(sess.prefill_series(app.monitor_state().snapshot))
            await pilot.press("t")  # theme cycle
            await pilot.resize_terminal(80, 35)  # terminal resize
            await pilot.pause()
            await pilot.pause()
            app.screen.show_view("hardware")  # screen switch away and back
            await pilot.pause()
            await pilot.pause()
            app.screen.show_view("overview")
            await pilot.pause()
            await pilot.pause()
            after = list(sess.prefill_series(app.monitor_state().snapshot))
            assert after == before  # timeline/history preserved across UI changes


class TestHeaderSpacer:
    """The header carries one truly empty terminal line below the model line
    (visual separation), without changing theme, alignment or the fit."""

    @pytest.mark.asyncio
    async def test_header_has_truly_empty_spacer_line(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            topbar = app.screen.query_one("#topbar")
            assert topbar.region.height == 3, "header must be three lines tall"
            lines = [s.text for s in app.screen._compositor.render_strips()]
            assert len(lines) == 50
            assert "LIBRETOP" in lines[0]  # identity line
            assert lines[1].strip() != ""  # model line keeps its content
            assert lines[2].strip() == "", "spacer line must be truly empty"
            # content starts immediately below; everything still fits
            assert "DECODE" in lines[3] or "PREFILL" in lines[3]
            assert app.screen.query_one("#footer").region.y + 1 == 50

    @pytest.mark.asyncio
    async def test_spacer_survives_theme_and_resize(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            await pilot.press("t")  # theme cycle keeps the header structure
            await pilot.pause()
            await pilot.pause()
            lines = [s.text for s in app.screen._compositor.render_strips()]
            assert lines[2].strip() == ""
            assert app.screen.query_one("#topbar").region.height == 3


class TestPrefillRenderingAidsApp:
    """End-to-end: the PREFILL chart shows a very short/low recorded prefill
    as exactly one dot above the zero axis, on a stable one-dot-column grid,
    through the real session -> chart pipeline (synthetic data only)."""

    @pytest.mark.asyncio
    async def test_prefill_chart_enables_the_rendering_aids(self):
        from libretop.widgets import BrailleChart

        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            chart = app.screen.query_one("#ov-prefill-chart", BrailleChart)
            assert chart._min_positive_height, "tiny prefills must stay visible"
            assert chart._stable_columns, "history columns must keep their width"
            assert chart._axis_baseline, "zero axis must be a continuous base"

    @pytest.mark.asyncio
    async def test_short_prefill_renders_one_dot_above_axis(self):
        import copy

        from libretop.widgets import BrailleChart

        # idle prefill history (all zeros) + one recorded short prefill
        raw = copy.deepcopy(FIXTURE)
        raw["history"]["prefill_tok_s_mean"] = [0.0] * len(
            raw["history"]["prefill_tok_s_mean"]
        )
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            sess = app.sessions.get("strata")
            snap = app.monitor_state().snapshot
            chart = app.screen.query_one("#ov-prefill-chart", BrailleChart)
            assert chart._scale_max and chart._scale_max >= 2500  # seeded 3000
            # 20 tok/s on a 3000 scale: the plain renderer would round this
            # onto the zero axis and it would vanish.
            sess._backfilled_prefills.append((snap.time - 4, 20.0))
            app._apply_current()
            await pilot.pause()
            await pilot.pause()

            # the series really carries the recorded activity ...
            series = sess.prefill_series(app.monitor_state().snapshot)
            assert 20.0 in series, "recorded short prefill must reach the chart"
            # ... and renders as exactly ONE dot column, exactly one dot above
            # the zero axis (bottom braille row = axis, third row = the dot).
            lines = chart.render().plain.split("\n")
            bottom = lines[-1]
            tall = 0
            for ch in bottom:
                cp = ord(ch)
                if not (0x2800 <= cp <= 0x28FF):
                    continue  # scale label / padding, not a braille cell
                bits = cp - 0x2800
                if bits & 0x24:  # third dot row (dy 2): above the axis
                    tall += 1
                    assert not bits & 0x11, "exactly one dot above the axis"
            assert tall == 1, f"expected one visible dot column, got {tall}"


class TestHistoryPrefillAvg:
    """The History screen's server-totals "Prefill avg" must aggregate the
    *actually processed* tokens — cache-served tokens must never inflate it."""

    @pytest.mark.asyncio
    async def test_prefill_avg_excludes_cache_tokens(self):
        import copy

        raw = copy.deepcopy(FIXTURE)
        # live-like totals: 99.1 % of the prompt tokens came from the cache.
        # Old formula: 77 408 331 / 448.36 s = "172646 tok/s" (bogus).
        # Correct:     692 172 processed / 448.36 s = "1544 tok/s".
        raw["totals"].update(
            {
                "requests": 357,
                "prompt_tokens": 77_408_331,
                "reused": 76_716_159,
                "prompt_ms": 448_363.8,
            }
        )
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            app.screen.show_view("history")
            await pilot.pause()
            await pilot.pause()
            text = screen_text(app)
            assert "1544 tok/s" in text, "aggregate of processed tokens missing"
            assert "172646" not in text, "cache-inflated average still shown"

    @pytest.mark.asyncio
    async def test_prefill_avg_unavailable_without_reliable_totals(self):
        import copy

        raw = copy.deepcopy(FIXTURE)
        raw["totals"].update({"prompt_tokens": None, "reused": None, "prompt_ms": None})
        app = make_app(fetcher=FakeFetcher(raw=raw))
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            app.screen.show_view("history")
            await pilot.pause()
            await pilot.pause()
            row = app.screen.query_one("#hist-t-prefill")
            assert row.render().plain.rstrip().endswith("—"), (
                "missing totals must show the unavailable marker, not a number"
            )
