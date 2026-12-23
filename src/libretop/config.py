"""User configuration loaded from (and saved to) TOML.

Search order for the config file:
1. ``$LIBRETOP_CONFIG``
2. ``./config.toml`` (current working directory)
3. the directory containing this package's project root (``config.toml`` next to the source)
4. ``$XDG_CONFIG_HOME/libretop/config.toml`` (default ``~/.config/...``)

Anything missing falls back to the defaults below, so an empty or absent file
still produces a working configuration. A *clean* installation therefore starts
with an **empty server list** — the monitor is not tied to any particular
server; servers are added (and edited) from the Servers screen, where the two
classic examples (Strata :8081, XeStrata :8082) are offered as editable
defaults.

Saving (from the Servers screen) writes back to the file the configuration was
loaded from, or to the XDG path when none was found. Writes are **atomic**
(temporary file + ``os.replace``) and **refuse to overwrite a file that cannot
be parsed**, so a corrupted configuration is never silently destroyed — the
error is surfaced to the user instead.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG_TOML = """\
[monitor]
refresh_interval = 1.0
theme = "catppuccin-mocha"
default_server = "strata"
history_samples = 300
request_timeout = 2.0
# Stable peak-hold chart scale maxima (tok/s). The axis only grows to fit the
# data (to a readable value) and resets on server restart / model change /
# manual reset (key "S"). Raise these if your server regularly exceeds them.
decode_scale_max = 200
prefill_scale_max = 3000

[servers.strata]
name = "Strata"
url = "http://127.0.0.1:8081"

[servers.xestrata]
name = "XeStrata"
url = "http://127.0.0.1:8082"
"""

#: supported URL schemes (the fetcher speaks plain HTTP(S) GET /metrics)
SCHEMES = ("http", "https")

#: DNS label: letters/digits/hyphens, not leading/trailing hyphen
_DNS_LABEL = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?$")


class ConfigError(Exception):
    """A configuration file is missing-required data or cannot be parsed.

    Raised for malformed TOML, invalid server entries and invalid endpoints —
    always with a message that names the offending piece, so the user can fix
    the file. Never raised for a *missing* file (that is a clean install).
    """


@dataclass
class ServerConfig:
    """One monitored server.

    ``key`` is the stable internal identifier: it never changes when the
    server is renamed or reordered (so per-server history survives a rename),
    and it is independent of the list position. ``url`` is the only endpoint
    the monitor ever contacts (``GET <url>/metrics``).
    """

    key: str
    name: str
    url: str

    @property
    def scheme(self) -> str:
        return parse_url(self.url)[0]

    @property
    def host(self) -> str:
        return parse_url(self.url)[1]

    @property
    def port(self) -> int:
        return parse_url(self.url)[2]

    @property
    def endpoint(self) -> str:
        """Normalized ``scheme://host:port`` used for duplicate detection."""
        return normalize_endpoint(self.url)


@dataclass
class MonitorConfig:
    refresh_interval: float = 1.0
    theme: str = "catppuccin-mocha"
    default_server: str = "strata"
    history_samples: int = 300
    request_timeout: float = 2.0
    decode_scale_max: float = 200.0
    prefill_scale_max: float = 3000.0
    servers: dict[str, ServerConfig] = field(default_factory=dict)

    @property
    def server_list(self) -> list[ServerConfig]:
        """Servers in config-file order (dicts keep insertion order)."""
        return list(self.servers.values())

    def server(self, key: str) -> ServerConfig | None:
        return self.servers.get(key)


# ---------------------------------------------------------------------------
# URL / endpoint helpers (shared by loading, validation and the Servers form)
# ---------------------------------------------------------------------------


