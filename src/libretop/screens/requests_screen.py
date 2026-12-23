"""Requests screen — detailed, selectable request history.

A DataTable lists the session's request buffer (up to 500 records — seeded
from the server's full history, then extended by each poll), **paged**: every
page holds exactly as many rows as fit the table's real height, so the table
never scrolls and never grows a scrollbar (the full column tier fills the
panel interior exactly — a scrollbar stealing one cell used to clip the
Duration column). Selecting a row shows its detail (finish reason, token
breakdown, prefill/decode speeds, timing, speculative decoding) in a compact
four-column block below.

One compact pager line sits under the table, inside the Request History
panel: ``1–34 of 500  ◀ Page 1/15 ▶  ←/→ · j/k``. Left / k step toward the
newer requests, Right / j toward the older ones (the arrows are clickable,
hover-highlighted and dimmed + inert at the ends); Up / Down and the mouse
select within the current page. The keys are priority bindings on this view,
so they only act while the Requests screen owns the focus.

Layout (102x50 is the priority size):

* The table panel takes **all** vertical space the compact detail leaves
  (``height: 1fr``); the detail is pinned to its content (four side-by-side
  columns, ~8 rows total) instead of stretching over the screen.
* The column set adapts to the terminal width: the full ten columns fit a
  102-column terminal *exactly* (no horizontal scrolling, no dead space);
  narrower terminals drop the least critical metrics (Gen, TTFT, MTP), which
  remain available in the request detail.
* Rows are rebuilt only when the *displayed* page (or the theme / server /
  column tier) actually changes, so paging position, selection and the
  rendered rows survive the 1 Hz refresh.
"""

from __future__ import annotations

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.events import Click
from textual.widgets import DataTable, Static

from .. import derived as d
from ..models import RequestRecord
from ..state import MonitorState
from ..themes import SEMANTIC_COLORS as SEM
from ..widgets import KvRow, Panel, _resolve_color
from .base import ViewBase

# Column tiers: ``(key, header, content width)``. Numeric cells are padded to
# the content width. DataTable renders each column as ``width + 2`` (cell
# padding), so the full tier is ``sum(78) + 2*10 = 98`` — exactly the table's
# interior width on a 102-column terminal: every column visible, no
# horizontal scrolling, no unused space. The compact tier
# (``sum(56) + 2*7 = 70 <= 76``) fits 80-column terminals and drops the least
# critical metrics (Gen, TTFT, MTP); they stay in the request detail.
REQ_FULL = (
    ("time", "Time", 9),
    ("finish", "Finish", 10),
    ("gen", "Gen", 3),
    ("prompt", "Prompt", 8),
    ("reuse", "Reuse", 8),
    ("output", "Output", 8),
    ("toks", "tok/s", 8),
    ("ttft", "TTFT", 8),
    ("mtp", "MTP", 8),
    ("dur", "Duration", 8),
)
REQ_COMPACT = (
    ("time", "Time", 8),
    ("finish", "Finish", 8),
    ("prompt", "Prompt", 8),
    ("reuse", "Reuse", 8),
    ("output", "Output", 8),
    ("toks", "tok/s", 8),
    ("dur", "Dur", 8),
)
#: View width at which the full tier fits without horizontal scrolling.
REQ_FULL_MIN_WIDTH = 102

# finish_reason colours (a *reason*, not a success state — ``length`` means the
# output limit was reached, which is expected behaviour when benchmarking, so
# it is a caution yellow, never an error red).
FINISH_COLORS = {
    "stop": "green",
    "length": "yellow",
    "error": "red",
    "cancel": "peach",
    "disconnect": "peach",
}


def _align(text: str, width: int, right: bool = True) -> str:
    text = text[:width]
    return text.rjust(width) if right else text.ljust(width)


class PagerArrow(Static):
    """A clickable pagination arrow in the Requests pager.

    Left-button clicks only and a native ``:hover`` highlight — the same
    rules as the nav bar. The view toggles the ``-off`` class to dim and
    disable the arrow at the ends of the history. It never takes focus, so
    Up/Down selection stays with the table.
    """

    can_focus = False

    def __init__(self, glyph: str, step: int, view: "RequestsView", id: str) -> None:
        super().__init__(glyph, id=id, classes="req-pager-arrow")
        self._step = step
        self._view = view

    async def on_click(self, event: Click) -> None:
        if event.button != 1:
            return  # left button only — same rule as the nav bar
        self._view.page_step(self._step)


