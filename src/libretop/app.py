"""LibreTop — application entry point.

A read-only terminal monitor for Strata / XeStrata inference servers.

Design notes
------------
* One async poll loop fetches ``/metrics`` of the *active* server over a
  persistent ``httpx.AsyncClient``; the loop awaits each fetch before sleeping,
  so requests can never overlap.
* Every server has its own :class:`~libretop.history.ServerSession`;
  switching servers never mixes histories or statistics.
* The display can be frozen (``Space``) without affecting the server — polling
  and session bookkeeping continue, only the UI update is skipped.
* The UI is a single persistent :class:`MonitorScreen` that swaps the visible
  view widget. No runtime screen-stack manipulation, so navigation is
  deterministic even under headless testing.
"""

from __future__ import annotations

import asyncio
import copy
import re
import sys
from pathlib import Path

from textual.app import App, ScreenStackError
from textual.css.query import NoMatches

from . import themes as themes_mod
from .client import FetchResult, HttpxMetricsFetcher, MetricsFetcher
from .config import (
    ConfigError,
    MonitorConfig,
    ServerConfig,
    build_url,
    default_config_path,
    find_config_file,
    load_config,
    normalize_endpoint,
    parse_url,
    save_config,
    split_scheme,
    validate_host,
    validate_port,
)
from .history import FetchError, ServerSession, SessionStore
from .screens import (
    CacheView,
    HardwareView,
    HelpView,
    HistoryView,
    MonitorScreen,
    OverviewView,
    RequestsView,
    ServersView,
)
from .state import MonitorState, ServerRowInfo

THEME_CYCLE = [
    "catppuccin-mocha",
    "catppuccin-macchiato",
    "dracula",
    "tokyo-night",
    "nord",
    "gruvbox-dark",
    "one-dark",
    "github-dark",
]

THEME_SHORT = {
    "catppuccin-mocha": "Mocha",
    "catppuccin-macchiato": "Macchiato",
    "dracula": "Dracula",
    "tokyo-night": "Tokyo",
    "nord": "Nord",
    "gruvbox-dark": "Gruvbox",
    "one-dark": "One",
    "github-dark": "GitHub",
}

# A-02: bounded retries for a full-history fetch that failed *transiently*
# (timeout / offline / HTTP 5xx / 429 / broken payload). Only a successful
# full response that ignores ``?requests=all`` is evidence of non-support and
# marks the server permanently; errors just retry up to this budget per
# episode, so a broken full endpoint can never mean a full fetch on every
# standard poll.
FULL_RETRIES = 2

# Panel-title colour rules, generated from the single semantic source in
# ``themes.SEMANTIC_COLORS`` so the metric->colour mapping lives in exactly one
# place. Each rule maps a ``.pt-<semantic key>`` class to the theme variable, so
# it follows the active theme (Mocha / Macchiato) automatically. Panels without
# such a class keep Panel's neutral lavender title.
_PANEL_TITLE_KEYS = (
    "decode",
    "prefill",
    "gpu_util",
    "vram",
    "ram",
    "power",
    "context",
    "conversation_cache",
    "expert_cache",
)
_PANEL_TITLE_CSS = "\n".join(
    f"    .pt-{key} {{ border-title-color: ${themes_mod.SEMANTIC_COLORS[key]}; }}"
    for key in _PANEL_TITLE_KEYS
)