def parse_url(url: str) -> tuple[str, str, int]:
    """Split ``scheme://host[:port]`` into its parts.

    Host is returned *without* brackets for IPv6 (``[::1]`` -> ``::1``).
    Missing port falls back to the scheme default (80 / 443). Raises
    :class:`ConfigError` for anything that is not a valid http(s) endpoint.
    """
    text = (url or "").strip()
    scheme = "http"
    if "://" in text:
        scheme, _, text = text.partition("://")
        scheme = scheme.lower()
    if scheme not in SCHEMES:
        raise ConfigError(f"unsupported URL scheme {scheme!r} (use http or https)")
    text = text.rstrip("/")
    # strip any path component — only the endpoint matters
    text = text.split("/", 1)[0]
    host = text
    port = 443 if scheme == "https" else 80
    if host.startswith("["):  # bracketed IPv6, optionally with :port
        end = host.find("]")
        if end == -1:
            raise ConfigError(f"invalid IPv6 address in URL {url!r}")
        inner = host[1:end]
        rest = host[end + 1:]  # computed from the *original* string
        host = inner
        if rest.startswith(":"):
            port = _parse_port(rest[1:], url)
        elif rest:
            raise ConfigError(f"unexpected text after IPv6 address in URL {url!r}")
    elif host.count(":") == 1:  # host:port (IPv4/DNS/hostname)
        host, _, port_text = host.partition(":")
        port = _parse_port(port_text, url)
    elif host.count(":") > 1:
        raise ConfigError(f"invalid IPv6 address in URL {url!r} (use [brackets])")
    try:
        validate_host(host)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    return scheme, host.lower(), port


def _parse_port(text: str, url: str) -> int:
    try:
        port = int(text)
    except ValueError:
        raise ConfigError(f"invalid port in URL {url!r}") from None
    if not 1 <= port <= 65535:
        raise ConfigError(f"port out of range 1-65535 in URL {url!r}")
    return port


def build_url(scheme: str, host: str, port: int) -> str:
    """Compose a normalized endpoint URL (IPv6 hosts get brackets)."""
    scheme = (scheme or "http").lower()
    if scheme not in SCHEMES:
        raise ValueError(f"unsupported scheme {scheme!r}")
    host = host.strip()
    if not 1 <= int(port) <= 65535:
        raise ValueError("port out of range 1-65535")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    hostpart = f"[{host}]" if ip is not None and ip.version == 6 else host.lower()
    return f"{scheme}://{hostpart}:{int(port)}"


def normalize_endpoint(url: str) -> str:
    """Canonical ``scheme://host:port`` for duplicate detection (parse_url
    fills the scheme's default port, so ``http://x`` and ``http://x:80``
    normalize identically)."""
    scheme, host, port = parse_url(url)
    return f"{scheme}://{host}:{port}"


def split_scheme(host_field: str) -> tuple[str, str]:
    """Split an optional ``http://`` / ``https://`` prefix from a host field.

    Returns ``(scheme, rest)``; the default scheme is ``http``. Shared by the
    add/edit form and the app's server validation so both agree on parsing.
    """
    raw = (host_field or "").strip()
    if "://" in raw:
        scheme, _, rest = raw.partition("://")
        return scheme.lower(), rest
    return "http", raw


def validate_host(host: str) -> str:
    """Validate a host: ``localhost``, IPv4, IPv6 (bare or bracketed) or DNS.

    Returns the bare host (IPv6 without brackets). Raises ``ValueError`` with
    a human-readable message otherwise. An ``http://`` / ``https://`` prefix
    is accepted and stripped (HTTPS stays supported).
    """
    text = (host or "").strip()
    if not text:
        raise ValueError("host is empty")
    # optional scheme prefix (HTTPS support)
    if "://" in text:
        scheme, _, text = text.partition("://")
        if scheme.lower() not in SCHEMES:
            raise ValueError(f"unsupported scheme {scheme!r} (use http or https)")
    text = text.rstrip("/")
    # bracketed IPv6 (optionally with :port)
    if text.startswith("["):
        end = text.find("]")
        if end == -1:
            raise ValueError(f"unterminated IPv6 address in {host!r}")
        inner = text[1:end]
        try:
            ipaddress.IPv6Address(inner)
        except ValueError:
            raise ValueError(f"invalid IPv6 address {inner!r}") from None
        rest = text[end + 1:]
        if rest and not rest.startswith(":"):
            raise ValueError(f"unexpected text after IPv6 address: {rest!r}")
        return inner
    # bare IP address (IPv4 or IPv6) — checked before any host:port split,
    # otherwise "::1" would be mistaken for an empty host with a port
    try:
        ipaddress.ip_address(text)
        return text
    except ValueError:
        pass
    if text.lower() == "localhost":
        return "localhost"
    # host:port — validate the host part only
    if ":" in text:
        text = text.partition(":")[0]
        try:
            ipaddress.ip_address(text)
            return text
        except ValueError:
            pass
    # DNS name (single label or dotted)
    if len(text) > 253:
        raise ValueError("host name too long (max 253 characters)")
    for label in text.split("."):
        if not label or not _DNS_LABEL.match(label):
            raise ValueError(f"invalid host name {host!r}")
    return text.lower()