class RequestsView(ViewBase):
    NAV_KEY = "2"

    # Pager keys. *Priority* bindings on the view: they run before the focused
    # table's own left/right (which would only scroll an overflow that no
    # longer exists), and — because the binding chain only contains the
    # focused widget's ancestors — only while the Requests screen owns the
    # focus. Up/Down/Enter keep their native row-selection meaning.
    BINDINGS = [
        Binding("left", "page_prev", show=False, priority=True),
        Binding("right", "page_next", show=False, priority=True),
        Binding("k", "page_prev", show=False, priority=True),
        Binding("j", "page_next", show=False, priority=True),
    ]

    # Column tier currently built into the table and the (server, theme, row
    # keys) guard of the current rows — see update_body.
    _tier_cols = None
    _guard_key = None

    # -- pagination state ----------------------------------------------------
    #: 0-based page index (0 = the newest requests)
    _page: int = 0
    #: an explicit pager jump (keys / arrow clicks) awaiting the next update;
    #: wins over the selection-anchored page computation
    _pending_page: int | None = None
    #: the slice currently rendered in the table (oldest page order: newest
    #: first) — the selection is read from it, never from table internals
    _rendered: list[RequestRecord] = []
    #: the server the current page belongs to (a switch restarts at page 0)
    _view_server: str | None = None

    def compose(self):
        with Vertical(id="req-body"):
            with Panel("REQUEST HISTORY", id="req-panel-table"):
                yield DataTable(id="req-table", cursor_type="row", zebra_stripes=False)
                # One compact pager line under the table, inside the panel:
                # range · clickable arrows around the page info · key hints.
                with Horizontal(id="req-pager"):
                    yield Static("", id="req-pager-range")
                    yield PagerArrow("◀", -1, self, "req-pager-prev")
                    yield Static("", id="req-pager-info")
                    yield PagerArrow("▶", +1, self, "req-pager-next")
                    yield Static("←/→ · j/k", id="req-pager-keys")
            with Panel("REQUEST DETAIL", id="req-panel-detail"):
                yield Static("Select a request to inspect it.", id="req-detail-empty", classes="ov-dim")
                with Vertical(id="req-detail"):
                    yield Static("", id="req-detail-title", classes="ov-value")
                    # Compact detail: four side-by-side groups instead of one
                    # long vertical list, so the table keeps the screen.
                    with Horizontal(id="req-detail-cols"):
                        with Vertical(classes="req-detail-col"):
                            yield KvRow("Finish", id="rd-finish")
                            yield KvRow("Started", id="rd-started")
                            yield KvRow("Duration", id="rd-duration")
                            yield KvRow("TTFT", id="rd-ttft")
                        with Vertical(classes="req-detail-col"):
                            # token breakdown: total vs. cache-served vs.
                            # actually processed — three distinct numbers
                            yield KvRow("Prompt total", id="rd-prompt-total")
                            yield KvRow("From cache", id="rd-cache")
                            yield KvRow("Processed", id="rd-processed")
                            yield KvRow("Reuse", id="rd-reuse")
                            yield KvRow("Output", id="rd-output")
                        with Vertical(classes="req-detail-col"):
                            yield KvRow("Prefill", id="rd-prefill")
                            yield KvRow("Decode", id="rd-decode")
                            yield KvRow("Engine gen", id="rd-gen")
                        with Vertical(classes="req-detail-col"):
                            yield KvRow("MTP", id="rd-mtp")
                            yield KvRow("Expert hit rate", id="rd-expert")
                            yield KvRow("PCIe share", id="rd-pcie")
                            yield KvRow("Blobs RAM/file", id="rd-blobs")

    def on_resize(self, event) -> None:
        """Terminal resize: the CSS layout adapts on its own, but the table's
        column tier is chosen in Python (REQ_FULL / REQ_COMPACT) — re-measure
        and rebuild only when the tier actually changes."""
        state_fn = getattr(self.app, "monitor_state", None)
        if not callable(state_fn):
            return
        try:
            self.update_body(state_fn())
        except NoMatches:
            pass  # view not composed yet; the next poll refreshes it

    def update_body(self, state: MonitorState) -> None:
        table = self.query_one("#req-table", DataTable)
        # The app size is the reliable terminal width (the view may not be
        # laid out yet on the first update); the table interior is 4 columns
        # narrower (panel border + padding).
        cols = REQ_FULL if self.app.size.width >= REQ_FULL_MIN_WIDTH else REQ_COMPACT
        if cols is not self._tier_cols:
            table.clear(columns=True)
            for _key, label, width in cols:
                table.add_column(label, width=width)
            self._tier_cols = cols
            self._guard_key = None  # the rows are gone — force a rebuild
        widths = {key: width for key, _label, width in cols}

        pager = self.query_one("#req-pager", Horizontal)
        records = self._records(state)  # newest first
        if not records:
            table.clear()
            self._guard_key = None
            self._rendered = []
            self._page = 0
            pager.styles.display = "none"
            self.query_one("#req-detail-empty", Static).update("No requests recorded.")
            self.query_one("#req-detail", Vertical).styles.display = "none"
            return
        self.query_one("#req-detail-empty", Static).styles.display = "none"
        self.query_one("#req-detail", Vertical).styles.display = "block"
        pager.styles.display = "block"

        rpp = self._rows_per_page(table)
        pages = max(1, -(-len(records) // rpp))  # ceil division

        # -- where the view points after this update -------------------------
        if self._pending_page is not None:
            # an explicit pager jump (keys / arrow clicks) wins over the
            # selection-anchored computation
            self._page = min(max(self._pending_page, 0), pages - 1)
            self._pending_page = None
            cursor_row = 0
        elif state.server_key != self._view_server:
            # a different server: start at its newest page
            self._page = 0
            cursor_row = 0
        else:
            sel_id = self._selected_id(table)
            idx = None
            if sel_id is not None:
                for i, r in enumerate(records):
                    if (r.id or d.NA) == sel_id:
                        idx = i
                        break
            if idx is not None:
                # The selected request survived this update: keep it under the
                # cursor, on whatever page it now lives. A new arrival therefore
                # never drags a reader of older pages back to page one — the
                # selection (not the page index) anchors the view.
                self._page = idx // rpp
                cursor_row = idx % rpp
            else:
                # no selection, or it was evicted (oldest records dropped):
                # keep the page, clamped to what is left
                self._page = min(self._page, pages - 1)
                cursor_row = 0
        self._view_server = state.server_key

        page_recs = records[self._page * rpp : (self._page + 1) * rpp]
        keys = self._row_keys(page_recs)
        # Rebuild only on real change — the guard keys off the *displayed*
        # page (server, baked palette, row keys). An unchanged poll keeps the
        # existing rows: selection, cursor and the rendered page all survive,
        # and a 500-request buffer never re-renders while idle.
        guard = (state.server_key, self._baked_palette(), keys)
        rebuilt = guard != self._guard_key
        if rebuilt:
            table.clear()
            for rec, key in zip(page_recs, keys):
                table.add_row(*self._cells(rec, cols, widths), key=key)
            self._guard_key = guard
            self._rendered = list(page_recs)
            try:
                table.move_cursor(row=min(cursor_row, max(0, len(page_recs) - 1)))
            except Exception:  # noqa: BLE001
                pass

        # Keep a valid cursor and sync the detail to it — deterministic even
        # when no RowHighlighted event fires (e.g. right after a rebuild).
        if table.row_count:
            try:
                if table.cursor_coordinate is None or table.cursor_coordinate.row >= table.row_count:
                    table.move_cursor(row=0)
            except Exception:  # noqa: BLE001
                table.move_cursor(row=0)
            row = table.cursor_coordinate.row if table.cursor_coordinate is not None else 0
            if row < len(page_recs):
                self._show_detail(page_recs[row])

        self._update_pager(len(records), rpp, pages)

    # -- pagination helpers ----------------------------------------------------

    def _rows_per_page(self, table: DataTable) -> int:
        """Rows per page = the table's *real* available height minus its
        header row, so the paged table fits exactly: it never scrolls and
        never grows a scrollbar (whose cell would clip the last column).
        Before the first layout the size is unknown — estimate from the
        terminal height and correct on the next update."""
        height = table.container_size.height or table.region.height
        if height <= 0:
            return max(1, self.app.size.height - 15)
        return max(1, height - 1)

    def _selected_id(self, table: DataTable) -> str | None:
        """The request id under the table cursor (the user's selection), read
        from the slice we rendered — never from the table's internals."""
        if not self._rendered:
            return None
        try:
            coord = table.cursor_coordinate
            if coord is None:
                return None
            row = coord.row
            if 0 <= row < len(self._rendered):
                return self._rendered[row].id or d.NA
        except Exception:  # noqa: BLE001
            pass
        return None

    def page_step(self, step: int) -> None:
        """Move one page (``-1`` toward the newer, ``+1`` toward the older
        requests) and redraw. Inert at the ends — the arrows are dimmed and
        disabled there too."""
        if not hasattr(self.app, "monitor_state"):
            return
        state = self.app.monitor_state()
        records = self._records(state)
        if not records:
            return
        table = self.query_one("#req-table", DataTable)
        rpp = self._rows_per_page(table)
        pages = max(1, -(-len(records) // rpp))
        target = min(max(self._page + step, 0), pages - 1)
        if target == self._page:
            return  # at the end
        self._pending_page = target
        self.update_body(state)

    def action_page_prev(self) -> None:
        self.page_step(-1)

    def action_page_next(self) -> None:
        self.page_step(1)

    def _update_pager(self, total: int, rpp: int, pages: int) -> None:
        start = self._page * rpp + 1
        end = min((self._page + 1) * rpp, total)
        self.query_one("#req-pager-range", Static).update(f"{start}–{end} of {total}")
        self.query_one("#req-pager-info", Static).update(f"Page {self._page + 1}/{pages}")
        self.query_one("#req-pager-prev").set_class(self._page <= 0, "-off")
        self.query_one("#req-pager-next").set_class(self._page >= pages - 1, "-off")

    @staticmethod
    def _records(state: MonitorState) -> list[RequestRecord]:
        """The session's request buffer, newest first (the deque is stored
        oldest first). Empty when there is no session yet."""
        session = state.session
        if session is None:
            return []
        return list(reversed(session.request_records))

    def _baked_palette(self) -> tuple[str, ...]:
        """The palette entries a rebuild would bake into the finish cells.

        Keying the rebuild guard off these actual colours (instead of the
        theme name) makes a theme switch re-bake the rows once the CSS
        variables have actually landed — Textual flips the theme name one
        tick before the variables update."""
        variables = getattr(self.app, "theme_variables", None) or {}
        return tuple(variables.get(name, "") for name in sorted(set(FINISH_COLORS.values())))

    @staticmethod
    def _row_keys(recs: list[RequestRecord]) -> tuple[str, ...]:
        keys: list[str] = []
        seen: set[str] = set()
        for rec in recs:
            key = rec.id or d.NA
            if key in seen:
                key = f"{key}-{len(seen)}"
            seen.add(key)
            keys.append(key)
        return tuple(keys)

    def _cells(self, rec: RequestRecord, cols, widths: dict[str, int]) -> list:
        reuse = d.prefix_reuse_fraction(rec)
        acc = d.mtp_acceptance(rec.drafts_accepted, rec.drafts_offered)
        finish = rec.finish or "—"
        color = FINISH_COLORS.get(finish)
        # TTFT in seconds from whichever field the server provides
        # (Strata first_engine_token_s / XeStrata ttft_ms) — B-05.
        ttft_s = d.request_ttft_s(rec)
        ttft = d.fmt_num(ttft_s, 2) + "s" if ttft_s is not None else d.NA
        # Lazy per column: a tier only evaluates the columns it actually has
        # (the compact tier has no gen/ttft/mtp width entries).
        builders = {
            "time": lambda: _align(d.fmt_clock(rec.time), widths["time"], right=False),
            "finish": lambda: Text(finish, style=_resolve_color(self, color) if color else None),
            "gen": lambda: _align(str(rec.gen) if rec.gen is not None else "—", widths["gen"]),
            "prompt": lambda: _align(
                d.fmt_tokens(rec.prompt_total or rec.prompt_tokens), widths["prompt"]
            ),
            "reuse": lambda: _align(d.fmt_pct(reuse, 1), widths["reuse"]),
            "output": lambda: _align(d.fmt_tokens(rec.output_tokens), widths["output"]),
            "toks": lambda: _align(d.fmt_num(rec.decode_tok_s), widths["toks"]),
            "ttft": lambda: _align(ttft, widths["ttft"]),
            "mtp": lambda: _align(d.fmt_pct(acc, 1), widths["mtp"]),
            "dur": lambda: _align(d.fmt_duration(rec.duration_s), widths["dur"]),
        }
        return [builders[key]() for key, _label, _width in cols]

    @on(DataTable.RowHighlighted)
    def _row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        state = self.app.monitor_state() if hasattr(self.app, "monitor_state") else None
        records = self._records(state) if state is not None else []
        if not records:
            return
        row_key = event.row_key
        if row_key is None:
            return
        # Match the row key back to a record (keys may be de-duplicated).
        rid = str(row_key.value)
        base_id = rid.split("-")[0] if "-" in rid else rid
        rec = next((r for r in records if (r.id or d.NA) == base_id or str(r.id) == rid), None)
        if rec is None:
            rec = records[0]
        self._show_detail(rec)

    def _show_detail(self, rec: RequestRecord) -> None:
        reuse = d.prefix_reuse_fraction(rec)
        acc = d.mtp_acceptance(rec.drafts_accepted, rec.drafts_offered)
        title = self.query_one("#req-detail-title", Static)
        title.update(self._txt((f"Request {rec.id or '?'}", "bold " + SEM["heading_neutral"])))
        finish = rec.finish or d.NA
        self.query_one("#rd-finish", KvRow).set(
            finish, color_var=FINISH_COLORS.get(finish) or "text"
        )
        self.query_one("#rd-started", KvRow).set(d.fmt_clock(rec.time))
        self.query_one("#rd-duration", KvRow).set(d.fmt_duration(rec.duration_s))
        ttft_s = d.request_ttft_s(rec)
        self.query_one("#rd-ttft", KvRow).set(
            d.fmt_num(ttft_s, 2) + "s" if ttft_s is not None else d.NA
        )
        # Token breakdown — three distinct quantities: the total prompt, the
        # part the prefix cache already served, and the part actually
        # processed during prefill.
        self.query_one("#rd-prompt-total", KvRow).set(
            d.fmt_tokens(rec.prompt_total or rec.prompt_tokens)
        )
        self.query_one("#rd-cache", KvRow).set(d.fmt_tokens(rec.reused))
        self.query_one("#rd-processed", KvRow).set(d.fmt_tokens(rec.prompt_read))
        self.query_one("#rd-reuse", KvRow).set(d.fmt_pct(reuse, 2))
        self.query_one("#rd-output", KvRow).set(d.fmt_tokens(rec.output_tokens))
        # Prefill speed uses *processed* tokens only (cache-served tokens
        # never went through the model) — the same quantity the Recent
        # Requests table and the PREFILL chart backfill use.
        prefill = d.safe_div(rec.prompt_read, rec.prompt_ms / 1000.0) if rec.prompt_ms else None
        self.query_one("#rd-prefill", KvRow).set(
            f"{d.fmt_num(prefill, 0)} tok/s" if prefill is not None else d.NA
        )
        self.query_one("#rd-decode", KvRow).set(
            f"{d.fmt_num(rec.decode_tok_s)} tok/s" if rec.decode_tok_s is not None else d.NA
        )
        self.query_one("#rd-gen", KvRow).set(str(rec.gen) if rec.gen is not None else d.NA)
        self.query_one("#rd-mtp", KvRow).set(
            f"{d.fmt_pct(acc, 1)} ({rec.drafts_accepted}/{rec.drafts_offered})"
            if rec.drafts_offered
            else d.NA
        )
        self.query_one("#rd-expert", KvRow).set(d.fmt_pct(rec.hit_rate, 1))
        self.query_one("#rd-pcie", KvRow).set(d.fmt_pct(rec.pcie_share, 1))
        blobs = (
            f"{rec.ram_blobs if rec.ram_blobs is not None else '—'}"
            f"/{rec.file_blobs if rec.file_blobs is not None else '—'}"
        )
        self.query_one("#rd-blobs", KvRow).set(blobs)