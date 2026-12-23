"""Shared monitor state passed from the app to the screens."""

from __future__ import annotations

from dataclasses import dataclass

from .history import ServerSession
from .models import MetricsSnapshot


@dataclass
class ServerRowInfo:
    """One row of the Servers screen: a configured server plus its live
    status. Built by the app from the config + the per-server sessions, so
    the screen never reaches into app internals."""

    key: str
    name: str
    url: str
    host: str
    port: str
    active: bool          # currently watched (the polled server)
    is_default: bool      # watched on startup
    conn: str             # "live" | "offline" | "error" | "connecting" | "none"
    model: str = ""       # last known model, "" when unknown


@dataclass
class MonitorState:
    """Everything the screens need to render one update."""

    server_key: str
    server_name: str
    url: str
    conn: str  # "connecting" | "live" | "offline" | "error"
    error_message: str | None = None
    snapshot: MetricsSnapshot | None = None
    frozen: bool = False
    stale_s: float | None = None  # seconds since last successful fetch
    session: ServerSession | None = None
    theme_short: str = ""
    server_rows: tuple[ServerRowInfo, ...] = ()  # Servers screen rows

    @property
    def live(self) -> bool:
        return self.conn == "live" and self.snapshot is not None

    def inference_state(self) -> str:
        """Human inference state, independent of the connection state."""
        if self.snapshot is None:
            return "—"
        state = self.snapshot.live.state
        if state == "idle":
            return "Idle"
        if state == "reading":
            return "Reading"
        if state == "generating":
            return "Generating"
        if state == "unloaded":
            return "Unloaded"
        return state or "—"

    def port(self) -> str:
        url = self.url
        # strip scheme
        rest = url.split("://", 1)[-1]
        host_port = rest.split("/", 1)[0]
        if ":" in host_port:
            return host_port.rsplit(":", 1)[-1]
        return ""