class StrataMonitor(App):
    """The monitor application."""

    TITLE = "LibreTop"

    # Responsive breakpoints: classes are applied to the active screen.
    HORIZONTAL_BREAKPOINTS = [(0, "-w-tiny"), (44, "-w-narrow"), (92, "-w-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-h-tiny"), (16, "-h-short"), (42, "-h-normal")]

    CSS = """
    Screen {
        background: $crust;
    }

    /* ---------- view container ---------- */
    #views {
        height: 1fr;
    }
    #view-overview, #view-requests, #view-cache, #view-hardware,
    #view-history, #view-help {
        height: 100%;
        width: 100%;
    }
    #too-small {
        display: none;
        width: 100%;
        height: 100%;
        content-align: center middle;
        color: $yellow;
        text-align: center;
    }

    /* ---------- extremely small terminals ---------- */
    Screen.-w-tiny #views, Screen.-h-tiny #views {
        display: none;
    }
    Screen.-w-tiny #too-small, Screen.-h-tiny #too-small {
        display: block;
    }

    /* ---------- overview ---------- */
    #ov-content {
        height: 100%;
    }
    /* charts row: ~3 rows shorter than the first revision */
    #ov-charts { height: 1fr; min-height: 8; max-height: 11; }
    /* The four info panels centre their content group vertically
       (align-vertical: middle). Centring is only *visible* when the panel has
       spare rows to split, so the rows are taller than the bare content. The
       caches row gives interior 7: EC (5 rows) -> 2 spare -> 1/1 (centred),
       CC (4 rows) -> 3 spare -> 1/2 (centred within the one-line tolerance,
       with at least one spare row above and below). HW/CTX (5 rows) get
       interior 7 -> 1/1. Visibility still wins when space is short
       (see -h-short). */
    #ov-mid { height: 9; }
    #ov-caches { height: 9; }
    #ov-charts > Panel, #ov-mid > Panel, #ov-caches > Panel {
        width: 1fr;
        height: 100%;
    }
    /* Vertically centre the content group of the four info panels; the free
       space is split above/below. When the panel is full the alignment
       degrades to top-aligned, so content visibility always wins. Panel titles
       stay in the top border. */
    #ov-panel-hw, #ov-panel-ctx, #ov-panel-cc, #ov-panel-ec {
        align-vertical: middle;
    }
    #ov-panel-requests {
        height: 1fr;
        min-height: 7;
    }
    #ov-table {
        height: 100%;
        background: $base;
    }
    #ov-table > .datatable--header {
        background: $surface0;
        color: $subtext0;
    }

    .ov-value {
        height: 1;
        color: $text;
    }
    .ov-dim {
        height: 1;
        color: $subtext0;
    }

    /* ---------- short terminals: shrink charts, drop the power gauge ---------- */
    Screen.-h-short #ov-charts { height: 8; min-height: 8; max-height: 8; }
    Screen.-h-short #ov-mid { height: 7; }
    Screen.-h-short #ov-caches { height: 6; }
    Screen.-h-short #ov-power { display: none; }

    /* ---------- narrow terminals: compact charts ---------- */
    Screen.-w-narrow #ov-charts { height: 10; min-height: 10; max-height: 10; }
    Screen.-w-narrow #ov-mid { height: 7; }
    Screen.-w-narrow #ov-caches { height: 6; }

    /* ---------- requests view ---------- */
    #req-body { height: 100%; }
    #req-panel-table { height: 1fr; min-height: 6; }
    #req-panel-detail { height: auto; }
    /* 1fr (not 100%): the pager line below takes one row. The paged table
       never scrolls, so neither scrollbar ever appears — the full column
       tier fills the interior exactly and the Duration column stays whole. */
    #req-table { height: 1fr; background: $base; }
    #req-table > .datatable--header { background: $surface0; color: $subtext0; }
    /* keep the table body on Base even when focused — only the header and the
       selected (cursor) row are colour-distinguished */
    #req-table:focus { background-tint: transparent; }
    #req-table > .datatable--cursor { background: $surface1; }
    /* one compact pager line under the table, inside the Request History
       panel: range · clickable arrows · page info · key hints */
    #req-pager { height: 1; }
    #req-pager-range { width: 14; height: 1; color: $subtext0; }
    .req-pager-arrow { width: auto; height: 1; color: $subtext1; }
    .req-pager-arrow:hover { background: $surface0; color: $text; }
    .req-pager-arrow.-off { color: $overlay0; }
    .req-pager-arrow.-off:hover { background: transparent; color: $overlay0; }
    #req-pager-prev { margin-left: 5; }
    #req-pager-info { width: 11; height: 1; margin: 0 1; color: $text; content-align: center middle; }
    #req-pager-keys { height: 1; margin-left: 5; color: $overlay0; }
    /* Vertical defaults to height: 1fr — pin the detail block to its content
       so the table panel (1fr) gets all the remaining vertical space. */
    #req-detail { height: auto; }
    #req-detail-cols { height: auto; }
    /* padding separates the side-by-side detail groups visually */
    .req-detail-col { width: 1fr; height: auto; padding: 0 1; }
    /* narrow terminals: reclaim the padding so the detail labels fit */
    Screen.-w-narrow .req-detail-col { padding: 0; }

    /* ---------- cache view ---------- */
    #cache-body { height: 100%; }
    /* fixed row heights keep the two panels of each row bottom-aligned; the
       panel content is a fixed set of rows, so these are stable. */
    #cache-row1 { height: 11; }
    #cache-row2 { height: 9; }
    #cache-row1 > Panel, #cache-row2 > Panel { width: 1fr; height: 100%; }
    #cache-ec-note { height: auto; color: $overlay0; }
    /* history chart grid (2x2) in the lower half: stretches with the
       terminal, hidden on short terminals so the panels stay readable */
    #cache-chartrow1, #cache-chartrow2 { height: 1fr; min-height: 9; max-height: 18; }
    #cache-chartrow1 > Panel, #cache-chartrow2 > Panel { width: 1fr; height: 100%; }
    Screen.-h-short #cache-chartrow1, Screen.-h-short #cache-chartrow2 { display: none; }
    /* one blank line between each panel's value readout and the plot top —
       a sample at 100 % of the scale must never touch the text above it */
    #cache-chart-cc-graph, #cache-chart-ec-graph, #cache-chart-prefix-graph,
    #cache-chart-ev-parks { margin-top: 1; }
    /* the three event series share one panel: label column = legend */
    .cache-event-row { height: 1fr; min-height: 2; }
    .cache-ev-label { width: 7; height: 100%; content-align: left middle; }
    /* the chart must share the row with the label — otherwise it overflows
       and its scale labels get clipped off the right edge */
    .cache-event-row > BrailleChart { width: 1fr; }
    .cache-ev-park { color: $mauve; }
    .cache-ev-rest { color: $green; }
    .cache-ev-evict { color: $peach; }

    /* ---------- hardware view ---------- */
    #hw-body { height: 100%; }
    #hw-static { height: auto; }
    #hw-row1, #hw-row2, #hw-row3, #hw-row4 { height: 10; }
    #hw-row1 > Panel, #hw-row2 > Panel, #hw-row3 > Panel, #hw-row4 > Panel {
        width: 1fr;
        height: 100%;
    }

    /* ---------- history view ---------- */
    #hist-body { height: 100%; }
    #hist-row1 { height: auto; }
    #hist-row1 > Panel { width: 1fr; height: auto; }
    /* per-request chart grid (2x2) — same pattern as the cache screen */
    #hist-chartrow1, #hist-chartrow2 { height: 1fr; min-height: 9; max-height: 18; }
    #hist-chartrow1 > Panel, #hist-chartrow2 > Panel { width: 1fr; height: 100%; }
    Screen.-h-short #hist-chartrow1, Screen.-h-short #hist-chartrow2 { display: none; }
    /* one blank line between each chart's value readout and the plot top —
       a sample at 100 % of the scale must never touch the text above it
       (same separation as the cache screen's chart panels) */
    #hist-chart-decode-graph, #hist-chart-prefill-graph,
    #hist-chart-mtp-graph, #hist-chart-context-graph { margin-top: 1; }
    #hist-note-text { height: auto; color: $overlay0; }

    /* ---------- servers view ---------- */
    #srv-body { height: 100%; }
    #srv-panel { height: 1fr; min-height: 8; }
    #srv-empty { height: 1; color: $subtext0; }
    #srv-table { height: 1fr; background: $base; }
    #srv-table:focus { background-tint: transparent; }
    #srv-table > .datatable--header { background: $surface0; color: $subtext0; }
    /* Selected-row highlight: the $surface1 fill + $text pairing (the same
       one the requests table uses). Without this rule the row falls back to
       Textual's $block-cursor-background, which defaults to $primary — the
       light mauve — and light text on it fails contrast in both themes. */
    #srv-table > .datatable--cursor {
        background: $surface1;
        color: $text;
        text-style: bold;
    }
    /* Toolbar buttons: native Buttons styled as borderless filled chips so
       all six (with their key hints in the labels) fit on one row even at
       80 columns — bordered buttons plus these labels need ~88 of the 76
       interior columns. The solid $surface0 fill + bold $text keeps them
       clearly distinct from the plain-text nav bar; hover lifts to
       $surface1, Add stays green, Delete red. Height stays 3 rows (the
       minimum a comfortable click target needs); padding is 0. */
    #srv-toolbar { height: auto; margin-top: 1; }
    #srv-toolbar Button {
        min-width: 0;
        height: 3;
        margin-right: 1;
        border: none;
        background: $surface0;
        color: $text;
    }
    #srv-toolbar Button:hover { background: $surface1; }
    #srv-toolbar Button.-success { color: $green; }
    #srv-toolbar Button.-error { color: $red; }
    /* 80-column panes: the six labelled buttons need 74 of the 76 interior
       columns, so the inter-button gap gives way (chips sit flush) rather
       than the last button being clipped off the panel edge. */
    Screen.-w-narrow #srv-toolbar Button { margin-right: 0; }

    /* ---------- servers modals (add/edit form, delete confirmation) ---------- */
    ServerFormScreen, ConfirmDeleteScreen {
        align: center middle;
    }
    #srv-form, #srv-confirm {
        width: 58;
        height: auto;
        max-height: 90%;
        background: $mantle;
        border: round $lavender;
        padding: 1 2;
    }
    .srv-modal-title {
        height: 1;
        color: $lavender;
        text-style: bold;
        margin-bottom: 1;
    }
    .srv-modal-label { height: 1; color: $subtext0; margin-top: 1; }
    .srv-modal-dim { height: auto; color: $subtext0; margin-bottom: 1; }
    .srv-modal-error { height: auto; color: $red; }
    #srv-form-buttons, #srv-confirm-buttons {
        height: auto;
        margin-top: 1;
        align: right middle;
    }
    #srv-form-buttons Button, #srv-confirm-buttons Button {
        min-width: 10;
        margin-left: 1;
        border: round $surface1;
        background: $surface0;
        color: $text;
    }
    #srv-form-buttons Button:hover, #srv-confirm-buttons Button:hover {
        background: $surface1;
    }
    #srv-form-buttons Button.-success { color: $green; }
    #srv-confirm-buttons Button.-error { color: $red; }

    /* ---------- help view ---------- */
    #help-body {
        height: 100%;
        align: center middle;
    }
    #help-panel {
        width: 78;
        height: auto;
        background: $mantle;
        border: round $lavender;
        padding: 0 1;
    }
    #help-text {
        height: auto;
        color: $text;
    }
    """ + _PANEL_TITLE_CSS

    def __init__(
        self,
        config: MonitorConfig | None = None,
        fetcher: MetricsFetcher | None = None,
        config_path: Path | None = None,
    ) -> None:
        super().__init__()
        if config is None:
            found = find_config_file()
            config = load_config(found)
            self.config_path = config_path or found or default_config_path()
        else:
            # an injected config (tests / embedding): remember where edits save
            self.config_path = config_path or find_config_file() or default_config_path()
        self.config = config
        self._injected_fetcher = fetcher
        self._fetcher: MetricsFetcher | None = None
        self.sessions = SessionStore(
            self.config.history_samples,
            scale_defaults={
                "tok_s": self.config.decode_scale_max,
                "prefill_tok_s_mean": self.config.prefill_scale_max,
            },
        )
        self.frozen = False
        servers = self.config.server_list
        default_key = self.config.default_server
        # the watched server: the configured default, else the first one,
        # else none (a clean install may legitimately have no servers)
        self.active_key: str | None = next(
            (s.key for s in servers if s.key == default_key), None
        )
        if self.active_key is None and servers:
            self.active_key = servers[0].key
        # keep default_server pointing at a real server (mirrors load_config),
        # so the Servers screen's default marker and startup watch agree
        if (
            self.active_key is not None
            and self.config.default_server not in self.config.servers
        ):
            self.config.default_server = self.active_key
        self._wake = asyncio.Event()
        self._poll_task: asyncio.Task | None = None
        self._screen: MonitorScreen | None = None
        # Full-history fetch scheduling (GET /metrics?requests=all — the
        # server's whole 500-record deque; the standard answer carries only
        # the newest 12). A server is fetched in full when its session has
        # never seen a snapshot, when it becomes the watched server (switch /
        # switch back), after a detected restart/rebase, after an endpoint
        # change, and after any fetch error (requests may have finished
        # during the outage). ``_full_unsupported`` holds servers that reject
        # or ignore the parameter — they keep the standard response and are
        # never asked for full history again (until the endpoint changes).
        self._full_pending: set[str] = set()
        self._full_unsupported: set[str] = set()
        # A-02: remaining bounded retries for a server whose last full fetch
        # failed transiently (see FULL_RETRIES). A key is present only while
        # an episode still has retries left.
        self._full_retry_left: dict[str, int] = {}
        # Themes must be registered before the first CSS parse.
        for theme in themes_mod.THEMES.values():
            self.register_theme(theme)
        self.theme = themes_mod.resolve_theme_name(self.config.theme)

    def get_theme_variable_defaults(self) -> dict[str, str]:
        """Expose the active theme's full palette as CSS variables for the
        stylesheet, so it can use $crust, $mauve, ... directly."""
        return dict(themes_mod.palette_for(str(self.theme)))

    def get_default_screen(self) -> MonitorScreen:
        """Build the single persistent screen hosting all views."""
        if self._screen is None:
            views = {
                "overview": OverviewView(id="view-overview"),
                "requests": RequestsView(id="view-requests"),
                "cache": CacheView(id="view-cache"),
                "hardware": HardwareView(id="view-hardware"),
                "history": HistoryView(id="view-history"),
                "servers": ServersView(id="view-servers"),
                "help": HelpView(id="view-help"),
            }
            self._screen = MonitorScreen(views)
        return self._screen

    # -- lifecycle -------------------------------------------------------------

    async def on_mount(self) -> None:
        self._poll_task = asyncio.create_task(self._poll_loop(), name="strata-poll")
        # Colours baked into widget cells (the requests table's finish
        # reasons) must follow the theme. Textual flips the theme *name* one
        # tick before the CSS variables update, so re-apply state from the
        # theme-changed signal — it is published after the variables landed.
        self.theme_changed_signal.subscribe(
            self, lambda theme: self._apply_current(), immediate=True
        )

    async def on_unmount(self) -> None:
        task = self._poll_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 - cancellation is expected
                pass

    # -- server / state ----------------------------------------------------------

    @property
    def active_server(self) -> ServerConfig | None:
        """The currently watched server, or None in the empty state."""
        if self.active_key is None:
            return None
        return self.config.server(self.active_key)

    @property
    def active_index(self) -> int:
        """Position of the watched server in the config order (-1 if none).

        Derived from ``active_key`` so it stays correct across add/edit/
        delete; kept for compatibility with callers that think in indexes.
        """
        if self.active_key is None:
            return -1
        for i, srv in enumerate(self.config.server_list):
            if srv.key == self.active_key:
                return i
        return -1

    @staticmethod
    def _conn_for(session) -> str:
        if session.last_error is not None:
            return (
                "offline"
                if session.last_error.kind in ("offline", "timeout")
                else "error"
            )
        if session.last_snapshot is None:
            return "connecting"
        return "live"

    def _server_rows(self) -> tuple[ServerRowInfo, ...]:
        """Servers-screen rows: every configured server + its live status.

        Sessions are only inspected when they already exist (a server that
        was never watched has no session — it shows as "not polled").
        """
        rows: list[ServerRowInfo] = []
        for srv in self.config.server_list:
            try:
                _, host, port = parse_url(srv.url)
                port_text = str(port)
            except Exception:  # noqa: BLE001 - config is validated; be safe
                host, port_text = "", ""
            session = (
                self.sessions.get(srv.key) if srv.key in self.sessions else None
            )
            if session is None:
                conn, model = "none", ""
            else:
                conn = self._conn_for(session)
                snap = session.last_snapshot
                model = (snap.engine.model if snap and snap.engine else "") or ""
            rows.append(
                ServerRowInfo(
                    key=srv.key,
                    name=srv.name,
                    url=srv.url,
                    host=host,
                    port=port_text,
                    active=srv.key == self.active_key,
                    is_default=srv.key == self.config.default_server,
                    conn=conn,
                    model=model,
                )
            )
        return tuple(rows)

    def monitor_state(self) -> MonitorState:
        rows = self._server_rows()
        server = self.active_server
        if server is None:
            # empty state: no servers configured — every view degrades to
            # its "no data" rendering; the Servers screen offers to add one
            return MonitorState(
                server_key="",
                server_name="No server",
                url="",
                conn="offline",
                error_message="No servers configured — press 6, then a, to add one",
                snapshot=None,
                frozen=self.frozen,
                stale_s=None,
                session=None,
                theme_short=THEME_SHORT.get(str(self.theme), ""),
                server_rows=rows,
            )
        session = self.sessions.get(server.key)
        conn = self._conn_for(session)
        if session.last_error is not None:
            error_message = session.last_error.message or session.last_error.kind
        else:
            error_message = None
        return MonitorState(
            server_key=server.key,
            server_name=server.name,
            url=server.url,
            conn=conn,
            error_message=error_message,
            snapshot=session.last_snapshot,
            frozen=self.frozen,
            stale_s=session.stale_seconds(),
            session=session,
            theme_short=THEME_SHORT.get(str(self.theme), ""),
            server_rows=rows,
        )

    def _apply_current(self) -> None:
        try:
            screen = self.screen
        except ScreenStackError:
            return  # transient: screen stack mid-switch
        apply_state = getattr(screen, "apply_state", None)
        if not callable(apply_state):
            return
        try:
            apply_state(self.monitor_state())
        except NoMatches:
            # Widgets not composed yet (startup race); the screen refreshes
            # itself on mount and the next poll will update. Never crash here.
            return

    # -- polling ------------------------------------------------------------------

    async def _poll_loop(self) -> None:
        fetcher: MetricsFetcher
        if self._injected_fetcher is not None:
            fetcher = self._injected_fetcher
        else:
            fetcher = HttpxMetricsFetcher(timeout=self.config.request_timeout)
        # shared with "Test connection" (a one-shot fetch, not a second loop)
        self._fetcher = fetcher
        owned = self._injected_fetcher is None
        try:
            while True:
                server = self.active_server
                if server is not None:
                    key, url = server.key, server.url
                    # Full history (the server's whole 500-record deque) is
                    # fetched instead of the standard newest-12 answer when
                    # the session has never seen a snapshot (A-03: the
                    # explicit ``seen_snapshot`` flag — never the mere
                    # existence of a session), when the server just became
                    # the watched one (switch / switch back / fallback after
                    # deletion), after a detected restart/rebase, after an
                    # endpoint change, after an error (requests may have
                    # finished during the outage), or after a detected gap
                    # between standard polls (A-04). Servers that provably
                    # ignore the parameter are never asked again (until the
                    # endpoint changes); transient failures retry a bounded
                    # number of times (A-02).
                    session = self.sessions.get(key)
                    want_full = (
                        (
                            not session.seen_snapshot
                            or key in self._full_pending
                            or self._full_retry_left.get(key, 0) > 0
                        )
                        and key not in self._full_unsupported
                    )
                    try:
                        result = await fetcher.fetch(url, key, full=want_full)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - the loop must survive
                        result = FetchResult(
                            error=FetchError("offline", f"{type(exc).__name__}: {exc}")
                        )
                    # Whether the snapshot actually came from a full request —
                    # the support verdict may only be derived from that (A-02).
                    got_full = want_full and result.ok
                    if want_full and not result.ok:
                        # A failed full fetch says nothing about support:
                        # timeout / offline / HTTP 5xx / 429 / broken JSON /
                        # broken payload are all transient. Grant a bounded
                        # retry budget and fall back to the standard endpoint
                        # in the same tick — polling never stalls, and the
                        # budget keeps a chronically broken full endpoint from
                        # becoming a full fetch on every standard poll.
                        # B-03: only for a server that is still current — a
                        # stale request (server deleted or its endpoint
                        # changed while the fetch was in flight) must not
                        # mutate any state and must not spend a fallback.
                        if self._server_current(key, url, session):
                            left = self._full_retry_left.get(key, 0)
                            if left > 0:
                                self._full_retry_left[key] = left - 1
                            else:
                                self._full_retry_left[key] = FULL_RETRIES
                            try:
                                result = await fetcher.fetch(url, key)
                            except asyncio.CancelledError:
                                raise
                            except Exception as exc:  # noqa: BLE001 - the loop must survive
                                result = FetchResult(
                                    error=FetchError("offline", f"{type(exc).__name__}: {exc}")
                                )
                    # The config may have changed while the request was in
                    # flight (server deleted, or its endpoint edited, or
                    # deleted and re-created under the same key — A-10). Only
                    # apply results for a server that is still the same
                    # current instance — this never mixes two servers'
                    # metrics, never resurrects a deleted server's data and
                    # never lets a stale result influence the full-history
                    # verdicts.
                    if self._server_current(key, url, session):
                        if result.ok and result.snapshot is not None:
                            snap = result.snapshot
                            event = session.observe(snap)
                            self._full_pending.discard(key)
                            if got_full:
                                # a successful full answer settles the support
                                # question: reset the transient retry budget
                                self._full_retry_left.pop(key, None)
                                if (
                                    snap.requests_kept is not None
                                    and len(snap.requests) < snap.requests_kept
                                ):
                                    # the server ignored ?requests=all (it
                                    # keeps more than it sent) — the one
                                    # convincing evidence of non-support (A-02)
                                    self._full_unsupported.add(key)
                            if event in ("restart", "rebase"):
                                # a new engine instance: seed its history in
                                # full on the next poll
                                self._full_pending.add(key)
                            elif event == "ok" and not got_full and session.gap_detected:
                                # A-04: requests finished between two standard
                                # polls — fill the gap with a one-shot full
                                # fetch. Never after a full answer itself: its
                                # response is the server's complete truth, so
                                # a remaining gap means server-side loss that
                                # retrying cannot fix (no full-fetch loop).
                                self._full_pending.add(key)
                        elif result.error is not None:
                            session.observe_error(result.error)
                            # requests may have completed during the outage —
                            # the next successful fetch should be full
                            self._full_pending.add(key)
                # Empty state (no servers): nothing to fetch — the loop just
                # waits and wakes on config changes. An unreachable server
                # never blocks this loop or the UI: the fetch is bounded by
                # the request timeout and its outcome lands on that server's
                # own session only.
                if not self.frozen:
                    self._apply_current()
                # Sleep for the refresh interval, but wake immediately on 'r',
                # server switch, unfreeze, or a config change.
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=self.config.refresh_interval)
                    self._wake.clear()
                except asyncio.TimeoutError:
                    pass
                except asyncio.CancelledError:
                    raise
        finally:
            if owned:
                await fetcher.aclose()

    def _server_current(
        self, key: str, url: str, session: ServerSession | None
    ) -> bool:
        """A-10/B-03: the watched server is still the same instance the
        in-flight fetch started for — configured, same endpoint, same live
        session object. The session *object identity* replaces the old
        per-key epoch dict: deleting a server or changing its endpoint drops
        the session, so a stale fetch can never be applied to — or mutate
        state (including the retry budget) for — a re-created server, and no
        bookkeeping dict grows with config churn."""
        if session is None or key not in self.sessions:
            return False
        current = self.config.server(key)
        return (
            current is not None
            and current.url == url
            and self.sessions.get(key) is session
        )

    # -- actions (called by MonitorScreen bindings) ---------------------------------

    def cycle_server(self) -> None:
        servers = self.config.server_list
        if not servers:
            self.notify("No servers configured — press 6, then a, to add one", timeout=3)
            return
        if len(servers) < 2:
            self.notify("Only one server configured", timeout=2)
            return
        keys = [s.key for s in servers]
        try:
            i = keys.index(self.active_key)
        except ValueError:
            i = -1
        self.active_key = keys[(i + 1) % len(keys)]
        # the newly watched server may have finished requests while it was
        # not polled — fetch its full history on the next tick
        self._full_pending.add(self.active_key)
        self._wake.set()  # fetch the new server immediately
        self._apply_current()

    def toggle_freeze(self) -> None:
        self.frozen = not self.frozen
        self._apply_current()  # refresh the FROZEN badge right away

    def cycle_theme(self) -> None:
        current = str(self.theme)
        try:
            index = THEME_CYCLE.index(current)
        except ValueError:
            index = 0
        self.theme = THEME_CYCLE[(index + 1) % len(THEME_CYCLE)]
        self._apply_current()

    def refresh_now(self) -> None:
        self._wake.set()

    def reset_scales(self) -> None:
        """Forget the active server's peak-hold chart scale maxima (key "S").

        The scales revert to the configured defaults and grow again from the
        current data. Per-server state, so it only affects the shown server.
        """
        server = self.active_server
        if server is None:
            return
        session = self.sessions.get(server.key)
        session.reset_scales()
        self._apply_current()  # redraw charts with the reset scales

    # -- server management (Servers screen) ------------------------------------
    #
    # The app owns the configuration; the Servers screen only drives these
    # methods (keyboard bindings and its buttons call the same code). Every
    # mutation is **transactional** (A-09): the change is persisted first and
    # committed to the live config only after a successful save — a failed
    # save never leaves the app state ahead of the file, never announces a
    # success and never drops a session, history or the active selection.
    # Histories are per-server-key: renaming keeps the key (history survives),
    # changing the endpoint drops the session (no metric mixing), deleting
    # drops only that server's session.

    def _save(self, config: MonitorConfig) -> bool:
        """Persist *config* (atomically); surface (never crash on) file
        errors. Returns True on success — callers commit their in-memory
        change only then."""
        try:
            save_config(config, self.config_path)
            return True
        except ConfigError as exc:
            self.notify(str(exc), timeout=6)
            return False
        except OSError as exc:
            self.notify(f"cannot save config {self.config_path}: {exc}", timeout=6)
            return False

    @staticmethod
    def _slug(name: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        return slug or "server"

    def _unique_key(self, name: str) -> str:
        """A stable internal id derived from the name once, then fixed:
        independent of list position and unchanged by later renames."""
        base = self._slug(name)
        key = base
        n = 2
        while key in self.config.servers:
            key = f"{base}-{n}"
            n += 1
        return key

    @staticmethod
    def _split_scheme(host_field: str) -> tuple[str, str]:
        return split_scheme(host_field)

    def add_server(self, name: str, host: str, port: object) -> ServerConfig | None:
        """Validate and append a server. Raises ``ValueError`` (readable) on
        bad input or a duplicate endpoint. The first server becomes active.
        Returns ``None`` when the save failed (the change is rolled back and
        the error surfaced — A-09)."""
        name = (name or "").strip()
        if not name:
            raise ValueError("name is empty")
        scheme, host_part = self._split_scheme(host)
        host_bare = validate_host(host_part)  # ValueError on bad host/scheme
        port_val = validate_port(port)        # ValueError on bad port
        url = build_url(scheme, host_bare, port_val)
        endpoint = normalize_endpoint(url)
        for srv in self.config.server_list:
            if srv.endpoint == endpoint:
                raise ValueError(f"{srv.name} already uses this endpoint ({url})")
        key = self._unique_key(name)
        srv = ServerConfig(key=key, name=name, url=url)
        new_config = copy.deepcopy(self.config)
        new_config.servers[key] = srv
        if not self._save(new_config):
            return None  # error notified; nothing committed
        self.config = new_config
        if self.active_key is None:
            self.active_key = key  # first server becomes the watched one
        self._wake.set()
        self._apply_current()
        self.notify(f"Added server {name}", timeout=2)
        return srv

    def update_server(
        self, key: str, name: str, host: str, port: object
    ) -> ServerConfig | None:
        """Edit a server in place. The key (and therefore the history) is kept;
        if the endpoint changes, the session is dropped so two servers' metrics
        can never mix. Raises ``ValueError`` on bad input / duplicate endpoint.
        Returns ``None`` when the save failed (rolled back — A-09)."""
        srv = self.config.server(key)
        if srv is None:
            raise ValueError(f"server {key!r} is not configured")
        name = (name or "").strip()
        if not name:
            raise ValueError("name is empty")
        scheme, host_part = self._split_scheme(host)
        host_bare = validate_host(host_part)
        port_val = validate_port(port)
        url = build_url(scheme, host_bare, port_val)
        endpoint = normalize_endpoint(url)
        for other in self.config.server_list:
            if other.key != key and other.endpoint == endpoint:
                raise ValueError(f"{other.name} already uses this endpoint ({url})")
        old_endpoint = srv.endpoint
        new_config = copy.deepcopy(self.config)
        new_srv = new_config.servers[key]
        new_srv.name = name
        new_srv.url = url
        if not self._save(new_config):
            return None  # error notified; nothing committed
        self.config = new_config
        if old_endpoint != endpoint:
            # endpoint changed -> the old history belongs to a different
            # server; drop the session (a fresh one is created on next poll)
            self.sessions.remove(key)
            # the new endpoint is a different server: forget any full-history
            # verdict about the old one and fetch the new one in full
            self._full_unsupported.discard(key)
            self._full_retry_left.pop(key, None)
            self._full_pending.add(key)
        self._wake.set()
        self._apply_current()
        self.notify(f"Updated server {name}", timeout=2)
        return new_srv

    def remove_server(self, key: str) -> bool:
        """Delete a server and only its session. The watched server falls back
        to a neighbouring entry, or to the empty state when none remain.
        Returns ``False`` when the save failed — then nothing was removed and
        the session / history / active selection all survive (A-09)."""
        srv = self.config.server(key)
        if srv is None:
            return False
        new_config = copy.deepcopy(self.config)
        del new_config.servers[key]
        if new_config.default_server == key:
            new_config.default_server = next(iter(new_config.servers), "")
        if not self._save(new_config):
            return False  # error notified; nothing committed
        # committed: only now touch the live state
        was_active = key == self.active_key
        index = self.active_index if was_active else -1
        self.config = new_config
        self.sessions.remove(key)  # other servers' histories are untouched
        self._full_pending.discard(key)
        self._full_unsupported.discard(key)
        self._full_retry_left.pop(key, None)
        if was_active:
            servers = self.config.server_list
            if not servers:
                self.active_key = None  # empty state
            else:
                i = min(index, len(servers) - 1) if index >= 0 else 0
                self.active_key = servers[i].key
                # the fallback server was not polled while the deleted one
                # was active — catch it up with a full fetch
                self._full_pending.add(self.active_key)
        self._wake.set()
        self._apply_current()
        self.notify(f"Removed server {srv.name}", timeout=2)
        return True

    def set_default(self, key: str) -> None:
        """Mark a server as the one watched on startup. A failed save leaves
        the default unchanged (A-09)."""
        if self.config.server(key) is None:
            self.notify(f"Server {key!r} is not configured", timeout=2)
            return
        new_config = copy.deepcopy(self.config)
        new_config.default_server = key
        if not self._save(new_config):
            return  # error notified; nothing committed
        self.config = new_config
        self._apply_current()
        self.notify(f"{self.config.server(key).name} is now the default", timeout=2)

    def select_server(self, key: str) -> None:
        """Switch the watched server (the 'Select' operation / Tab cycle)."""
        if self.config.server(key) is None:
            self.notify(f"Server {key!r} is not configured", timeout=2)
            return
        self.active_key = key
        # catching up after the switch: full history on the next tick
        self._full_pending.add(key)
        self._wake.set()  # fetch the new server immediately
        self._apply_current()

    async def test_connection(self, key: str) -> FetchResult:
        """One-shot ``GET /metrics`` against a server (not only the watched
        one), reusing the poll loop's fetcher — no second polling loop. The
        result distinguishes: ok (reachable + compatible), timeout, offline
        (unreachable / connection error), http_error (server responded with a
        non-200 status) and bad_json / bad_payload (incompatible response)."""
        srv = self.config.server(key)
        if srv is None:
            return FetchResult(error=FetchError("offline", "server not configured"))
        fetcher = self._fetcher
        if fetcher is None:
            return FetchResult(error=FetchError("offline", "fetcher not ready"))
        return await fetcher.fetch(srv.url, srv.key)


def run() -> None:
    """Console-script entry point."""
    try:
        app = StrataMonitor()
    except ConfigError as exc:
        # A-08: a corrupted config file is a user-facing condition, not a
        # crash — one readable line on stderr, non-zero exit, no traceback.
        # The corrupted file is never overwritten (config loading refuses).
        print(f"libretop: {exc}", file=sys.stderr)
        raise SystemExit(1)
    app.run()


if __name__ == "__main__":
    run()