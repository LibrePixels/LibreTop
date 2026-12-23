"""Server management tests — CRUD, validation, persistence, session
isolation, connection testing, config-change concurrency, and the Servers
screen (rendering + keyboard/mouse operations).

All HTTP is mocked; no inference is performed and no real server is touched.
Every app that mutates the configuration writes to a per-test temporary
``config_path`` so the repository's own ``config.toml`` is never touched.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest
from textual.widgets import Button, DataTable, Input

from libretop.app import StrataMonitor
from libretop.client import FetchResult
from libretop.config import MonitorConfig, ServerConfig, load_config
from libretop.history import FetchError
from libretop.models import parse_metrics

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "strata_metrics.json").read_text())


class FakeFetcher:
    """Returns the stored snapshot for any URL (the default mock)."""

    def __init__(self, raw=None):
        self.raw = raw if raw is not None else FIXTURE
        self.calls: list[tuple[str, str]] = []

    async def fetch(self, url, server="", full=False):
        self.calls.append((url, server))
        return FetchResult(snapshot=parse_metrics(self.raw, server=server), raw=self.raw)

    async def aclose(self):
        pass


def make_app(tmp_path, servers=None, fetcher=None, default_server="strata", **kw):
    if servers is None:
        servers = {"strata": ServerConfig("strata", "Strata", "http://127.0.0.1:8081")}
    cfg = MonitorConfig(servers=servers, default_server=default_server, **kw)
    return StrataMonitor(
        config=cfg, fetcher=fetcher or FakeFetcher(),
        config_path=tmp_path / "config.toml",
    )


def two_servers():
    return {
        "alpha": ServerConfig("alpha", "Alpha", "http://alpha:8081"),
        "beta": ServerConfig("beta", "Beta", "http://beta:8082"),
    }


async def settle(pilot):
    await pilot.pause()
    await pilot.pause()
    await pilot.pause()


def snap(server="s"):
    return parse_metrics(copy.deepcopy(FIXTURE), server=server)


# ---------------------------------------------------------------------------
# CRUD (app level)
# ---------------------------------------------------------------------------


class TestServerCrud:
    @pytest.mark.asyncio
    async def test_add_server(self, tmp_path):
        app = make_app(tmp_path)
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            srv = app.add_server("My Server", "10.0.0.5", "9000")
            assert srv.key == "my-server"          # slugified stable key
            assert srv.url == "http://10.0.0.5:9000"
            assert "my-server" in app.config.servers
            # persisted to the temp config
            reloaded = load_config(tmp_path / "config.toml")
            assert "my-server" in reloaded.servers
            assert reloaded.servers["my-server"].url == "http://10.0.0.5:9000"

    @pytest.mark.asyncio
    async def test_add_first_server_becomes_active(self, tmp_path):
        app = make_app(tmp_path, servers={})
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            assert app.active_key is None
            app.add_server("First", "localhost", "8081")
            assert app.active_key == "first"

    @pytest.mark.asyncio
    async def test_add_unique_keys(self, tmp_path):
        app = make_app(tmp_path, servers={})
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            a = app.add_server("Box", "h1", "8081")
            b = app.add_server("Box", "h2", "8082")  # same name, diff endpoint
            assert a.key == "box"
            assert b.key == "box-2"                   # de-duplicated key

    @pytest.mark.asyncio
    async def test_update_server_rename_and_endpoint(self, tmp_path):
        app = make_app(tmp_path)
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.update_server("strata", "Renamed", "10.0.0.9", "9100")
            srv = app.config.server("strata")
            assert srv.key == "strata"                # key stable across rename
            assert srv.name == "Renamed"
            assert srv.url == "http://10.0.0.9:9100"  # endpoint changed
            reloaded = load_config(tmp_path / "config.toml")
            assert reloaded.servers["strata"].name == "Renamed"

    @pytest.mark.asyncio
    async def test_remove_server(self, tmp_path):
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            assert app.remove_server("alpha") is True
            assert "alpha" not in app.config.servers
            assert app.remove_server("nope") is False
            reloaded = load_config(tmp_path / "config.toml")
            assert set(reloaded.servers) == {"beta"}

    @pytest.mark.asyncio
    async def test_set_default_and_select(self, tmp_path):
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.set_default("beta")
            assert app.config.default_server == "beta"
            assert load_config(tmp_path / "config.toml").default_server == "beta"
            app.select_server("beta")
            assert app.active_key == "beta"
            app.select_server("missing")  # inert, no crash
            assert app.active_key == "beta"


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


class TestValidation:
    @pytest.mark.asyncio
    async def test_add_validation(self, tmp_path):
        app = make_app(tmp_path)  # strata at 127.0.0.1:8081
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            with pytest.raises(ValueError):
                app.add_server("", "host", "80")        # empty name
            with pytest.raises(ValueError):
                app.add_server("X", "not valid!", "80")  # bad host
            with pytest.raises(ValueError):
                app.add_server("X", "host", "99999")     # bad port
            with pytest.raises(ValueError):
                app.add_server("X", "host", "abc")       # non-numeric port
            with pytest.raises(ValueError, match="already uses"):
                app.add_server("Dup", "127.0.0.1", "8081")  # duplicate endpoint

    @pytest.mark.asyncio
    async def test_update_validation(self, tmp_path):
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            with pytest.raises(ValueError):
                app.update_server("alpha", "", "host", "80")  # empty name
            with pytest.raises(ValueError, match="already uses"):
                app.update_server("alpha", "A", "beta", "8082")  # collides with beta
            # a rename to its *own* current endpoint is fine
            app.update_server("alpha", "Alpha2", "alpha", "8081")
            assert app.config.server("alpha").name == "Alpha2"


# ---------------------------------------------------------------------------
# session isolation / history
# ---------------------------------------------------------------------------


class TestSessionIsolation:
    @pytest.mark.asyncio
    async def test_rename_keeps_history_endpoint_change_resets(self, tmp_path):
        app = make_app(tmp_path)
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            session = app.sessions.get("strata")
            session.observe(snap("strata"))
            assert len(session.request_history) > 0
            # rename (same endpoint) -> key + history preserved
            app.update_server("strata", "New Name", "127.0.0.1", "8081")
            assert app.config.server("strata").key == "strata"
            assert "strata" in app.sessions
            assert len(app.sessions.get("strata").request_history) > 0
            # endpoint change -> the session is reset (old metrics never mix
            # in); a fresh empty one replaces it immediately
            app.update_server("strata", "New Name", "10.9.8.7", "9000")
            assert app.config.server("strata").url == "http://10.9.8.7:9000"
            assert len(app.sessions.get("strata").request_history) == 0

    @pytest.mark.asyncio
    async def test_servers_are_isolated(self, tmp_path):
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            sa = app.sessions.get("alpha")
            sb = app.sessions.get("beta")
            assert sa is not sb
            sa.observe(snap("alpha"))
            assert len(sa.request_history) > 0
            assert len(sb.request_history) == 0   # beta never observed
            # removing alpha leaves beta's (empty) session untouched
            app.remove_server("alpha")
            assert "alpha" not in app.sessions
            assert "beta" in app.sessions

    @pytest.mark.asyncio
    async def test_remove_active_falls_back_to_neighbour(self, tmp_path):
        servers = {
            "a": ServerConfig("a", "A", "http://a:8081"),
            "b": ServerConfig("b", "B", "http://b:8082"),
            "c": ServerConfig("c", "C", "http://c:8083"),
        }
        app = make_app(tmp_path, servers=servers, default_server="b")
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            assert app.active_key == "b"
            app.remove_server("b")
            assert app.active_key in ("a", "c")
            assert app.active_key is not None

    @pytest.mark.asyncio
    async def test_remove_all_is_empty_state(self, tmp_path):
        app = make_app(tmp_path, servers={"a": ServerConfig("a", "A", "http://a:8081")})
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.remove_server("a")
            assert app.active_key is None
            state = app.monitor_state()
            assert state.server_key == ""
            assert state.conn == "offline"
            assert state.snapshot is None
            assert state.session is None
            assert state.server_rows == ()


# ---------------------------------------------------------------------------
# connection testing (mocked HTTP)
# ---------------------------------------------------------------------------


class TestConnectionTesting:
    @pytest.mark.asyncio
    async def test_outcomes_distinguished(self, tmp_path):
        good = FetchResult(snapshot=snap("s"))

        class Router:
            async def fetch(self, url, server="", full=False):
                if "good" in url:
                    return good
                if "slow" in url:
                    return FetchResult(error=FetchError("timeout", "timed out"))
                if "err" in url:
                    return FetchResult(error=FetchError("http_error", "HTTP 503"))
                if "bad" in url:
                    return FetchResult(error=FetchError("bad_payload", "not an object"))
                return FetchResult(error=FetchError("offline", "connection refused"))

            async def aclose(self):
                pass

        servers = {
            k: ServerConfig(k, k.title(), f"http://{k}:8081")
            for k in ("good", "slow", "err", "bad", "down")
        }
        app = make_app(tmp_path, servers=servers, fetcher=Router())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            assert (await app.test_connection("good")).ok
            assert (await app.test_connection("slow")).error.kind == "timeout"
            assert (await app.test_connection("err")).error.kind == "http_error"
            assert (await app.test_connection("bad")).error.kind == "bad_payload"
            assert (await app.test_connection("down")).error.kind == "offline"

    @pytest.mark.asyncio
    async def test_test_connection_unknown_server(self, tmp_path):
        app = make_app(tmp_path)
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            result = await app.test_connection("missing")
            assert not result.ok
            assert result.error.kind == "offline"


# ---------------------------------------------------------------------------
# config-change concurrency
# ---------------------------------------------------------------------------


class TestConcurrency:
    @pytest.mark.asyncio
    async def test_removed_server_result_not_applied(self, tmp_path):
        """A fetch in flight when its server is deleted must not resurrect
        the session or apply stale metrics."""
        started = asyncio.Event()
        release = asyncio.Event()

        class SlowFetcher:
            async def fetch(self, url, server="", full=False):
                started.set()
                await release.wait()
                return FetchResult(snapshot=snap(server))

            async def aclose(self):
                pass

        app = make_app(tmp_path, fetcher=SlowFetcher())
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await asyncio.wait_for(started.wait(), timeout=2)
            app.remove_server("strata")  # delete while the request is in flight
            release.set()
            await settle(pilot)
            assert "strata" not in app.sessions   # not resurrected
            assert app.active_key is None         # empty state

    @pytest.mark.asyncio
    async def test_endpoint_change_resets_session_and_poll_continues(self, tmp_path):
        """An endpoint edit resets the server's session (the old instance's
        metrics never mix in) and the poll loop carries on with the new URL."""
        urls_fetched: list[str] = []

        class TrackingFetcher:
            async def fetch(self, url, server="", full=False):
                urls_fetched.append(url)
                return FetchResult(snapshot=snap(server))

            async def aclose(self):
                pass

        app = make_app(tmp_path, fetcher=TrackingFetcher())
        async with app.run_test(size=(102, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            # the poll fetched the original url
            assert any("127.0.0.1:8081" in u for u in urls_fetched)
            app.update_server("strata", "Strata", "10.0.0.9", "9100")
            # the session was reset by the edit (old metrics gone, synchronously)
            assert len(app.sessions.get("strata").request_history) == 0
            await settle(pilot)
            # the poll loop now fetches the NEW url
            assert any("10.0.0.9:9100" in u for u in urls_fetched)


# ---------------------------------------------------------------------------
# persistence
# ---------------------------------------------------------------------------


class TestPersistence:
    @pytest.mark.asyncio
    async def test_changes_survive_reload(self, tmp_path):
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.add_server("Gamma", "gamma", "8083")
            app.set_default("beta")
            app.remove_server("alpha")
        path = tmp_path / "config.toml"
        reloaded = load_config(path)
        assert set(reloaded.servers) == {"beta", "gamma"}
        assert reloaded.default_server == "beta"

    @pytest.mark.asyncio
    async def test_corrupted_config_not_clobbered_by_app(self, tmp_path):
        """If the config file is corrupted, a CRUD change must not silently
        overwrite it — the save is refused (and surfaced), the file untouched,
        and (A-09) the in-memory change is rolled back with it: the app state
        never gets ahead of the file, and no success is announced. (This test
        previously asserted the opposite — the change *was* applied in memory
        despite the refused save — which is exactly the inconsistent state
        A-09 removes.)"""
        path = tmp_path / "config.toml"
        path.write_text("[monitor\nbroken")
        app = make_app(tmp_path)
        notes: list[str] = []
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.notify = lambda msg, **kw: notes.append(str(msg))
            app.add_server("X", "x", "8081")
            assert "x" not in app.config.servers    # rolled back (A-09)
            assert path.read_text().startswith("[monitor\nbroken")  # file untouched
            assert any("refusing to overwrite" in n for n in notes)
            assert not any("Added server" in n for n in notes)


# ---------------------------------------------------------------------------
# Servers screen (rendering + operations)
# ---------------------------------------------------------------------------


class TestServersScreen:
    @pytest.mark.asyncio
    async def test_renders_rows_with_markers(self, tmp_path):
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            table = app.screen.query_one("#srv-table", DataTable)
            assert table.row_count == 2
            text = "\n".join(
                app.screen._compositor.render_strips()[i].text
                for i in range(app.screen.query_one("#srv-table").region.y,
                               app.screen.query_one("#srv-table").region.y + 4)
            )
            assert "Alpha" in text and "Beta" in text
            assert "alpha:8081" in text and "beta:8082" in text
            # the active + default server carry their markers
            assert "●" in text  # active
            assert "★" in text  # default

    @pytest.mark.asyncio
    async def test_empty_state_message(self, tmp_path):
        app = make_app(tmp_path, servers={})
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            text = "\n".join(s.text for s in app.screen._compositor.render_strips())
            assert "No servers configured" in text

    @pytest.mark.asyncio
    async def test_add_via_keyboard_and_form(self, tmp_path):
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            await pilot.press("a")           # open the add form
            await settle(pilot)
            assert type(app.screen).__name__ == "ServerFormScreen"
            app.screen.query_one("#srv-name", Input).value = "Delta"
            app.screen.query_one("#srv-host", Input).value = "delta.local"
            app.screen.query_one("#srv-port", Input).value = "8084"
            await pilot.click("#srv-save")
            await settle(pilot)
            assert "delta" in app.config.servers
            assert app.config.server("delta").url == "http://delta.local:8084"

    @pytest.mark.asyncio
    async def test_form_validation_inline(self, tmp_path):
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            await pilot.press("a")
            await settle(pilot)
            app.screen.query_one("#srv-name", Input).value = ""
            app.screen.query_one("#srv-port", Input).value = "99999"
            await pilot.click("#srv-save")
            await settle(pilot)
            # still on the form (validation failed), nothing added
            assert type(app.screen).__name__ == "ServerFormScreen"
            assert set(app.config.servers) == {"alpha", "beta"}
            err = app.screen.query_one("#srv-error").render().plain
            assert err  # an inline error is shown

    @pytest.mark.asyncio
    async def test_delete_via_keyboard_with_confirmation(self, tmp_path):
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            await pilot.press("d")           # open the delete confirmation
            await settle(pilot)
            assert type(app.screen).__name__ == "ConfirmDeleteScreen"
            await pilot.click("#srv-confirm-yes")
            await settle(pilot)
            # the cursor row's server was removed
            assert app.screen.query_one("#srv-table").row_count == 1

    @pytest.mark.asyncio
    async def test_select_via_enter_switches_server(self, tmp_path):
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            table = app.screen.query_one("#srv-table", DataTable)
            table.move_cursor(row=1)         # second server
            await pilot.pause()
            await pilot.press("enter")       # RowSelected -> select
            await settle(pilot)
            assert app.active_key == "beta"

    @pytest.mark.asyncio
    async def test_operations_inert_on_other_views(self, tmp_path):
        """a/e/d/c/s only act while the Servers view is shown."""
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            # stay on overview; press the server keys
            await pilot.press("a")
            await pilot.press("d")
            await settle(pilot)
            assert type(app.screen).__name__ == "MonitorScreen"  # no modal opened
            assert set(app.config.servers) == {"alpha", "beta"}  # nothing changed

    @pytest.mark.asyncio
    @pytest.mark.parametrize("size", [(80, 35), (102, 50), (120, 60)])
    async def test_renders_at_all_sizes(self, tmp_path, size):
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=size) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            strips = app.screen._compositor.render_strips()
            assert len(strips) == size[1]
            text = "\n".join(s.text for s in strips)
            assert "SERVERS" in text
            assert "Alpha" in text and "Beta" in text

    @pytest.mark.asyncio
    async def test_renders_both_themes(self, tmp_path):
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            assert "SERVERS" in "\n".join(
                s.text for s in app.screen._compositor.render_strips())
            await pilot.press("t")
            await settle(pilot)
            assert str(app.theme) == "catppuccin-macchiato"
            assert "SERVERS" in "\n".join(
                s.text for s in app.screen._compositor.render_strips())

    # -- toolbar: shortcut labels, one-row fit, selection contrast ----------

    TOOLBAR_LABELS = {
        "srv-add": "[a] Add",
        "srv-edit": "[e] Edit",
        "srv-delete": "[d] Delete",
        "srv-test": "[c] Test",
        "srv-default": "[s] Set default",
        "srv-select": "[Enter] Select",
    }

    @pytest.mark.asyncio
    async def test_toolbar_labels_carry_the_shortcuts(self, tmp_path):
        """Each button's label carries the key that triggers it — as
        non-markup Content, so the literal ``[a]`` survives parsing — and the
        old standalone hint line is gone (the labels are self-documenting)."""
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            for bid, label in self.TOOLBAR_LABELS.items():
                btn = app.screen.query_one(f"#{bid}", Button)
                assert btn.label.plain == label
                assert btn.styles.display == "block"
            assert not app.screen.query("#srv-hint")  # redundant hint removed
            rendered = "\n".join(
                s.text for s in app.screen._compositor.render_strips())
            assert "keys a e d c s" not in rendered
            for label in self.TOOLBAR_LABELS.values():
                assert label in rendered, label  # really rendered, markup intact

    @pytest.mark.asyncio
    @pytest.mark.parametrize("size", [(80, 35), (102, 50), (120, 60)])
    async def test_all_six_buttons_on_one_row(self, tmp_path, size):
        """All six buttons fit on a single row at every verified size — 102
        is the priority width, 80 the tightest (the inter-button gap gives
        way there rather than clipping the last button)."""
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=size) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            toolbar = app.screen.query_one("#srv-toolbar")
            buttons = list(app.screen.query("#srv-toolbar Button"))
            assert len(buttons) == 6
            # one row: same y for all, toolbar exactly one button tall
            assert len({b.region.y for b in buttons}) == 1
            assert toolbar.region.height == buttons[0].region.height == 3
            # none clipped by the toolbar/panel edge
            right = toolbar.region.x + toolbar.region.width
            for b in buttons:
                assert b.region.x + b.region.width <= right, (b.id, b.region, right)
            # and every label is fully present in the actual render
            rendered = "\n".join(
                s.text for s in app.screen._compositor.render_strips())
            for label in self.TOOLBAR_LABELS.values():
                assert label in rendered, (size, label)

    @pytest.mark.asyncio
    async def test_cursor_row_highlight_both_themes(self, tmp_path):
        """The selected row uses the $surface1 fill + $text bold pairing (the
        requests table's) in both themes — not Textual's default
        $block-cursor-background ($primary = mauve), whose light fill with
        light text fails contrast."""
        expected = {
            "catppuccin-mocha": ("#45475a", "#cdd6f4"),     # surface1 / text
            "catppuccin-macchiato": ("#494d64", "#cad3f5"),
        }
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            table = app.screen.query_one("#srv-table", DataTable)
            for theme, (bg, fg) in expected.items():
                app.theme = theme
                await settle(pilot)
                styles = table.get_component_styles("datatable--cursor")
                assert styles.background is not None
                assert styles.background.hex.lower() == bg, theme
                assert styles.color is not None
                assert styles.color.hex.lower() == fg, theme
                assert styles.text_style.bold, theme


# ---------------------------------------------------------------------------
# dialog button navigation (arrow keys, safe default focus)
# ---------------------------------------------------------------------------


class TestDialogButtonNavigation:
    """Left/right arrows hop focus between a dialog's buttons while a button
    is focused; text fields keep their normal cursor movement; the delete
    dialog defaults to Cancel so a stray Enter cannot delete a server."""

    @pytest.mark.asyncio
    async def test_delete_dialog_defaults_to_cancel(self, tmp_path):
        """The safer choice (Cancel) has focus when the dialog opens, and
        Enter on it dismisses *without* deleting."""
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            await pilot.press("d")
            await settle(pilot)
            assert type(app.screen).__name__ == "ConfirmDeleteScreen"
            cancel = app.screen.query_one("#srv-confirm-no")
            assert app.focused is cancel, "Cancel must be the default focus"
            await pilot.press("enter")
            await settle(pilot)
            assert type(app.screen).__name__ == "MonitorScreen"
            assert set(app.config.servers) == {"alpha", "beta"}  # nothing deleted

    @pytest.mark.asyncio
    async def test_delete_dialog_arrows_switch_buttons(self, tmp_path):
        """Right/left move focus between Cancel and Delete (wrapping, like
        Tab); Tab and Shift+Tab keep cycling too."""
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            await pilot.press("d")
            await settle(pilot)
            yes = app.screen.query_one("#srv-confirm-yes")   # Delete
            no = app.screen.query_one("#srv-confirm-no")     # Cancel
            assert app.focused is no
            await pilot.press("right")
            await pilot.pause()
            await pilot.pause()
            assert app.focused is yes, "right: Cancel -> Delete"
            await pilot.press("left")
            await pilot.pause()
            await pilot.pause()
            assert app.focused is no, "left: Delete -> Cancel (wrap)"
            await pilot.press("tab")
            await pilot.pause()
            await pilot.pause()
            assert app.focused is yes, "Tab still cycles"
            await pilot.press("shift+tab")
            await pilot.pause()
            await pilot.pause()
            assert app.focused is no, "Shift+Tab still cycles"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("open_key", ["a", "e"])  # Add and Edit forms
    async def test_form_arrows_switch_buttons_when_focused(self, tmp_path, open_key):
        """In both the Add and the Edit form, arrows hop between Save and
        Cancel once a button has focus; the form still opens with the Name
        field focused."""
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            await pilot.press(open_key)
            await settle(pilot)
            assert type(app.screen).__name__ == "ServerFormScreen"
            name = app.screen.query_one("#srv-name", Input)
            assert app.focused is name, "form opens with the Name field"
            save = app.screen.query_one("#srv-save")
            cancel = app.screen.query_one("#srv-cancel")
            save.focus()
            await pilot.pause()
            await pilot.press("right")
            await pilot.pause()
            await pilot.pause()
            assert app.focused is cancel, "right: Save -> Cancel"
            await pilot.press("left")
            await pilot.pause()
            await pilot.pause()
            assert app.focused is save, "left: Cancel -> Save (wrap)"

    @pytest.mark.asyncio
    async def test_arrows_in_inputs_still_move_the_cursor(self, tmp_path):
        """Regression guard: the screen-level arrow bindings must not steal
        keys from a focused Input — typing and cursor movement stay normal
        and focus never jumps to a button."""
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            await pilot.press("a")
            await settle(pilot)
            name = app.screen.query_one("#srv-name", Input)
            assert app.focused is name
            for ch in "MyServer":
                await pilot.press(ch)
            await pilot.pause()
            await pilot.pause()
            assert name.value == "MyServer"
            assert name.cursor_position == 8
            await pilot.press("left")
            await pilot.pause()
            await pilot.pause()
            assert name.cursor_position == 7, "left moves the text cursor"
            assert app.focused is name, "focus stays in the Input"
            await pilot.press("right")
            await pilot.pause()
            await pilot.pause()
            assert name.cursor_position == 8, "right moves the text cursor"
            assert app.focused is name
            # a second field behaves the same (arrows never reach a button)
            host = app.screen.query_one("#srv-host", Input)
            host.focus()
            await pilot.pause()
            await pilot.press("left")
            await pilot.pause()
            await pilot.pause()
            assert app.focused is host

    @pytest.mark.asyncio
    async def test_dialogs_still_dismiss_via_escape_and_mouse(self, tmp_path):
        """Escape and the mouse keep their old behaviour on both dialogs."""
        app = make_app(tmp_path, servers=two_servers())
        async with app.run_test(size=(102, 50)) as pilot:
            await settle(pilot)
            app.screen.show_view("servers")
            await settle(pilot)
            # form: Escape cancels, nothing is added
            await pilot.press("a")
            await settle(pilot)
            await pilot.press("escape")
            await settle(pilot)
            assert type(app.screen).__name__ == "MonitorScreen"
            assert set(app.config.servers) == {"alpha", "beta"}
            # delete dialog: mouse Cancel dismisses without deleting
            await pilot.press("d")
            await settle(pilot)
            await pilot.click("#srv-confirm-no")
            await settle(pilot)
            assert type(app.screen).__name__ == "MonitorScreen"
            assert set(app.config.servers) == {"alpha", "beta"}
            # and Enter on the focused Delete button still deletes
            await pilot.press("d")
            await settle(pilot)
            await pilot.press("right")  # Cancel -> Delete
            await pilot.pause()
            await pilot.pause()
            await pilot.press("enter")
            await settle(pilot)
            assert set(app.config.servers) == {"beta"}