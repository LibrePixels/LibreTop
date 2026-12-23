"""Servers screen — manage the monitored servers from the TUI.

A DataTable lists every configured server (name, address, availability,
known model, and markers for the watched / default server). Six operations
are available from both the keyboard and the mouse, and every one of them
runs the *same* app method (the toolbar buttons and the key bindings call
the identical view methods — there is no second implementation):

* **Add** (``a``) — a Name / Host / Port form (localhost, IPv4, IPv6, DNS,
  optional ``https://``); validates empty values, port range and duplicate
  endpoints. The first server becomes the watched one.
* **Edit** (``e``) — the same form prefilled; renaming keeps the server's
  internal key (so its history survives), changing the endpoint drops the
  session so two servers' metrics can never mix.
* **Delete** (``d``) — with a confirmation dialog; removes only that
  server's session and falls back to a neighbouring server / empty state.
* **Test connection** (``c``) — a one-shot ``GET /metrics`` (bounded timeout)
  that distinguishes reachable / timeout / HTTP error / incompatible reply.
* **Set default** (``s``) — the server watched on startup.
* **Select** (Enter / the button) — switch the watched server now.

Every toolbar button carries the key that triggers it in its own label
(``[a] Add`` … ``[Enter] Select``), so no separate hint line is needed. The
labels are built from non-markup ``Content`` — a literal ``[a]`` would
otherwise be parsed as a style tag and vanish.

The form and the confirmation are native ``ModalScreen`` overlays with arrow-
key navigation between their buttons (left/right hop focus; text fields keep
their normal cursor movement, and the delete dialog defaults to Cancel). The
screen never contacts a server beyond ``GET /metrics`` and never starts/stops/
configures an inference server.
"""

from __future__ import annotations

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.content import Content
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Static

from ..config import split_scheme, validate_host, validate_port
from ..state import MonitorState, ServerRowInfo
from ..widgets import Panel, _resolve_color
from .base import ViewBase

# Column tiers: ``(key, header, content width)``. DataTable renders each
# column as ``width + 2`` (cell padding). FULL fits a 102-column terminal
# (interior 98): ``sum(83) + 2*6 = 95``. COMPACT (80-column terminal,
# interior 76) drops the model: ``sum(61) + 2*5 = 71``.
SRV_FULL = (
    ("name", "Name", 20),
    ("addr", "Address", 22),
    ("status", "Status", 10),
    ("model", "Model", 18),
    ("active", "Active", 6),
    ("default", "Default", 7),
)
SRV_COMPACT = (
    ("name", "Name", 18),
    ("addr", "Address", 20),
    ("status", "Status", 10),
    ("active", "Active", 6),
    ("default", "Default", 7),
)
SRV_FULL_MIN_WIDTH = 100

#: availability colour per connection state (a distinct word + colour, so the
#: state never relies on colour alone)
STATUS_COLORS = {
    "live": "green",
    "connecting": "yellow",
    "offline": "red",
    "error": "peach",   # server responded, but wrong/incompatible
    "none": "subtext0",  # never watched yet
}
STATUS_TEXT = {
    "live": "live",
    "connecting": "connecting",
    "offline": "offline",
    "error": "error",
    "none": "not polled",
}


def _truncate(text: str, width: int) -> str:
    text = text or ""
    return text if len(text) <= width else text[: width - 1] + "…"


def _btn(label: str) -> Content:
    """A button label with markup parsing disabled.

    ``Button`` labels go through Rich markup parsing, so a literal ``[a]``
    would be consumed as a style tag; ``markup=False`` keeps the shortcut
    hints (``[a] Add``, ``[Enter] Select``) exactly as written.
    """
    return Content.from_text(label, markup=False)


class _DialogButtonNav:
    """Mixin for dialog screens: left/right arrows hop focus between buttons.

    The bindings live on the *screen* and are ordinary (non-priority), so a
    key is only handed to them when no focused widget claims it first:

    * an :class:`Input` has its own ``left``/``right`` bindings (``cursor_*``),
      so while a text field is focused the arrows keep moving the text cursor
      and never reach this mixin;
    * a focused :class:`Button` has no arrow bindings of its own, so the key
      falls through to the screen and moves focus between the dialog's
      buttons (wrapping around, like Tab).

    Tab / Shift+Tab / Enter / Escape and the mouse keep working unchanged —
    this only *adds* the two arrow keys.
    """

    def action_dialog_button_left(self) -> None:
        self._dialog_button_step(-1)

    def action_dialog_button_right(self) -> None:
        self._dialog_button_step(1)

    def _dialog_button_step(self, step: int) -> None:
        buttons = list(self.query(Button))
        if not buttons:
            return
        focused = self.focused
        if focused in buttons:
            target = buttons[(buttons.index(focused) + step) % len(buttons)]
        else:
            # nothing with arrow bindings in the way — enter at the far end
            target = buttons[0] if step > 0 else buttons[-1]
        target.focus()