def validate_port(port: object) -> int:
    """Validate a port value (int or numeric string) in 1-65535."""
    try:
        value = int(str(port).strip())
    except (TypeError, ValueError):
        raise ValueError("port must be a number") from None
    if not 1 <= value <= 65535:
        raise ValueError("port must be between 1 and 65535")
    return value


# ---------------------------------------------------------------------------
# file locations
# ---------------------------------------------------------------------------


def config_dir() -> Path:
    """The XDG user configuration directory for LibreTop."""
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    root = Path(base) if base else Path.home() / ".config"
    return root / "libretop"


def default_config_path() -> Path:
    """Where a new configuration is written when none was found."""
    return config_dir() / "config.toml"


def _project_root() -> Path:
    # src/libretop/config.py -> project root two levels up
    return Path(__file__).resolve().parents[2]


def config_candidates() -> list[Path]:
    candidates: list[Path] = []
    env = os.environ.get("LIBRETOP_CONFIG")
    if env:
        candidates.append(Path(env))
    candidates.append(Path.cwd() / "config.toml")
    candidates.append(_project_root() / "config.toml")
    candidates.append(default_config_path())
    return candidates


def find_config_file() -> Path | None:
    for candidate in config_candidates():
        if candidate.is_file():
            return candidate
    return None


# ---------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------


def _coerce_float(value: object, default: float, minimum: float) -> float:
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(minimum, result)


def _coerce_int(value: object, default: int, minimum: int) -> int:
    try:
        result = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(minimum, result)


