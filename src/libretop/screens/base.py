"""Shared screen chrome and the single monitor screen.

Textual 8's ``switch_screen`` mutates the screen stack asynchronously and was
observed to race with the poll loop under headless testing. To keep the UI
deterministic and stable, the monitor uses **one** persistent screen and
swaps the visibility of view widgets instead of switching screens. Navigation
is therefore a synchronous display toggle with no stack manipulation.

Layout of the screen::

    TopBar      (2 rows)  identity · server · connection · inference · model
    #views      (1fr)     exactly one view visible at a time
    FooterBar   (1 row)   navigation hints
"""

from __future__ import annotations

from dataclasses import dataclass

from rich.text import Text
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.events import Click, Resize
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Static

from ..derived import NA, fmt_age, fmt_tokens
from ..state import MonitorState
from ..widgets import _resolve_color, resolve_style

APP_TITLE = "LIBRETOP"

# Connection badge: symbol + word, so the state never relies on color alone.
# Yellow/red are reserved for genuine caution/error states; a transient
# "connecting" keeps yellow, a live connection green, offline/error red.
CONN_BADGES = {
    "live": ("●", "LIVE", "green"),
    "connecting": ("◌", "CONNECTING", "yellow"),
    "offline": ("●", "OFFLINE", "red"),
    "error": ("●", "ERROR", "red"),
}

# Inference state: Reading/Generating are both *active work* (green, never a
# warning); Idle/Unloaded are neutral. The word always carries the meaning.
STATE_COLORS = {
    "Idle": "subtext0",
    "Reading": "green",
    "Generating": "green",
    "Unloaded": "subtext0",
    "—": "subtext0",
}


def _pad_right(text: Text, width: int) -> None:
    current = text.cell_len
    if current < width:
        text.append(" " * (width - current))


class TopBar(Widget):
    """Three-line application header (identity / model / empty spacer)."""

    DEFAULT_CSS = """
    TopBar {
        height: 3;
        background: $mantle;
        padding: 0 1;
    }
    """

    def __init__(self, id: str | None = None, classes: str | None = None) -> None:
        super().__init__(id=id, classes=classes)
        self._state: MonitorState | None = None

    def set_state(self, state: MonitorState) -> None:
        self._state = state
        self.refresh()

    def render(self):
        state = self._state
        width = self.size.width
        if state is None or width < 8:
            return Text("")

        title_style = "bold " + _resolve_color(self, "mauve")
        dim = _resolve_color(self, "text_secondary")
        sub = _resolve_color(self, "subtext0")
        text_style = _resolve_color(self, "text")

        # ---- line 1: identity · server · connection · inference state
        line1 = Text()
        line1.append(f" {APP_TITLE} ", style=title_style)
        line1.append("· ", style=dim)
        line1.append(state.server_name, style="bold " + text_style)
        port = state.port()
        if port:
            line1.append(f" :{port}", style=dim)
        symbol, word, color = CONN_BADGES.get(state.conn, ("●", "?", "red"))
        line1.append("  ", style=dim)
        line1.append(f"{symbol} {word}", style="bold " + _resolve_color(self, color))

        if state.conn == "live":
            inf = state.inference_state()
            line1.append(" · ", style=dim)
            line1.append(inf, style="bold " + _resolve_color(self, STATE_COLORS.get(inf, "text")))
        elif state.stale_s is not None:
            line1.append(f"  last data {fmt_age(state.stale_s)}", style=dim)
        elif state.error_message:
            line1.append(f"  {state.error_message}", style=dim)

        if state.frozen:
            line1.append("  ⏸ FROZEN", style="bold " + _resolve_color(self, "yellow"))

        # ---- line 2: model line + hints
        snap = state.snapshot
        line2 = Text()
        if snap is not None and snap.engine.model:
            parts = [snap.engine.model]
            if snap.engine.max_context:
                parts.append(f"{fmt_tokens(snap.engine.max_context)} ctx")
            if snap.engine.kv:
                parts.append(f"KV {snap.engine.kv.upper()}")
            if snap.engine.drafting == "mtp" and snap.engine.mtp_max:
                parts.append(f"MTP{snap.engine.mtp_max}")
            if snap.engine.lookup:
                parts.append(f"lookup{snap.engine.lookup}")
            if snap.engine.version:
                parts.append(f"v{snap.engine.version}")
            line2.append(" " + " · ".join(parts), style=sub)
            if not state.live:
                # stale data is a genuine caution -> warning yellow (text marks it)
                line2.append("  · STALE", style="bold " + _resolve_color(self, "warning"))
        else:
            line2.append(" " + (NA if snap is None else "no model info"), style=dim)

        hints = Text()
        if state.theme_short:
            hints.append(state.theme_short, style=_resolve_color(self, "lavender"))
            hints.append(" · ", style=dim)
        hints.append("r Refresh · ? Help", style=dim)

        # ---- fit: line 1 truncates at full width. On line 2 the model line
        # wins: hints are shown only when the model fits beside them.
        def text_width(t: Text) -> int:
            return t.cell_len

        def truncate(t: Text, avail: int) -> None:
            if text_width(t) > avail:
                t.truncate(max(0, avail - 1), overflow="")
                t.append("…", style=dim)

        truncate(line1, width)
        hints_width = text_width(hints)
        model_width = text_width(line2)
        if hints_width and model_width + hints_width > width:
            hints = Text()  # not enough room — give the model the full line
            hints_width = 0
        truncate(line2, max(1, width - hints_width))

        out = Text()
        out.append_text(line1)
        out.append("\n")
        _pad_right(line2, max(0, width - hints_width))
        out.append_text(line2)
        out.append_text(hints)
        return out