class ServerFormScreen(_DialogButtonNav, ModalScreen[dict | None]):
    """Add / Edit form: Name, Host, Port. Dismisses with the values or None."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        # arrows hop focus between the dialog's buttons when one is focused;
        # inside a text field Input's own bindings move the cursor instead
        Binding("left", "dialog_button_left", show=False),
        Binding("right", "dialog_button_right", show=False),
    ]

    def __init__(self, title: str, name: str = "", host: str = "", port: str = "") -> None:
        super().__init__()
        self._title = title
        self._name = name
        self._host = host
        self._port = port

    def compose(self):
        with Vertical(id="srv-form"):
            yield Static(self._title, id="srv-form-title", classes="srv-modal-title")
            yield Static("Name", classes="srv-modal-label")
            yield Input(value=self._name, id="srv-name", placeholder="e.g. Strata")
            yield Static("Host", classes="srv-modal-label")
            yield Input(
                value=self._host,
                id="srv-host",
                placeholder="localhost · 10.0.0.5 · [::1] · example.com",
            )
            yield Static("Port", classes="srv-modal-label")
            yield Input(value=self._port, id="srv-port", placeholder="8081")
            yield Static("", id="srv-error", classes="srv-modal-error")
            with Horizontal(id="srv-form-buttons"):
                yield Button("Save", id="srv-save", variant="success")
                yield Button("Cancel", id="srv-cancel")

    @on(Button.Pressed, "#srv-save")
    def _save(self) -> None:
        name = self.query_one("#srv-name", Input).value.strip()
        host = self.query_one("#srv-host", Input).value.strip()
        port = self.query_one("#srv-port", Input).value.strip()
        # format validation inline (the same validators the app uses); the
        # authoritative duplicate-endpoint check happens in the app on submit
        try:
            if not name:
                raise ValueError("name is empty")
            _scheme, host_part = split_scheme(host)
            validate_host(host_part)
            validate_port(port)
        except ValueError as exc:
            self.query_one("#srv-error", Static).update(str(exc))
            return
        self.dismiss({"name": name, "host": host, "port": port})

    @on(Button.Pressed, "#srv-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmDeleteScreen(_DialogButtonNav, ModalScreen[bool]):
    """Delete confirmation. Dismisses True (delete) or False (cancel)."""

    # The safer choice is focused by default: a stray Enter (or a reflexive
    # one) dismisses the dialog instead of deleting the server. Arrows then
    # hop between Cancel and Delete; Enter on Delete still deletes.
    AUTO_FOCUS = "#srv-confirm-no"

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("left", "dialog_button_left", show=False),
        Binding("right", "dialog_button_right", show=False),
    ]

    def __init__(self, name: str) -> None:
        super().__init__()
        self._name = name

    def compose(self):
        with Vertical(id="srv-confirm"):
            yield Static(
                f"Delete server '{self._name}'?",
                id="srv-confirm-title",
                classes="srv-modal-title",
            )
            yield Static(
                "Its history will be lost. This cannot be undone.",
                classes="srv-modal-dim",
            )
            with Horizontal(id="srv-confirm-buttons"):
                yield Button("Delete", id="srv-confirm-yes", variant="error")
                yield Button("Cancel", id="srv-confirm-no")

    @on(Button.Pressed, "#srv-confirm-yes")
    def _yes(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#srv-confirm-no")
    def _no(self) -> None:
        self.dismiss(False)

    def action_cancel(self) -> None:
        self.dismiss(False)


class ServersView(ViewBase):
    NAV_KEY = "6"

    _tier_cols = None
    _guard_key = None
    _rows: list[ServerRowInfo] = []

    def compose(self):
        with Vertical(id="srv-body"):
            with Panel("SERVERS", id="srv-panel"):
                yield Static(
                    "No servers configured — press a (or Add) to add one.",
                    id="srv-empty",
                    classes="srv-dim",
                )
                yield DataTable(id="srv-table", cursor_type="row", zebra_stripes=False)
                # each button's label carries the key that triggers it, so the
                # toolbar is self-documenting (no separate hint line). The
                # labels are non-markup Content: a literal "[a]" in a markup
                # label would be parsed as a style tag and disappear.
                with Horizontal(id="srv-toolbar"):
                    yield Button(_btn("[a] Add"), id="srv-add", variant="success")
                    yield Button(_btn("[e] Edit"), id="srv-edit")
                    yield Button(_btn("[d] Delete"), id="srv-delete", variant="error")
                    yield Button(_btn("[c] Test"), id="srv-test")
                    yield Button(_btn("[s] Set default"), id="srv-default")
                    yield Button(_btn("[Enter] Select"), id="srv-select")

    def on_show(self) -> None:
        """Take focus for the table when the view is shown, so the arrow keys
        and Enter (row selection) work right away."""
        try:
            self.query_one("#srv-table", DataTable).focus()
        except Exception:  # noqa: BLE001
            pass

    def on_resize(self, event) -> None:
        state_fn = getattr(self.app, "monitor_state", None)
        if not callable(state_fn):
            return
        try:
            self.update_body(state_fn())
        except NoMatches:
            pass

    # -- rendering ---------------------------------------------------------

    def update_body(self, state: MonitorState) -> None:
        table = self.query_one("#srv-table", DataTable)
        cols = SRV_FULL if self.app.size.width >= SRV_FULL_MIN_WIDTH else SRV_COMPACT
        if cols is not self._tier_cols:
            table.clear(columns=True)
            for _key, label, width in cols:
                table.add_column(label, width=width)
            self._tier_cols = cols
            self._guard_key = None
        widths = {key: width for key, _label, width in cols}

        rows = list(state.server_rows)
        self._rows = rows
        self.query_one("#srv-empty", Static).styles.display = (
            "none" if rows else "block"
        )
        if not rows:
            if table.row_count:
                table.clear()
                self._guard_key = None
            return

        guard = (self._row_signature(rows), self._baked_palette())
        if guard != self._guard_key:
            table.clear()
            for row in rows:
                table.add_row(*self._cells(row, cols, widths), key=row.key)
            self._guard_key = guard

        # keep a valid cursor on the table
        if table.row_count:
            try:
                if table.cursor_coordinate is None or table.cursor_coordinate.row >= table.row_count:
                    table.move_cursor(row=0)
            except Exception:  # noqa: BLE001
                table.move_cursor(row=0)

    @staticmethod
    def _row_signature(rows: list[ServerRowInfo]) -> tuple:
        return tuple(
            (r.key, r.name, r.url, r.host, r.port, r.active, r.is_default, r.conn, r.model)
            for r in rows
        )

    def _baked_palette(self) -> tuple[str, ...]:
        variables = getattr(self.app, "theme_variables", None) or {}
        return tuple(
            variables.get(name, "") for name in sorted(set(STATUS_COLORS.values()))
        )

    def _cells(self, row: ServerRowInfo, cols, widths: dict[str, int]) -> list:
        addr = f"{row.host}:{row.port}" if row.port else row.host
        status_color = STATUS_COLORS.get(row.conn, "subtext0")
        status_text = STATUS_TEXT.get(row.conn, row.conn or "—")
        builders = {
            "name": lambda: _truncate(row.name, widths["name"]),
            "addr": lambda: _truncate(addr, widths["addr"]),
            "status": lambda: status_text,
            "model": lambda: _truncate(row.model or "—", widths["model"]),
            "active": lambda: "●" if row.active else "",
            "default": lambda: "★" if row.is_default else "",
        }
        cells = []
        for key, _label, _width in cols:
            value = builders[key]()
            if key == "status":
                value = self._status_cell(value, status_color)
            elif key == "active" and row.active:
                value = self._marker_cell("●", status_color)
            elif key == "default" and row.is_default:
                value = self._marker_cell("★", "lavender")
            cells.append(value)
        return cells

    def _status_cell(self, text: str, color: str) -> Text:
        return Text(text, style=_resolve_color(self, color))

    def _marker_cell(self, mark: str, color: str) -> Text:
        return Text(mark, style="bold " + _resolve_color(self, color))

    # -- operations (shared by the buttons and the key bindings) ------------

    def _cursor_key(self) -> str | None:
        table = self.query_one("#srv-table", DataTable)
        if not self._rows:
            return None
        try:
            coord = table.cursor_coordinate
            if coord is None:
                table.move_cursor(row=0)
                coord = table.cursor_coordinate
            if coord is None:
                return None
            idx = coord.row
            if 0 <= idx < len(self._rows):
                return self._rows[idx].key
        except Exception:  # noqa: BLE001
            pass
        return self._rows[0].key if self._rows else None

    @on(DataTable.RowSelected)
    def _row_selected(self, event: DataTable.RowSelected) -> None:
        """Enter / re-click on the cursor row -> Select that server."""
        if event.row_key is None:
            return
        self.app.select_server(str(event.row_key.value))

    @on(Button.Pressed, "#srv-add")
    def _add(self) -> None:
        self.begin_add()

    @on(Button.Pressed, "#srv-edit")
    def _edit(self) -> None:
        self.begin_edit()

    @on(Button.Pressed, "#srv-delete")
    def _delete(self) -> None:
        self.begin_delete()

    @on(Button.Pressed, "#srv-test")
    async def _test(self) -> None:
        await self.begin_test()

    @on(Button.Pressed, "#srv-default")
    def _default(self) -> None:
        self.begin_set_default()

    @on(Button.Pressed, "#srv-select")
    def _select(self) -> None:
        self.begin_select()

    # The modal operations use ``push_screen(screen, callback=...)`` (not
    # ``push_screen_wait``), so they run straight from a key binding / button
    # press without a worker; the callback acts on the dismiss result.

    def begin_add(self) -> None:
        # editable example defaults (a clean install needs no preconfigured server)
        self.app.push_screen(
            ServerFormScreen("Add server", name="", host="127.0.0.1", port="8081"),
            callback=self._after_form_add,
        )

    def _after_form_add(self, result) -> None:
        if result is None:
            return
        try:
            self.app.add_server(result["name"], result["host"], result["port"])
        except ValueError as exc:
            self.app.notify(str(exc), timeout=4)

    def begin_edit(self) -> None:
        key = self._cursor_key()
        if key is None:
            self.app.notify("No server selected", timeout=2)
            return
        srv = self.app.config.server(key)
        if srv is None:
            return
        # prefill: host field carries scheme+host (https stays visible), the
        # port has its own field — no duplicated/conflicting port
        host_field = srv.host if srv.scheme == "http" else f"{srv.scheme}://{srv.host}"
        self.app.push_screen(
            ServerFormScreen("Edit server", name=srv.name, host=host_field,
                             port=str(srv.port)),
            callback=lambda r: self._after_form_edit(key, r),
        )

    def _after_form_edit(self, key, result) -> None:
        if result is None:
            return
        try:
            self.app.update_server(key, result["name"], result["host"], result["port"])
        except ValueError as exc:
            self.app.notify(str(exc), timeout=4)

    def begin_delete(self) -> None:
        key = self._cursor_key()
        if key is None:
            self.app.notify("No server selected", timeout=2)
            return
        srv = self.app.config.server(key)
        if srv is None:
            return
        self.app.push_screen(
            ConfirmDeleteScreen(srv.name),
            callback=lambda ok: self._after_delete(key, ok),
        )

    def _after_delete(self, key, ok) -> None:
        if ok:
            self.app.remove_server(key)

    async def begin_test(self) -> None:
        key = self._cursor_key()
        if key is None:
            self.app.notify("No server selected", timeout=2)
            return
        result = await self.app.test_connection(key)
        self.app.notify(self._test_message(key, result), timeout=5)

    def begin_set_default(self) -> None:
        key = self._cursor_key()
        if key is None:
            self.app.notify("No server selected", timeout=2)
            return
        self.app.set_default(key)

    def begin_select(self) -> None:
        key = self._cursor_key()
        if key is None:
            self.app.notify("No server selected", timeout=2)
            return
        self.app.select_server(key)

    def _test_message(self, key: str, result) -> str:
        srv = self.app.config.server(key)
        name = srv.name if srv else key
        if result.ok:
            snap = result.snapshot
            model = snap.engine.model if snap and snap.engine else ""
            return f"{name}: reachable" + (f" — model {model}" if model else "")
        err = result.error
        kind = err.kind if err else "offline"
        msg = err.message if err else ""
        if kind == "timeout":
            return f"{name}: timed out — server unreachable within the timeout"
        if kind == "http_error":
            return f"{name}: HTTP error ({msg}) — server responded, endpoint may be wrong"
        if kind == "response_too_large":
            return f"{name}: response too large — endpoint may be wrong"
        if kind in ("bad_json", "bad_payload"):
            return f"{name}: incompatible response — {msg}"
        return f"{name}: unreachable — {msg or kind}"