"""Server configuration management tests.

Covers the URL/endpoint helpers, host/port validation, TOML load/save
(including atomic writes and the refuse-to-clobber-corrupted rule), the XDG
config location, migration of an existing config, and the empty-server-list
state a clean install starts in.

Pure unit tests — no app, no network.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from libretop import config as cfg
from libretop.config import (
    ConfigError,
    MonitorConfig,
    ServerConfig,
    build_url,
    normalize_endpoint,
    parse_url,
    save_config,
    validate_host,
    validate_port,
)


# ---------------------------------------------------------------------------
# URL parsing / building / normalisation
# ---------------------------------------------------------------------------


class TestUrlHelpers:
    @pytest.mark.parametrize(
        "url, expected",
        [
            ("http://127.0.0.1:8081", ("http", "127.0.0.1", 8081)),
            ("http://localhost:8082", ("http", "localhost", 8082)),
            ("https://example.com", ("https", "example.com", 443)),
            ("http://example.com", ("http", "example.com", 80)),
            ("http://[::1]:8082", ("http", "::1", 8082)),
            ("http://[::1]", ("http", "::1", 80)),
            ("https://[fe80::1]:8443/x", ("https", "fe80::1", 8443)),
            ("HTTP://Example.COM:8081", ("http", "example.com", 8081)),
            ("http://127.0.0.1:8081/", ("http", "127.0.0.1", 8081)),
        ],
    )
    def test_parse_url(self, url, expected):
        assert parse_url(url) == expected

    @pytest.mark.parametrize(
        "bad",
        ["ftp://x:80", "http://x:99999", "http://x:0", "http://[::1",
         "http://x:abc", "http://x:-1", ""],
    )
    def test_parse_url_rejects_bad(self, bad):
        with pytest.raises(ConfigError):
            parse_url(bad)

    def test_build_url_ipv6_brackets(self):
        assert build_url("http", "::1", 8082) == "http://[::1]:8082"
        assert build_url("https", "example.com", 443) == "https://example.com:443"

    def test_build_url_rejects_bad(self):
        with pytest.raises(ValueError):
            build_url("http", "x", 0)
        with pytest.raises(ValueError):
            build_url("http", "x", 70000)
        with pytest.raises(ValueError):
            build_url("ftp", "x", 80)

    def test_normalize_endpoint_equivalence(self):
        # default port elided == explicit; host case-insensitive
        assert normalize_endpoint("http://X:80") == normalize_endpoint("http://x")
        assert normalize_endpoint("http://x:8081") == "http://x:8081"
        assert normalize_endpoint("https://y") == "https://y:443"


# ---------------------------------------------------------------------------
# host / port validation
# ---------------------------------------------------------------------------


class TestValidation:
    @pytest.mark.parametrize(
        "host",
        ["localhost", "127.0.0.1", "10.0.0.5", "::1", "[::1]", "example.com",
         "ex-ample.sub.co", "myhost", "http://foo.bar", "https://baz:443"],
    )
    def test_valid_hosts(self, host):
        assert isinstance(validate_host(host), str)

    @pytest.mark.parametrize(
        "bad", ["", "   ", "not valid!", "-lead", "trail-", "a..b", "http://",
                "[:::", "x y", "foo_bar.com"]
    )
    def test_invalid_hosts(self, bad):
        with pytest.raises(ValueError):
            validate_host(bad)

    def test_host_ipv6_unbracketed(self):
        assert validate_host("::1") == "::1"
        assert validate_host("[::1]") == "::1"

    @pytest.mark.parametrize("port, ok", [("8081", True), (443, True), ("1", True),
                                          ("65535", True), ("0", False),
                                          ("65536", False), ("abc", False), ("", False)])
    def test_port(self, port, ok):
        if ok:
            assert 1 <= validate_port(port) <= 65535
        else:
            with pytest.raises(ValueError):
                validate_port(port)

    def test_split_scheme(self):
        assert cfg.split_scheme("https://foo") == ("https", "foo")
        assert cfg.split_scheme("foo") == ("http", "foo")
        assert cfg.split_scheme("http://foo:80") == ("http", "foo:80")


# ---------------------------------------------------------------------------
# load / save / corruption / XDG / migration
# ---------------------------------------------------------------------------


class TestLoadSave:
    def test_missing_file_is_empty_not_error(self, tmp_path):
        c = cfg.load_config(tmp_path / "nope.toml")
        assert c.servers == {}  # clean install: empty list, no forced default
        assert c.default_server == "strata"  # unchanged, but no servers to match

    def test_round_trip(self, tmp_path):
        p = tmp_path / "config.toml"
        conf = MonitorConfig(
            refresh_interval=2.5,
            theme="catppuccin-macchiato",
            default_server="b",
            servers={
                "a": ServerConfig("a", "Alpha", "http://127.0.0.1:8081"),
                "b": ServerConfig("b", "Bravo", "http://[::1]:8082"),
            },
        )
        save_config(conf, p)
        back = cfg.load_config(p)
        assert back.refresh_interval == 2.5
        assert back.theme == "catppuccin-macchiato"
        assert back.default_server == "b"
        assert set(back.servers) == {"a", "b"}
        assert back.servers["b"].url == "http://[::1]:8082"

    def test_corrupted_file_raises_on_load(self, tmp_path):
        p = tmp_path / "config.toml"
        p.write_text("[monitor\nbroken = = x")
        with pytest.raises(ConfigError, match="not valid TOML"):
            cfg.load_config(p)

    def test_corrupted_file_is_never_overwritten(self, tmp_path):
        p = tmp_path / "config.toml"
        p.write_text("[monitor\nbroken")
        conf = MonitorConfig(servers={"a": ServerConfig("a", "A", "http://x:1")})
        with pytest.raises(ConfigError, match="refusing to overwrite"):
            save_config(conf, p)
        # the corrupted content is untouched
        assert p.read_text().startswith("[monitor\nbroken")

    def test_invalid_server_entry_raises(self, tmp_path):
        p = tmp_path / "config.toml"
        p.write_text('[servers.a]\nname = "no url"\n')
        with pytest.raises(ConfigError, match="missing a url"):
            cfg.load_config(p)

    def test_invalid_url_in_entry_raises(self, tmp_path):
        p = tmp_path / "config.toml"
        p.write_text('[servers.a]\nurl = "ftp://x:80"\n')
        with pytest.raises(ConfigError):
            cfg.load_config(p)

    def test_default_server_falls_back_to_first(self, tmp_path):
        p = tmp_path / "config.toml"
        p.write_text(
            '[monitor]\ndefault_server = "missing"\n'
            '[servers.a]\nurl = "http://a:1"\n'
        )
        c = cfg.load_config(p)
        assert c.default_server == "a"

    def test_empty_servers_table_is_allowed(self, tmp_path):
        p = tmp_path / "config.toml"
        p.write_text("[monitor]\nrefresh_interval = 1.0\n")
        c = cfg.load_config(p)
        assert c.servers == {}

    def test_save_is_atomic_no_tmp_left(self, tmp_path):
        p = tmp_path / "config.toml"
        save_config(MonitorConfig(servers={}), p)
        assert p.exists()
        assert not (tmp_path / "config.toml.tmp").exists()
        # written content parses
        assert isinstance(tomllib.loads(p.read_text()), dict)


class TestXdgLocation:
    def test_config_dir_respects_xdg(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        assert cfg.config_dir() == tmp_path / "libretop"
        assert cfg.default_config_path() == tmp_path / "libretop" / "config.toml"

    def test_config_dir_default_home(self, tmp_path, monkeypatch):
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        assert cfg.config_dir() == tmp_path / ".config" / "libretop"


class TestMigration:
    def test_existing_two_server_config_migrates(self, tmp_path):
        """The current on-disk config (Strata :8081 + XeStrata :8082) loads
        unchanged — both servers survive the move to server management."""
        p = tmp_path / "config.toml"
        p.write_text(
            '[monitor]\nrefresh_interval = 1.0\ndefault_server = "strata"\n'
            '[servers.strata]\nname = "Strata"\nurl = "http://127.0.0.1:8081"\n'
            '[servers.xestrata]\nname = "XeStrata"\nurl = "http://127.0.0.1:8082"\n'
        )
        c = cfg.load_config(p)
        assert set(c.servers) == {"strata", "xestrata"}
        assert c.servers["strata"].url == "http://127.0.0.1:8081"
        assert c.servers["xestrata"].url == "http://127.0.0.1:8082"
        assert c.default_server == "strata"
        # and it re-saves cleanly (migration is lossless for the endpoints)
        save_config(c, p)
        again = cfg.load_config(p)
        assert {k: v.url for k, v in again.servers.items()} == {
            "strata": "http://127.0.0.1:8081",
            "xestrata": "http://127.0.0.1:8082",
        }

    def test_clean_install_has_no_servers(self, tmp_path):
        """A clean install is not tied to the two example servers."""
        c = cfg.load_config(tmp_path / "absent.toml")
        assert c.servers == {}