@dataclass(frozen=True)
class NavItem:
    """One declarative navigation footer entry.

    ``NAV_ITEMS`` is the single source of truth for the footer: the screen's
    key bindings, the view registry and the footer widgets are all derived
    from it, so keyboard and mouse can never drift apart. Adding a screen
    means adding one item here and registering its view widget — the click
    mechanism and the item positions need no changes, because every entry is
    an independently laid-out widget.

    Truncation for tight widths is *not* stored here: :data:`NAV_LADDER`
    carries the progressive (display, label) overrides, so the footer can
    shrink the fewest items needed instead of abbreviating everything at once.
    """

    kind: str                    # "tab" (switches view) or "hint" (action)
    key: str                     # key triggering the action: "1", "tab", "t"
    display: str                 # key hint shown to the user: "[1]", "Tab", "t"
    label: str                   # description shown beside the key hint
    action: str                  # action name, dispatched via the app's actions
    view: str | None             # view key a tab activates (hints: None)
    priority: bool = False       # priority binding (works while a table is focused)
    frozen_display: str | None = None  # replaces the label while frozen


NAV_ITEMS: tuple[NavItem, ...] = (
    NavItem("tab", "1", "[1]", "Overview", "show_overview", "overview"),
    NavItem("tab", "2", "[2]", "Requests", "show_requests", "requests"),
    NavItem("tab", "3", "[3]", "Cache", "show_cache", "cache"),
    NavItem("tab", "4", "[4]", "Hardware", "show_hardware", "hardware"),
    NavItem("tab", "5", "[5]", "History", "show_history", "history"),
    NavItem("tab", "6", "[6]", "Servers", "show_servers", "servers"),
    NavItem("hint", "tab", "Tab", "Server", "cycle_server", None, priority=True),
    NavItem("hint", "space", "Space", "Freeze", "toggle_freeze", None,
            priority=True, frozen_display="⏸ FROZEN"),
    NavItem("hint", "t", "t", "Theme", "cycle_theme", None),
    NavItem("hint", "q", "q", "Quit", "quit_monitor", None),
)

NAV_TABS = tuple(item for item in NAV_ITEMS if item.kind == "tab")
NAV_HINTS = tuple(item for item in NAV_ITEMS if item.kind == "hint")

