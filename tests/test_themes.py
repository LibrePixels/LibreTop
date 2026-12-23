"""Theme tests (B-04) — the eight dark themes.

Covers: registry completeness, palette structure (all 25 CSS-variable slots,
valid hex), semantic-colour resolution from each theme's *own* palette, the
success/warning/error role mapping, WCAG readability of text / headings /
selected rows / status colours on the backgrounds they actually render on,
the ``t`` cycle through all eight themes, config persistence of a theme name
and a six-screen smoke test per theme.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from libretop import themes as T
from libretop.app import THEME_CYCLE, THEME_SHORT, StrataMonitor
from libretop.client import FetchResult
from libretop.config import MonitorConfig, ServerConfig, load_config, save_config
from libretop.models import parse_metrics

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "strata_metrics.json").read_text())

ALL_THEMES = [
    "catppuccin-mocha",
    "catppuccin-macchiato",
    "dracula",
    "tokyo-night",
    "nord",
    "gruvbox-dark",
    "one-dark",
    "github-dark",
]

#: The 25 CSS-variable slots every theme must define — the Catppuccin-
#: structured palette the stylesheet and the widgets reference.
SLOTS = (
    "base", "mantle", "crust",
    "surface0", "surface1", "surface2",
    "overlay0", "overlay1", "subtext0", "subtext1", "text",
    "lavender", "mauve", "blue", "sapphire", "sky", "teal",
    "green", "yellow", "peach", "maroon", "red", "pink", "flamingo",
    "rosewater",
)

# WCAG readability pairs mirroring actual UI usage:
TEXT_PAIRS = (
    ("text", "base"),           # body text
    ("text", "mantle"),         # top bar / help panel background
    ("text", "crust"),          # footer
    ("text", "surface0"),       # toolbar chips, pager-arrow hover
    ("text", "surface1"),       # selected (cursor) row
    ("subtext0", "base"),       # secondary labels
    ("subtext0", "surface0"),   # DataTable header rows
    ("subtext1", "base"),       # pager arrows
    ("lavender", "base"),       # panel titles
    ("lavender", "mantle"),     # help panel title
)
STATUS_PAIRS = (
    ("green", "base"),     # decode / success
    ("yellow", "base"),    # warning
    ("red", "base"),       # error status
    ("red", "mantle"),     # error badge
    ("blue", "base"),      # charts
    ("mauve", "base"),
    ("teal", "base"),
    ("peach", "base"),
    ("green", "surface0"),  # Add toolbar chip
)


class FakeFetcher:
    """Serves the fixture; records the fetched URLs."""

    def __init__(self, raw=None):
        self.raw = raw if raw is not None else FIXTURE
        self.fetched_urls: list[str] = []

    async def fetch(self, url, server="", full=False):
        self.fetched_urls.append(url)
        return FetchResult(snapshot=parse_metrics(self.raw, server=server), raw=self.raw)

    async def aclose(self):
        pass


def make_app(tmp_path, theme=None) -> StrataMonitor:
    cfg = MonitorConfig(
        servers={"strata": ServerConfig("strata", "Strata", "http://127.0.0.1:8081")},
        default_server="strata",
        **({"theme": theme} if theme else {}),
    )
    return StrataMonitor(config=cfg, fetcher=FakeFetcher(), config_path=tmp_path / "config.toml")


def screen_text(app) -> str:
    return "\n".join(s.text for s in app.screen._compositor.render_strips())


def _lum(hex_color: str) -> float:
    """WCAG relative luminance of a #rrggbb colour."""
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))

    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast(fg: str, bg: str) -> float:
    l1, l2 = _lum(fg), _lum(bg)
    if l1 < l2:
        l1, l2 = l2, l1
    return (l1 + 0.05) / (l2 + 0.05)


# ---------------------------------------------------------------------------
# registry / palette structure
# ---------------------------------------------------------------------------


def test_eight_themes_registered():
    assert set(T.THEMES) == set(ALL_THEMES)
    assert T.DEFAULT_THEME == "catppuccin-mocha"
    # the 't' cycle covers exactly the registry, default first
    assert THEME_CYCLE == ALL_THEMES
    assert set(THEME_SHORT) == set(ALL_THEMES)


def test_unknown_theme_falls_back_to_default():
    assert T.resolve_theme_name("solarized-light") == "catppuccin-mocha"
    assert T.resolve_theme_name("nord") == "nord"