def load_config(path: Path | None = None) -> MonitorConfig:
    """Load configuration; never raises for a *missing* file (clean install
    -> empty server list), but raises :class:`ConfigError` for a malformed or
    invalid file — a user error worth reporting, never silently ignored."""
    cfg = MonitorConfig()
    path = path if path is not None else find_config_file()
    data: dict = {}
    # a missing file is a clean install (empty server list), never an error;
    # only a file that *exists* but cannot be parsed is reported
    if path is not None and path.is_file():
        try:
            with open(path, "rb") as fh:
                data = tomllib.load(fh)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(
                f"config file {path} is not valid TOML: {exc}. "
                "Fix or remove the file — the monitor will not overwrite it."
            ) from exc
        except OSError as exc:
            raise ConfigError(f"cannot read config file {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ConfigError(f"config file {path} must contain a TOML table")

    monitor = data.get("monitor") or {}
    if not isinstance(monitor, dict):
        raise ConfigError(f"config file {path}: [monitor] must be a table")
    cfg.refresh_interval = _coerce_float(monitor.get("refresh_interval"), 1.0, 0.2)
    cfg.request_timeout = _coerce_float(monitor.get("request_timeout"), 2.0, 0.5)
    cfg.history_samples = _coerce_int(monitor.get("history_samples"), 300, 10)
    cfg.decode_scale_max = _coerce_float(monitor.get("decode_scale_max"), 200.0, 1.0)
    cfg.prefill_scale_max = _coerce_float(monitor.get("prefill_scale_max"), 3000.0, 1.0)
    theme = monitor.get("theme")
    if isinstance(theme, str) and theme.strip():
        cfg.theme = theme.strip()
    default_server = monitor.get("default_server")
    if isinstance(default_server, str) and default_server.strip():
        cfg.default_server = default_server.strip()

    servers = data.get("servers") or {}
    if not isinstance(servers, dict):
        raise ConfigError(f"config file {path}: [servers] must be a table")
    for key, raw in servers.items():
        if not isinstance(raw, dict):
            raise ConfigError(
                f"config file {path}: server {key!r} must be a table with a url"
            )
        url = raw.get("url")
        if not isinstance(url, str) or not url.strip():
            raise ConfigError(
                f"config file {path}: server {key!r} is missing a url"
            )
        try:
            normalized = build_url(*parse_url(url))
        except ConfigError as exc:
            raise ConfigError(f"config file {path}: server {key!r}: {exc}") from exc
        name = raw.get("name")
        cfg.servers[str(key)] = ServerConfig(
            key=str(key),
            name=name.strip() if isinstance(name, str) and name.strip() else str(key),
            url=normalized,
        )

    # A clean install may legitimately have no servers at all. When servers
    # exist but the configured default does not, fall back to the first one.
    if cfg.servers and cfg.default_server not in cfg.servers:
        cfg.default_server = next(iter(cfg.servers))
    return cfg


# ---------------------------------------------------------------------------
# saving
# ---------------------------------------------------------------------------


def _toml_str(value: str) -> str:
    """Quote a string as a TOML basic string (json escaping is compatible)."""
    return json.dumps(value, ensure_ascii=False)


def serialize_config(cfg: MonitorConfig) -> str:
    """Render the configuration as TOML (comments included, servers last)."""
    lines = [
        "[monitor]",
        "# Poll interval in seconds (0.2 minimum).",
        f"refresh_interval = {cfg.refresh_interval}",
        "# Starting theme; `t` cycles through all eight: catppuccin-mocha",
        "# (default), catppuccin-macchiato, dracula, tokyo-night, nord,",
        "# gruvbox-dark, one-dark, github-dark.",
        f"theme = {_toml_str(cfg.theme)}",
        "# Which [servers.*] entry to show on startup.",
        f"default_server = {_toml_str(cfg.default_server)}",
        "# Capacity of the in-memory speed history ring buffers per server.",
        f"history_samples = {cfg.history_samples}",
        "# HTTP timeout for /metrics requests, in seconds.",
        f"request_timeout = {cfg.request_timeout}",
        "# Stable peak-hold chart scale maxima (tok/s) for the decode / prefill",
        "# charts. The axis maximum only grows to fit the data and resets on",
        '# server restart, model change, or manually with the "S" key.',
        f"decode_scale_max = {cfg.decode_scale_max}",
        f"prefill_scale_max = {cfg.prefill_scale_max}",
    ]
    for srv in cfg.server_list:
        lines.append("")
        lines.append(f"[servers.{srv.key}]")
        lines.append(f"name = {_toml_str(srv.name)}")
        lines.append(f"url = {_toml_str(srv.url)}")
    return "\n".join(lines) + "\n"


def save_config(cfg: MonitorConfig, path: Path) -> None:
    """Atomically write the configuration to ``path``.

    Refuses to overwrite an existing file that cannot be parsed (a corrupted
    configuration must be fixed by the user, never silently replaced). The
    write itself is atomic: a temporary file in the same directory is
    ``os.replace``d over the target, so a crash can never leave a half-written
    config behind.
    """
    if path.exists():
        try:
            with open(path, "rb") as fh:
                tomllib.load(fh)
        except (tomllib.TOMLDecodeError, OSError) as exc:
            raise ConfigError(
                f"refusing to overwrite {path}: the existing config file cannot be "
                f"parsed ({exc}). Fix or remove it first."
            ) from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(serialize_config(cfg), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_default_config(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")