#: Progressive footer truncation ladder. Variant ``v`` renders with the
#: *cumulative* overrides ``NAV_LADDER[0..v]`` (each step keyed by
#: ``NavItem.key``, value ``(display, label)``). The footer picks the
#: least-truncated variant that fits the real available width and hides the
#: hints only after the last variant — so items are abbreviated one stage at
#: a time, never all at once. Widths (content = terminal width - 2):
#:
#: ===== ======= ================= =====================================
#: stage tabs    + hints  content   chosen at (terminal width >=)
#: ===== ======= ================= =====================================
#: v0    66      44       111       113
#: v1    60      42       103       105   (Hardware->HW, Space->Spc)
#: v2    57      42       100       102   (+ History->Hist)
#: v3    52      42       95        97    (+ Requests->Req)
#: v4    48      39       88        90    (+ Servers->Srv, Server->Srv)
#: —     tabs only, hints hidden below 90 columns
#: ===== ======= ================= =====================================
NAV_LADDER: tuple[dict[str, tuple[str, str]], ...] = (
    {},                                                # 0: everything full
    {"4": ("[4]", "HW"), "space": ("Spc", "Freeze")},  # 1: the two longest
    {"5": ("[5]", "Hist")},                            # 2: + History
    {"2": ("[2]", "Req")},                             # 3: + Requests
    {"6": ("[6]", "Srv"), "tab": ("Tab", "Srv")},      # 4: + Servers, Server
)


def nav_render(item: NavItem, variant: int) -> tuple[str, str]:
    """Resolved ``(display, label)`` for ``item`` under ladder ``variant``."""
    display, label = item.display, item.label
    for step in NAV_LADDER[: variant + 1]:
        override = step.get(item.key)
        if override is not None:
            display, label = override
    return display, label


def nav_text(item: NavItem, variant: int) -> str:
    """Rendered footer text for ``item`` at ladder ``variant``."""
    display, label = nav_render(item, variant)
    if item.kind == "tab":
        return f"{display}{label}"  # "[1]Overview"
    return f"{display} {label}"    # "Tab Server"