@pytest.mark.parametrize("name", ALL_THEMES)
def test_palette_complete_and_valid_hex(name):
    palette = T.THEMES[name].variables
    assert set(palette) == set(SLOTS), f"{name}: missing slots"
    for slot, value in palette.items():
        assert value.startswith("#") and len(value) == 7, f"{name}.{slot}={value!r}"
        int(value[1:], 16)  # raises on invalid hex


@pytest.mark.parametrize("name", ALL_THEMES)
def test_semantic_colors_resolve_from_own_palette(name):
    """Every semantic key resolves to a hex from THIS theme's palette —
    never the mocha fallback (which would silently restyle one theme)."""
    palette = T.THEMES[name].variables
    for key, var in T.SEMANTIC_COLORS.items():
        assert palette[var].startswith("#"), f"{name}: semantic '{key}' -> '{var}' missing"
        assert T.semantic_color(palette, key) == palette[var]


@pytest.mark.parametrize("name", ALL_THEMES)
def test_theme_object_roles(name):
    """The Textual Theme roles keep the success/warning/error meaning."""
    theme = T.THEMES[name]
    palette = theme.variables
    assert theme.success == palette["green"]
    assert theme.warning == palette["yellow"]
    assert theme.error == palette["red"]
    assert theme.dark is True


# ---------------------------------------------------------------------------
# WCAG readability
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ALL_THEMES)
def test_text_contrast_aa(name):
    """Body / secondary / heading text and the selected row meet WCAG AA
    (4.5:1) on every background they actually render on."""
    palette = T.THEMES[name].variables
    for fg, bg in TEXT_PAIRS:
        ratio = _contrast(palette[fg], palette[bg])
        assert ratio >= 4.5, f"{name}: {fg} on {bg} = {ratio:.2f}"


@pytest.mark.parametrize("name", ALL_THEMES)
def test_status_and_chart_colors_contrast(name):
    """Status / chart colours meet the WCAG non-text floor (3.0:1)."""
    palette = T.THEMES[name].variables
    for fg, bg in STATUS_PAIRS:
        ratio = _contrast(palette[fg], palette[bg])
        assert ratio >= 3.0, f"{name}: {fg} on {bg} = {ratio:.2f}"
    # Documented exception: Nord's official Aurora red is deliberately muted
    # (2.46:1 on the surface0 toolbar chip — the chip carries a text label,
    # and the project rule is that colour is never the only signal). The
    # floor is set by Nord; every other theme measures >= 3.0 here.
    assert _contrast(palette["red"], palette["surface0"]) >= 2.4


# ---------------------------------------------------------------------------
# app level: cycle, persistence, per-theme smoke
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cycle_theme_key_visits_all_eight(tmp_path):
    """'t' cycles through all eight themes in registry order and wraps."""
    app = make_app(tmp_path)
    async with app.run_test(size=(102, 50)) as pilot:
        await pilot.pause()
        await pilot.pause()
        assert str(app.theme) == "catppuccin-mocha"
        for expected in ALL_THEMES[1:] + ALL_THEMES[:1]:
            await pilot.press("t")
            await pilot.pause()
            assert str(app.theme) == expected
        # one full cycle lands back on the default
        assert str(app.theme) == "catppuccin-mocha"


@pytest.mark.asyncio
async def test_theme_persistence_roundtrip(tmp_path):
    """The existing config mechanism persists any of the eight theme names
    (the theme is a config field; 't' cycling is runtime-only by design)."""
    path = tmp_path / "config.toml"
    cfg = MonitorConfig(
        servers={"strata": ServerConfig("strata", "Strata", "http://127.0.0.1:8081")},
        theme="gruvbox-dark",
    )
    save_config(cfg, path)
    reloaded = load_config(path)
    assert reloaded.theme == "gruvbox-dark"
    # the app starts with the persisted theme
    app = StrataMonitor(config=reloaded, fetcher=FakeFetcher(), config_path=path)
    async with app.run_test(size=(102, 50)):
        assert str(app.theme) == "gruvbox-dark"


@pytest.mark.parametrize("name", ALL_THEMES)
@pytest.mark.asyncio
async def test_theme_smoke_all_screens(tmp_path, name):
    """Each theme renders all six screens without errors, and the theme is
    really applied to the running app (the ``-theme-<name>`` class)."""
    app = make_app(tmp_path, theme=name)
    async with app.run_test(size=(102, 50)) as pilot:
        await asyncio.sleep(0.05)  # first poll
        for key in ("1", "2", "3", "4", "5", "6"):
            await pilot.press(key)
            await asyncio.sleep(0.02)
            assert screen_text(app).strip(), f"{name}: screen {key} rendered empty"
        assert f"-theme-{name}" in app.classes, f"{name}: theme not applied"