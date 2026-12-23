"""Clickable footer navigation tests.

Every footer entry is clickable with the left mouse button and dispatches
the *same* action its key binding runs (both paths are exercised here — the
bindings themselves are derived from the declarative ``NAV_ITEMS`` list, so
there is no second implementation of any action). The active tab stays
highlighted, hovering highlights an entry via Textual's native ``:hover``
pseudo-class and restores it on leave, clicks never move focus (the requests
table keeps its cursor/scroll), empty space between entries does nothing,
and the bar survives theme changes, resizes and both themes.

Synthetic/stored data only — no inference is performed.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from textual.widgets import DataTable

from libretop.app import StrataMonitor
from libretop.client import FetchResult
from libretop.config import MonitorConfig, ServerConfig
from libretop.models import parse_metrics
from libretop.screens.base import (
    NAV_HINTS,
    NAV_ITEMS,
    NAV_LADDER,
    NAV_TABS,
    FooterBar,
    MonitorScreen,
    NavItemWidget,
    nav_text,
)
from libretop.screens.requests_screen import RequestsView

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "strata_metrics.json").read_text())


class FakeFetcher:
    def __init__(self, raw=None):
        self.raw = raw if raw is not None else FIXTURE

    async def fetch(self, url, server="", full=False):
        return FetchResult(snapshot=parse_metrics(self.raw, server=server), raw=self.raw)

    async def aclose(self):
        pass


def make_app(fetcher=None, servers=None) -> StrataMonitor:
    cfg = MonitorConfig(
        servers=servers or {
            "strata": ServerConfig("strata", "Strata", "http://127.0.0.1:8081")
        },
        default_server="strata",
    )
    return StrataMonitor(config=cfg, fetcher=fetcher or FakeFetcher())


def two_servers() -> dict:
    return {
        "alpha": ServerConfig("alpha", "Alpha", "http://alpha:8081"),
        "beta": ServerConfig("beta", "Beta", "http://beta:8081"),
    }


def bulk_raw(n: int = 40) -> dict:
    """The stored capture with ``n`` synthetic requests (scroll material)."""
    base = FIXTURE["requests"][0]
    reqs = []
    for i in range(n):
        r = dict(base)
        r["id"] = f"bulk-{i:03d}"
        r["time"] = FIXTURE["time"] - i * 30.0
        reqs.append(r)
    raw = copy.deepcopy(FIXTURE)
    raw["requests"] = reqs
    return raw


async def settle(pilot) -> None:
    await pilot.pause()
    await pilot.pause()
    await pilot.pause()


def footer_strip(app) -> str:
    fb = app.screen.query_one("#footer", FooterBar)
    return app.screen._compositor.render_strips()[fb.region.y].text


VIEW_TABS = [
    ("nav-overview", "overview"),
    ("nav-requests", "requests"),
    ("nav-cache", "cache"),
    ("nav-hardware", "hardware"),
    ("nav-history", "history"),
    ("nav-servers", "servers"),
]

# A distinctive fragment of each view's rendered content, used to confirm the
# view is *actually on screen* (not merely that its widget is display:block).
VIEW_CONTENT = {
    "overview": "RECENT REQUESTS",
    "requests": "REQUEST HISTORY",
    "cache": "CACHE EVENTS",
    "hardware": "GPU UTILIZATION %",
    "history": "MONITOR SESSION",
    "servers": "SERVERS",
}

#: view key -> the digit that opens it
VIEW_KEY = {"overview": "1", "requests": "2", "cache": "3",
            "hardware": "4", "history": "5", "servers": "6"}


def start_key(view: str) -> str:
    return VIEW_KEY[view]


# ---------------------------------------------------------------------------
# click navigation
# ---------------------------------------------------------------------------


class TestClickViewTabs:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("item_id, view", VIEW_TABS)
    async def test_click_tab_switches_view(self, item_id, view):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            await pilot.click(f"#{item_id}", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == view
            # exactly the clicked view is the visible one
            for vkey, wid in app.screen.VIEWS.items():
                w = app.screen.query_one(f"#{wid}")
                assert w.styles.display == ("block" if vkey == view else "none")
            # and its content is really in the terminal render (not merely a
            # display:block flag on a widget that never drew)
            rendered = "\n".join(
                s.text for s in app.screen._compositor.render_strips()
            )
            assert VIEW_CONTENT[view] in rendered, (
                f"{view} content {VIEW_CONTENT[view]!r} not rendered"
            )

    @pytest.mark.asyncio
    async def test_whole_entry_text_is_clickable(self):
        """The entire entry — key hint *and* label — is the click target,
        not just the shortcut character."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            item = app.screen.query_one("#nav-history", NavItemWidget)
            # click the very last character of the label ("[5]History")
            await pilot.click("#nav-history", offset=(item.size.width - 1, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "history"


class TestClickActions:
    @pytest.mark.asyncio
    async def test_click_server_switches_server(self):
        app = make_app(servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            assert app.active_index == 0
            await pilot.click("#nav-cycle_server", offset=(2, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.active_index == 1
            await pilot.click("#nav-cycle_server", offset=(2, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.active_index == 0

    @pytest.mark.asyncio
    async def test_click_server_single_server_is_safe(self):
        app = make_app()  # one server only -> notify, never crash
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            await pilot.click("#nav-cycle_server", offset=(2, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.active_index == 0

    @pytest.mark.asyncio
    async def test_click_freeze_toggles_and_badge(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            await pilot.click("#nav-toggle_freeze", offset=(2, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.frozen is True
            assert "⏸ FROZEN" in footer_strip(app)
            fz = app.screen.query_one("#nav-toggle_freeze", NavItemWidget)
            assert "frozen-badge" in fz.classes
            # the other hints collapse while frozen (previous behaviour)
            assert app.screen.query_one("#nav-cycle_theme").styles.display == "none"
            # clicking the badge resumes
            await pilot.click("#nav-toggle_freeze", offset=(2, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.frozen is False
            # "Freeze" is present in both the full and compact hint variants
            assert "Freeze" in footer_strip(app)
            assert "⏸ FROZEN" not in footer_strip(app)

    @pytest.mark.asyncio
    async def test_click_theme_cycles(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            assert str(app.theme) == "catppuccin-mocha"
            await pilot.click("#nav-cycle_theme", offset=(2, 0))
            await pilot.pause()
            await pilot.pause()
            assert str(app.theme) == "catppuccin-macchiato"
            await pilot.click("#nav-cycle_theme", offset=(2, 0))
            await pilot.pause()
            await pilot.pause()
            # B-04 extended the cycle to eight themes: after Macchiato comes
            # Dracula (the full eight-step cycle is covered in test_themes.py)
            assert str(app.theme) == "dracula"

    @pytest.mark.asyncio
    async def test_click_quit_exits(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            await pilot.click("#nav-quit_monitor", offset=(2, 0))
            await pilot.pause()
            assert app.is_running is False


# ---------------------------------------------------------------------------
# keyboard control preserved
# ---------------------------------------------------------------------------


class TestKeyboardPreserved:
    @pytest.mark.asyncio
    async def test_number_keys_switch_views(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            for key, view in [
                ("2", "requests"), ("5", "history"), ("6", "servers"),
                ("3", "cache"), ("1", "overview"), ("4", "hardware"),
            ]:
                await pilot.press(key)
                await pilot.pause()
                await pilot.pause()
                assert app.screen.active_view == view
                rendered = "\n".join(
                    s.text for s in app.screen._compositor.render_strips()
                )
                assert VIEW_CONTENT[view] in rendered, (
                    f"key {key} -> {view}: content not rendered"
                )

    @pytest.mark.asyncio
    async def test_servers_navigation_from_every_view_and_back(self):
        """[6]/click reaches Servers from each view, and Servers returns to
        each — with the Servers content really rendered on arrival."""
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            for start in ("overview", "requests", "cache", "hardware", "history"):
                await pilot.press(start_key(start))
                await pilot.pause()
                await pilot.pause()
                # navigate to Servers via the key
                await pilot.press("6")
                await pilot.pause()
                await pilot.pause()
                assert app.screen.active_view == "servers"
                assert "SERVERS" in "\n".join(
                    s.text for s in app.screen._compositor.render_strips()
                )
                # and back via the click on the origin tab
                await pilot.click(f"#nav-{start}", offset=(1, 0))
                await pilot.pause()
                await pilot.pause()
                assert app.screen.active_view == start

    @pytest.mark.asyncio
    async def test_servers_navigation_works_while_polling(self, tmp_path):
        """The live poll loop applies state every tick; Servers navigation
        must still work (and stick) under it."""
        app = make_app()  # default FakeFetcher stands in for the poll loop
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            await pilot.press("6")
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "servers"
            # let several poll ticks run
            for _ in range(3):
                await pilot.pause()
                await pilot.pause()
            assert app.screen.active_view == "servers"
            assert "SERVERS" in "\n".join(
                s.text for s in app.screen._compositor.render_strips()
            )

    @pytest.mark.asyncio
    async def test_tab_space_t_keys(self):
        app = make_app(servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            await pilot.press("tab")
            await pilot.pause()
            await pilot.pause()
            assert app.active_index == 1
            await pilot.press("space")
            await pilot.pause()
            await pilot.pause()
            assert app.frozen is True
            await pilot.press("space")
            await pilot.pause()
            await pilot.pause()
            assert app.frozen is False
            await pilot.press("t")
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            assert str(app.theme) == "catppuccin-macchiato"

    @pytest.mark.asyncio
    async def test_help_escape_and_extras(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            await pilot.click("#nav-cache", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            await pilot.press("?")
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "help"
            await pilot.press("escape")
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "cache"
            # r (refresh) and S (reset scales) keep working
            session = app.sessions.get("strata")
            resets = {"n": 0}
            orig = session.reset_scales
            session.reset_scales = lambda: (resets.__setitem__("n", resets["n"] + 1),
                                            orig())[1]
            await pilot.press("r")
            await pilot.pause()
            await pilot.pause()
            await pilot.press("S")
            await pilot.pause()
            await pilot.pause()
            assert resets["n"] == 1

    @pytest.mark.asyncio
    async def test_q_key_quits(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            await pilot.press("q")
            await pilot.pause()
            assert app.is_running is False

    def test_bindings_derived_from_nav_items(self):
        """Keyboard and mouse share one declarative source: every NAV_ITEMS
        entry's key is bound to its action on the screen."""
        bound = {b.key: b.action for b in MonitorScreen.BINDINGS}
        for item in NAV_ITEMS:
            assert bound[item.key] == item.action, item
        # the extras without a footer entry are still bound
        assert bound["r"] == "refresh_now"
        assert bound["S"] == "reset_scales"
        assert bound["question_mark"] == "toggle_help"
        assert bound["escape"] == "close_help"

    def test_every_nav_action_resolves_to_a_method(self):
        """Regression guard: Textual *silently* no-ops an action whose
        ``action_<name>`` method does not exist (run_action just returns
        False), so a missing handler — e.g. the once-absent
        ``action_show_servers`` — makes a nav entry dead while every other
        test still passes. Every NAV_ITEMS action must resolve."""
        for item in NAV_ITEMS:
            assert hasattr(MonitorScreen, f"action_{item.action}"), (
                f"NavItem {item.key!r} dispatches {item.action!r} but "
                f"MonitorScreen has no action_{item.action}"
            )


# ---------------------------------------------------------------------------
# highlighting
# ---------------------------------------------------------------------------


class TestHighlighting:
    @pytest.mark.asyncio
    async def test_active_tab_highlight_follows_view(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)

            def active_ids() -> set:
                return {
                    i.view
                    for i in NAV_TABS
                    if "active" in app.screen.query_one(
                        f"#nav-{i.view}", NavItemWidget
                    ).classes
                }

            assert active_ids() == {"overview"}
            await pilot.click("#nav-cache", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            assert active_ids() == {"cache"}
            await pilot.press("5")
            await pilot.pause()
            await pilot.pause()
            assert active_ids() == {"history"}
            # help keeps the previous view highlighted
            await pilot.press("?")
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "help"
            assert active_ids() == {"history"}
            await pilot.press("escape")
            await pilot.pause()
            await pilot.pause()
            assert active_ids() == {"history"}

    @pytest.mark.asyncio
    async def test_hover_highlights_and_restores(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            item = app.screen.query_one("#nav-cache", NavItemWidget)
            assert not item.mouse_hover
            assert "hover" not in item.get_pseudo_classes()
            # native hover pseudo-class — no manual coordinate handling
            await pilot.hover("#nav-cache", offset=(1, 0))
            await pilot.pause()
            assert item.mouse_hover
            assert "hover" in item.get_pseudo_classes()
            # hovering neither switches the view nor changes the active class
            assert app.screen.active_view == "overview"
            assert "active" not in item.classes
            # leaving restores the original look
            await pilot.hover("#nav-overview", offset=(1, 0))
            await pilot.pause()
            assert not item.mouse_hover
            assert "hover" not in item.get_pseudo_classes()


# ---------------------------------------------------------------------------
# empty space between entries
# ---------------------------------------------------------------------------


class TestEmptySpace:
    @pytest.mark.asyncio
    async def test_click_spacer_does_nothing(self):
        app = make_app()
        async with app.run_test(size=(120, 60)) as pilot:  # wide spacer
            await settle(pilot)
            before = (app.screen.active_view, app.frozen, str(app.theme), app.active_index)
            spacer = app.screen.query_one(".nav-spacer")
            assert spacer.region.width >= 3  # room to click inside it
            await pilot.click(".nav-spacer", offset=(2, 0))
            await pilot.pause()
            await pilot.pause()
            after = (app.screen.active_view, app.frozen, str(app.theme), app.active_index)
            assert before == after

    @pytest.mark.asyncio
    async def test_click_gap_between_tabs_does_nothing(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            first = app.screen.query_one("#nav-overview")
            # the 1-column gap between the first two tabs belongs to the
            # footer itself, not to any entry
            gap_x = first.region.x + first.region.width
            await pilot.click("#footer", offset=(gap_x, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "overview"
            assert app.frozen is False


# ---------------------------------------------------------------------------
# resilience: theme, resize, table interactivity
# ---------------------------------------------------------------------------


class TestResilience:
    @pytest.mark.asyncio
    async def test_navigation_after_theme_change(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            await pilot.press("t")  # -> macchiato
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()
            assert str(app.theme) == "catppuccin-macchiato"
            assert_footer(app, (102, 50))  # footer content is theme-independent
            await pilot.click("#nav-cache", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "cache"
            await pilot.press("1")
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "overview"
            await pilot.click("#nav-cycle_theme", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            # B-04: the cycle now has eight themes — macchiato -> dracula
            assert str(app.theme) == "dracula"
            assert_footer(app, (102, 50))
            # highlighting survived both theme flips; nav still works
            assert "active" in app.screen.query_one(
                "#nav-overview", NavItemWidget
            ).classes
            await pilot.click("#nav-history", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "history"

    @pytest.mark.asyncio
    async def test_navigation_after_resize(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            await pilot.resize_terminal(80, 35)
            await pilot.pause()
            await pilot.pause()
            # hints collapse at 80 columns; tabs and clicks keep working
            assert app.screen.query_one("#nav-toggle_freeze").styles.display == "none"
            await pilot.click("#nav-cache", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "cache"
            await pilot.press("5")
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "history"
            await pilot.resize_terminal(120, 60)
            await pilot.pause()
            await pilot.pause()
            assert app.screen.query_one("#nav-toggle_freeze").styles.display == "block"
            await pilot.click("#nav-overview", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "overview"

    @pytest.mark.asyncio
    async def test_requests_table_stays_interactive(self):
        """Footer clicks never steal focus and never reset the table's
        page/cursor; the table keeps handling its own mouse input."""
        app = make_app(fetcher=FakeFetcher(raw=bulk_raw(40)))
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            await pilot.click("#nav-requests", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            table = app.screen.query_one("#req-table", DataTable)
            view = app.screen.query_one("#view-requests", RequestsView)
            rpp = view._rows_per_page(table)
            assert table.row_count == min(40, rpp)
            # page to the second page and select a row there
            view.page_step(1)
            await pilot.pause()
            await pilot.pause()
            table.move_cursor(row=2)
            await pilot.pause()
            await pilot.pause()
            page, row = view._page, table.cursor_coordinate.row
            # navigate away and back via the footer
            await pilot.click("#nav-cache", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            await pilot.click("#nav-requests", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            table = app.screen.query_one("#req-table", DataTable)
            assert view._page == page, "nav click reset the page"
            assert table.cursor_coordinate.row == row, "nav click reset the selection"
            # footer entries never take focus
            assert not isinstance(app.focused, NavItemWidget)
            # the table still handles its own mouse clicks: move the cursor
            # away, then a click brings it back to the clicked row (offset
            # y=3 -> body row 2; the header occupies y=0)
            table.move_cursor(row=0)
            await pilot.pause()
            await pilot.pause()
            await pilot.click("#req-table", offset=(5, 3))
            await pilot.pause()
            await pilot.pause()
            assert table.cursor_coordinate.row == 2


# ---------------------------------------------------------------------------
# responsiveness & the future sixth entry
# ---------------------------------------------------------------------------


class TestResponsive:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "size", [(80, 35), (90, 40), (100, 45), (102, 50), (110, 50), (120, 60)]
    )
    async def test_footer_layout_per_size(self, size):
        app = make_app()
        async with app.run_test(size=size) as pilot:
            await settle(pilot)
            fb = app.screen.query_one("#footer", FooterBar)
            assert fb.region.height == 1, "footer must stay one line"
            assert fb.region.y + 1 == size[1], "footer must sit on the bottom row"
            strip = footer_strip(app)
            assert len(strip) == size[0]
            assert_footer(app, size)  # ladder-stage-correct content
            # clicks still work at every size
            await pilot.click("#nav-cache", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "cache"
            if FOOTER_EXPECTED[size[0]][1] is not None:
                await pilot.click("#nav-toggle_freeze", offset=(1, 0))
                await pilot.pause()
                await pilot.pause()
                assert app.frozen


class TestSixthItemReadiness:
    def test_sixth_tab_keeps_hints_via_ladder(self):
        """The ``[6]Servers`` tab is integrated through the declarative nav.
        At the priority 102-column width the full forms need 111 columns, so
        the footer steps down the truncation ladder; the stage that fits still
        shows all six tabs and all four action hints, keeping the user's
        priorities (Requests, Servers tab, Server action) in full."""
        avail_102 = 102 - 2
        avail_120 = 120 - 2
        n = len(NAV_LADDER)
        # the full stage does NOT fit at 102 ...
        assert FooterBar._tabs_width(0) + 1 + FooterBar._hints_width(0) > avail_102
        # ... but the least-truncated stage that does keeps the priorities
        best = next(
            v for v in range(n)
            if FooterBar._tabs_width(v) + 1 + FooterBar._hints_width(v) <= avail_102
        )
        tabs_102 = " ".join(nav_text(i, best) for i in NAV_TABS)
        hints_102 = " · ".join(nav_text(i, best) for i in NAV_HINTS)
        assert "[2]Requests" in tabs_102
        assert "[6]Servers" in tabs_102
        assert "Tab Server" in hints_102
        # all six tabs + four hints are present at 102
        assert len(NAV_TABS) == 6 and len(NAV_HINTS) == 4
        # and the full forms fit at 120 columns
        assert FooterBar._tabs_width(0) + 1 + FooterBar._hints_width(0) <= avail_120


# ---------------------------------------------------------------------------
# regression: transient narrow terminals (Herder pane creation)
# ---------------------------------------------------------------------------

# The footer renders the *least-truncated* ladder stage (NAV_LADDER) that fits
# the real available width, hiding the hints only when no stage fits. Expected
# content per terminal width (content area = width - 2):
#
#   80  -> full tabs, hints hidden (no stage fits)
#   90  -> v4 (everything compact) + hints
#   100 -> v3 (+ Requests, Server full) + hints
#   102 -> v2 (+ Requests, History... see below) + hints — the priority size
#   110 -> v1 (+ History full) + hints
#   120 -> v0 (everything full) + hints
FOOTER_EXPECTED = {
    80:  ("[1]Overview [2]Requests [3]Cache [4]Hardware [5]History [6]Servers",
          None),
    90:  ("[1]Overview [2]Req [3]Cache [4]HW [5]Hist [6]Srv",
          "Tab Srv · Spc Freeze · t Theme · q Quit"),
    100: ("[1]Overview [2]Req [3]Cache [4]HW [5]Hist [6]Servers",
          "Tab Server · Spc Freeze · t Theme · q Quit"),
    102: ("[1]Overview [2]Requests [3]Cache [4]HW [5]Hist [6]Servers",
          "Tab Server · Spc Freeze · t Theme · q Quit"),
    110: ("[1]Overview [2]Requests [3]Cache [4]HW [5]History [6]Servers",
          "Tab Server · Spc Freeze · t Theme · q Quit"),
    120: ("[1]Overview [2]Requests [3]Cache [4]Hardware [5]History [6]Servers",
          "Tab Server · Space Freeze · t Theme · q Quit"),
}

HINT_MARKERS = ("Tab Server", "Tab Srv", "Space Freeze", "Spc Freeze",
                "t Theme", "q Quit")


def assert_footer(app, size):
    """Assert the rendered footer matches the ladder stage for ``size``."""
    width = size[0]
    tabs, hints = FOOTER_EXPECTED[width]
    strip = footer_strip(app)
    assert tabs in strip, f"{width}: tabs {tabs!r} missing from {strip!r}"
    if hints is None:
        for marker in HINT_MARKERS:
            assert marker not in strip, f"{width}: hint {marker!r} should be hidden"
    else:
        assert hints in strip, f"{width}: hints {hints!r} missing from {strip!r}"
    return strip


class TestTransientNarrowTerminal:
    """Regression: a transient sub-10-column width (a multiplexer creating
    the pane, or a terminal starting tiny before the real resize) used to
    hide the view tabs *for good* — the narrow-width branch set
    ``display: none`` on every entry and the normal application path only
    ever reset the hints' display, never the tabs'. At 102x50 the left half
    of the footer stayed empty while the hints kept showing.

    These tests assert the **actually rendered strip** (real terminal
    content), not widget existence, declared display or action function —
    which is exactly why the earlier suite missed the regression.
    """

    @pytest.mark.asyncio
    async def test_tabs_restored_after_transient_narrow_resize(self):
        app = make_app()
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            await pilot.resize_terminal(5, 50)  # transient tiny pane
            await pilot.pause()
            await pilot.pause()
            await pilot.resize_terminal(102, 50)  # back to the real size
            await pilot.pause()
            await pilot.pause()
            assert_footer(app, (102, 50))
            # the tabs still navigate after the recovery
            await pilot.click("#nav-cache", offset=(1, 0))
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "cache"

    @pytest.mark.asyncio
    async def test_first_launch_from_tiny_terminal_recovers(self):
        """Herder-style startup: the terminal is created tiny and only then
        resized to the real size — the footer must end up complete."""
        app = make_app()
        async with app.run_test(size=(5, 50)) as pilot:
            await settle(pilot)
            await pilot.resize_terminal(102, 50)
            await pilot.pause()
            await pilot.pause()
            assert_footer(app, (102, 50))

    @pytest.mark.asyncio
    async def test_footer_render_lists_every_entry_at_all_sizes(self):
        for size in ((80, 35), (102, 50), (120, 60)):
            app = make_app()
            async with app.run_test(size=size) as pilot:
                await settle(pilot)
                assert_footer(app, size)


# ---------------------------------------------------------------------------
# mouse button filtering
# ---------------------------------------------------------------------------


class TestMouseButtonFilter:
    @pytest.mark.asyncio
    async def test_right_and_middle_clicks_do_not_trigger(self):
        """Only the left button activates an entry — a right/middle click
        must never switch views, freeze, re-theme, switch servers or quit."""
        app = make_app(servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            before = (
                app.screen.active_view, app.frozen, str(app.theme), app.active_index,
            )
            await pilot.click("#nav-cache", offset=(1, 0), button=3)  # right
            await pilot.click("#nav-quit_monitor", offset=(1, 0), button=2)  # middle
            await pilot.click("#nav-cycle_theme", offset=(1, 0), button=2)
            await pilot.click("#nav-toggle_freeze", offset=(1, 0), button=3)
            await pilot.click("#nav-cycle_server", offset=(1, 0), button=3)
            await pilot.pause()
            await pilot.pause()
            after = (
                app.screen.active_view, app.frozen, str(app.theme), app.active_index,
            )
            assert before == after, "a right/middle click triggered an action"
            assert app.is_running, "quit fired from a non-left click"
            # the left button still triggers
            await pilot.click("#nav-cache", offset=(1, 0), button=1)
            await pilot.pause()
            await pilot.pause()
            assert app.screen.active_view == "cache"