class NavItemWidget(Static):
    """One clickable footer entry.

    A click is dispatched through the app's action system — the same
    dispatcher key bindings go through (:meth:`textual.app.App.run_action`) —
    so mouse and keyboard run exactly the same action method; there is no
    second implementation of any action. Hover highlighting uses Textual's
    native ``:hover`` pseudo-class (automatically restored on leave), and the
    active-tab / frozen-badge highlights are CSS classes following the active
    theme. The widget never takes focus, so clicking the footer cannot
    disturb table selection, scrolling or any other focused widget.

    It renders the text of one ladder :data:`NAV_LADDER` variant
    (``set_variant``); the footer chooses the least-truncated variant that
    fits the real available width.
    """

    DEFAULT_CSS = """
    NavItemWidget {
        height: 1;
        width: auto;
        padding: 0;
        color: $subtext0;
    }
    NavItemWidget.active {
        color: $lavender;
        text-style: bold;
    }
    NavItemWidget.frozen-badge {
        color: $yellow;
        text-style: bold;
    }
    NavItemWidget:hover {
        background: $surface0;
    }
    """

    #: clicking a nav entry must never move focus (tables keep theirs)
    can_focus = False

    def __init__(
        self,
        item: NavItem,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(
            nav_text(item, 0),
            id=id,
            classes=f"nav-item {classes}" if classes else "nav-item",
        )
        self._item = item
        self._frozen = False
        self._variant = 0

    def _text(self) -> str:
        if self._frozen and self._item.frozen_display:
            return self._item.frozen_display
        return nav_text(self._item, self._variant)

    def set_variant(self, variant: int) -> None:
        """Switch to a ladder variant (no-op if unchanged or while the frozen
        badge is showing)."""
        if variant == self._variant:
            return
        self._variant = variant
        if not (self._frozen and self._item.frozen_display):
            self.update(self._text())

    def set_state(self, active: bool, frozen: bool) -> None:
        """Reflect the screen state: active-tab highlight and frozen badge."""
        if active:
            self.add_class("active")
        else:
            self.remove_class("active")
        show_badge = bool(frozen and self._item.frozen_display)
        if show_badge != self._frozen:
            self._frozen = show_badge
            self.update(self._text())
            if show_badge:
                self.add_class("frozen-badge")
            else:
                self.remove_class("frozen-badge")

    async def on_click(self, event: Click) -> None:
        # left button only — a right/middle click must never trigger an
        # action (e.g. quit the monitor by right-clicking Quit)
        if event.button != 1:
            return
        # Same action dispatcher the key bindings use, so a click runs
        # exactly the action its shortcut runs.
        await self.app.run_action(self._item.action, default_namespace=self.screen)


class FooterBar(Horizontal):
    """One-line navigation footer; entries come from the declarative
    ``NAV_ITEMS`` definition.

    View tabs sit on the left, action hints right-aligned (a ``1fr`` spacer
    between them). Every entry is a clickable :class:`NavItemWidget`; the
    active tab is highlighted. When the hint group does not fit the available
    width it is hidden entirely — the tabs always stay readable (the previous
    behaviour, now measured from the declarative labels). While frozen, the
    hints collapse to the clickable ⏸ FROZEN badge. Very narrow footers
    (< 10 columns) hide all entries, as before.
    """

    DEFAULT_CSS = """
    FooterBar {
        height: 1;
        background: $mantle;
        padding: 0 1;
        layout: horizontal;
    }
    FooterBar .nav-tab-gap {
        margin-right: 1;
    }
    FooterBar .nav-sep {
        width: auto;
        color: $subtext0;
    }
    FooterBar .nav-spacer {
        width: 1fr;
    }
    """

    def __init__(self, id: str | None = None, classes: str | None = None) -> None:
        super().__init__(id=id, classes=classes)
        self._active = ""
        self._frozen = False

    def compose(self):
        # tabs are separated by a 1-column gap; the gap after the last tab is
        # omitted because the flexible spacer already guarantees >= 1 column
        # between the tabs and the hints (and counting it would push the
        # hints one column past the edge at exactly-full widths)
        last = len(NAV_TABS) - 1
        for i, item in enumerate(NAV_TABS):
            classes = "nav-tab nav-tab-gap" if i < last else "nav-tab"
            yield NavItemWidget(item, id=f"nav-{item.view}", classes=classes)
        yield Static("", classes="nav-spacer")
        for i, item in enumerate(NAV_HINTS):
            if i:
                yield Static(" · ", classes="nav-sep")
            yield NavItemWidget(item, id=f"nav-{item.action}", classes="nav-hint")

    def set_state(self, active: str, frozen: bool) -> None:
        if active == self._active and frozen == self._frozen:
            return  # nothing changed — avoid a per-poll refresh
        self._active = active
        self._frozen = frozen
        self._apply()

    def on_resize(self, event: Resize) -> None:
        # hint visibility depends on the available width
        self._apply()

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _tabs_width(variant: int) -> int:
        return sum(len(nav_text(i, variant)) for i in NAV_TABS) \
            + max(0, len(NAV_TABS) - 1)  # inter-tab gaps

    @staticmethod
    def _hints_width(variant: int) -> int:
        return sum(len(nav_text(i, variant)) for i in NAV_HINTS) \
            + len(" · ") * max(0, len(NAV_HINTS) - 1)  # " · " separators

    def _apply(self) -> None:
        try:
            tabs = {i.view: self.query_one(f"#nav-{i.view}", NavItemWidget)
                    for i in NAV_TABS}
            hints = {i.action: self.query_one(f"#nav-{i.action}", NavItemWidget)
                     for i in NAV_HINTS}
            seps = list(self.query(".nav-sep"))
        except NoMatches:
            return  # not composed yet; the next state application fixes it

        avail = self.size.width
        if avail < 10:
            # extremely narrow: hide everything (matches the old blank footer)
            for w in (*tabs.values(), *hints.values(), *seps):
                w.styles.display = "none"
            return

        n = len(NAV_LADDER)
        if self._frozen:
            # the hints collapse to the FROZEN badge; use the least-truncated
            # tab variant that still fits beside it
            badge = next((i for i in NAV_HINTS if i.frozen_display), None)
            badge_w = Text(badge.frozen_display).cell_len if badge else 0
            variant = n - 1
            show_badge = False
            for v in range(n):
                if self._tabs_width(v) + 1 + badge_w <= avail:
                    variant, show_badge = v, True
                    break
            else:
                show_badge = self._tabs_width(n - 1) + 1 + badge_w <= avail
            for item in NAV_TABS:
                w = tabs[item.view]
                w.styles.display = "block"
                w.set_variant(variant)
                w.set_state(item.view == self._active, False)
            for item in NAV_HINTS:
                w = hints[item.action]
                w.set_variant(variant)
                show = bool(item.frozen_display) and show_badge
                w.set_state(False, show)
                w.styles.display = "block" if show else "none"
            for sep in seps:
                sep.styles.display = "none"
            return

        # the least-truncated ladder variant that fits with the hints shown;
        # only when none fits do the hints hide (then the least-truncated tab
        # variant that fits on its own, else the most truncated one)
        variant = None
        for v in range(n):
            if self._tabs_width(v) + 1 + self._hints_width(v) <= avail:
                variant = v
                break
        if variant is None:
            show_hints = False
            for v in range(n):
                if self._tabs_width(v) <= avail:
                    variant = v
                    break
            else:
                variant = n - 1
        else:
            show_hints = True

        for item in NAV_TABS:
            w = tabs[item.view]
            # always restore the tabs — a transient narrow width hides them
            # and the next application must bring them back
            w.styles.display = "block"
            w.set_variant(variant)
            w.set_state(item.view == self._active, False)
        for item in NAV_HINTS:
            w = hints[item.action]
            w.set_variant(variant)
            w.set_state(False, False)
            w.styles.display = "block" if show_hints else "none"
        for sep in seps:
            sep.styles.display = "block" if show_hints else "none"


class ViewBase(Widget):
    """Base class for the swappable views (Overview, Requests, ...).

    A view is a plain widget; the screen shows exactly one at a time by
    toggling ``display``. Views never touch the screen stack.
    """

    DEFAULT_CSS = """
    ViewBase {
        height: 100%;
        width: 100%;
    }
    """

    #: key used by the footer to highlight the active tab
    NAV_KEY = "0"

    def update_body(self, state: MonitorState) -> None:
        """Refresh this view from the current monitor state."""

    # -- style helpers ---------------------------------------------------------

    def _txt(self, *pairs: tuple[str, str | None]) -> Text:
        """``Text.assemble`` with Catppuccin style names resolved to hex."""
        return Text.assemble(*[(t, resolve_style(self, s)) for t, s in pairs])

    def _styled(self, text: str, style: str | None) -> Text:
        """``Text`` with a Catppuccin style name resolved to hex."""
        return Text(text, style=resolve_style(self, style))


class MonitorScreen(Screen):
    """The single persistent screen hosting all views."""

    #: Key bindings derived from the declarative nav definition — one source
    #: for keyboard and mouse — plus the screen-level extras without a
    #: footer entry, plus the Servers-screen operations (guarded: they only
    #: act while that view is shown, so the keys are inert elsewhere).
    BINDINGS = [
        Binding(item.key, item.action, item.label, show=False,
                priority=item.priority)
        for item in NAV_ITEMS
    ] + [
        Binding("r", "refresh_now", "Refresh", show=False),
        Binding("S", "reset_scales", "Reset scales", show=False),
        Binding("question_mark", "toggle_help", "Help", show=False),
        Binding("escape", "close_help", "Close", show=False),
        Binding("a", "servers_add", "Add server", show=False),
        Binding("e", "servers_edit", "Edit server", show=False),
        Binding("d", "servers_delete", "Delete server", show=False),
        Binding("c", "servers_test", "Test connection", show=False),
        Binding("s", "servers_set_default", "Set default server", show=False),
    ]

    #: view key -> widget id; derived from the nav tabs (``help`` has no
    #: footer entry). Adding a screen means one ``NavItem`` in ``NAV_ITEMS``
    #: and one view widget in the app — no footer/click bookkeeping.
    VIEWS = {item.view: f"view-{item.view}" for item in NAV_TABS}
    VIEWS["help"] = "view-help"

    def __init__(self, views: dict[str, Widget]) -> None:
        super().__init__(id="monitor-screen")
        self._views = views
        self.active_view = "overview"
        self._prev_view = "overview"

    def compose(self):
        yield TopBar(id="topbar")
        with Vertical(id="views"):
            for key in self.VIEWS:
                yield self._views[key]
        yield Static(
            "Terminal too small for LibreTop.\nResize to at least 44×14.",
            id="too-small",
        )
        yield FooterBar(id="footer")

    def on_mount(self) -> None:
        self.show_view("overview")

    # -- view switching --------------------------------------------------------

    def show_view(self, key: str) -> None:
        if key not in self.VIEWS:
            return
        if key != "help":
            self._prev_view = key
        self.active_view = key
        for vkey, wid in self.VIEWS.items():
            try:
                widget = self.query_one(f"#{wid}")
            except Exception:  # noqa: BLE001
                continue
            widget.styles.display = "block" if vkey == key else "none"
        # footer highlight (help keeps the previous view highlighted)
        footer = self.query_one("#footer", FooterBar)
        footer.set_state(self._prev_view, self._frozen_flag())
        # refresh the newly shown view
        self._refresh_active()
        # let the view take focus when shown (e.g. the Servers table, so the
        # arrow keys / Enter work right away); views may define on_show()
        widget = self._active_widget()
        on_show = getattr(widget, "on_show", None) if widget is not None else None
        if callable(on_show):
            try:
                on_show()
            except Exception:  # noqa: BLE001
                pass

    def _frozen_flag(self) -> bool:
        return bool(getattr(self.app, "frozen", False))

    def _active_widget(self) -> Widget | None:
        wid = self.VIEWS[self.active_view]
        try:
            return self.query_one(f"#{wid}")
        except Exception:  # noqa: BLE001
            return None

    def _refresh_active(self) -> None:
        widget = self._active_widget()
        update = getattr(widget, "update_body", None)
        state = getattr(self.app, "monitor_state", None)
        if callable(update) and callable(state):
            try:
                update(state())
            except NoMatches:
                # view not fully composed yet; the next poll refreshes it
                pass

    # -- state application -----------------------------------------------------

    def apply_state(self, state: MonitorState) -> None:
        """Called by the app on every update: refresh topbar, footer and the
        active view. The footer keeps its FROZEN badge and active-tab
        highlight in sync with the state (and follows theme changes)."""
        self.query_one("#topbar", TopBar).set_state(state)
        self.query_one("#footer", FooterBar).set_state(self._prev_view, state.frozen)
        widget = self._active_widget()
        update = getattr(widget, "update_body", None)
        if callable(update):
            try:
                update(state)
            except NoMatches:
                pass

    # -- actions -----------------------------------------------------------------

    def action_show_overview(self) -> None:
        self.show_view("overview")

    def action_show_requests(self) -> None:
        self.show_view("requests")

    def action_show_cache(self) -> None:
        self.show_view("cache")

    def action_show_hardware(self) -> None:
        self.show_view("hardware")

    def action_show_history(self) -> None:
        self.show_view("history")

    def action_show_servers(self) -> None:
        self.show_view("servers")

    def action_toggle_help(self) -> None:
        if self.active_view == "help":
            self.show_view(self._prev_view)
        else:
            self.show_view("help")

    def action_close_help(self) -> None:
        if self.active_view == "help":
            self.show_view(self._prev_view)

    def action_cycle_server(self) -> None:
        self.app.cycle_server()

    def action_toggle_freeze(self) -> None:
        self.app.toggle_freeze()

    def action_cycle_theme(self) -> None:
        self.app.cycle_theme()

    def action_refresh_now(self) -> None:
        self.app.refresh_now()

    def action_reset_scales(self) -> None:
        self.app.reset_scales()

    def action_quit_monitor(self) -> None:
        self.app.exit()

    # -- Servers screen operations (guarded: inert unless that view is shown) --

    def _servers_view(self):
        if self.active_view != "servers":
            return None
        try:
            return self.query_one("#view-servers")
        except NoMatches:
            return None

    async def action_servers_add(self) -> None:
        view = self._servers_view()
        if view is not None:
            view.begin_add()

    async def action_servers_edit(self) -> None:
        view = self._servers_view()
        if view is not None:
            view.begin_edit()

    async def action_servers_delete(self) -> None:
        view = self._servers_view()
        if view is not None:
            view.begin_delete()

    async def action_servers_test(self) -> None:
        view = self._servers_view()
        if view is not None:
            await view.begin_test()

    async def action_servers_set_default(self) -> None:
        view = self._servers_view()
        if view is not None:
            view.begin_set_default()