"""Color themes. Catppuccin Mocha is the default; seven more dark themes can
be cycled with ``t``: Macchiato, Dracula, Tokyo Night, Nord, Gruvbox Dark,
One Dark and GitHub Dark.

Each theme exposes the full palette as CSS variables (the 25 Catppuccin-
structured slots the UI references) so widgets can use semantic names
(``$mauve``, ``$green``, ...) instead of hard-coded hex values. For the
non-Catppuccin themes the identity colours are the palettes' official ones;
structural slots their palette does not define are documented derivations
from the theme's own anchors. All palettes are MIT-licensed — see the
attribution block below ``GITHUB_DARK`` and the README "License" section.
"""

from __future__ import annotations

from textual.theme import Theme

# Official Catppuccin palettes.
MOCHA = {
    "base": "#1e1e2e",
    "mantle": "#181825",
    "crust": "#11111b",
    "surface0": "#313244",
    "surface1": "#45475a",
    "surface2": "#585b70",
    "overlay0": "#6c7086",
    "overlay1": "#7f849c",
    "subtext0": "#a6adc8",
    "subtext1": "#bac2de",
    "text": "#cdd6f4",
    "lavender": "#b4befe",
    "mauve": "#cba6f7",
    "blue": "#89b4fa",
    "sapphire": "#74c7ec",
    "sky": "#89dceb",
    "teal": "#94e2d5",
    "green": "#a6e3a1",
    "yellow": "#f9e2af",
    "peach": "#fab387",
    "maroon": "#eba0ac",
    "red": "#f38ba8",
    "pink": "#f5c2e7",
    "flamingo": "#f2cdcd",
    "rosewater": "#f5e0dc",
}

MACCHIATO = {
    "base": "#24273a",
    "mantle": "#1e2030",
    "crust": "#181926",
    "surface0": "#363a4f",
    "surface1": "#494d64",
    "surface2": "#5b6078",
    "overlay0": "#6e738d",
    "overlay1": "#8087a2",
    "subtext0": "#a5adcb",
    "subtext1": "#b8c0e0",
    "text": "#cad3f5",
    "lavender": "#b7bdf8",
    "mauve": "#c6a0f6",
    "blue": "#8aadf4",
    "sapphire": "#7dc4e4",
    "sky": "#91d7e3",
    "teal": "#8bd5ca",
    "green": "#a6da95",
    "yellow": "#eed49f",
    "peach": "#f5a97f",
    "maroon": "#ea999c",
    "red": "#ed8796",
    "pink": "#f5bde6",
    "flamingo": "#f0c6c6",
    "rosewater": "#f4dbd6",
}

# ---------------------------------------------------------------------------
# Additional dark themes (B-04). Each palette fills the same 25 CSS-variable
# slots the UI consumes. The identity colours (the ones each theme is
# recognised by) are the palettes' official ones; structural slots an
# official palette does not define are marked "derived" and computed from
# the theme's own anchors (background family, comment/foreground blend).
# ---------------------------------------------------------------------------

#: Dracula — official palette: background #282a36, current line #44475a,
#: foreground #f8f8f2, comment #6272a4, cyan #8be9fd, green #50fa7b,
#: orange #ffb86c, pink #ff79c6, purple #bd93f9, red #ff5555, yellow #f1fa8c.
DRACULA = {
    "base": "#282a36",       # official Background
    "mantle": "#21222c",     # official Dracula sidebar/status bar
    "crust": "#191a21",      # derived (darker step of the bg family)
    "surface0": "#343746",   # derived (panel surface)
    "surface1": "#44475a",   # official Current Line
    "surface2": "#565765",   # derived
    "overlay0": "#6272a4",   # official Comment
    "overlay1": "#8893c9",   # derived (comment toward foreground)
    "subtext0": "#9fa7c3",   # derived (comment -> foreground blend)
    "subtext1": "#c5ccef",   # derived
    "text": "#f8f8f2",       # official Foreground
    "lavender": "#bd93f9",   # official Purple (headings / accent)
    "mauve": "#ff79c6",      # official Pink (primary accent)
    "blue": "#8be9fd",       # official Cyan (Dracula's cool accent)
    "sapphire": "#8be9fd",   # (unused slot — official cyan family)
    "sky": "#8be9fd",        # (unused slot)
    "teal": "#8be9fd",       # Dracula defines no teal; cyan is the cool family
    "green": "#50fa7b",      # official Green (decode / success)
    "yellow": "#f1fa8c",     # official Yellow (warning)
    "peach": "#ffb86c",      # official Orange
    "maroon": "#ff5555",     # (unused slot — official red family)
    "red": "#ff5555",        # official Red (error)
    "pink": "#ff79c6",       # official Pink
    "flamingo": "#ffb86c",   # (unused slot — warm family)
    "rosewater": "#f8f8f2",  # (unused slot — warm light family)
}

#: Tokyo Night (standard Night variant) — official: bg #1a1b26, bg_dark
#: #16161e, terminal_black #15161e, fg #c0caf5, fg_dark #a9b1d6, comment
#: #565f89, blue #7aa2f7, cyan #7dcfff, green #9ece6a, orange #ff9e64,
#: purple #bb9af7, red #f7768e, yellow #e0af68, bright black #414868.
TOKYO_NIGHT = {
    "base": "#1a1b26",       # official bg
    "mantle": "#16161e",     # official bg_dark
    "crust": "#15161e",      # official terminal_black
    "surface0": "#24283b",   # Tokyo Night family (Storm bg) — the family's
                             # canonical lighter surface; Night defines none
    "surface1": "#343a52",   # derived (border / bar track)
    "surface2": "#414868",   # official bright black
    "overlay0": "#565f89",   # official comment
    "overlay1": "#62688d",   # derived
    "subtext0": "#8a92b8",   # derived (comment -> fg_dark blend; >= 4.5:1
                             # on surface0 — the table-header background)
    "subtext1": "#a9b1d6",   # official fg_dark
    "text": "#c0caf5",       # official fg
    "lavender": "#7aa2f7",   # official blue (periwinkle headings)
    "mauve": "#bb9af7",      # official purple
    "blue": "#7aa2f7",       # official blue
    "sapphire": "#7dcfff",   # official cyan family
    "sky": "#7dcfff",        # (unused slot)
    "teal": "#7dcfff",       # official cyan (no teal in the palette)
    "green": "#9ece6a",      # official green (decode / success)
    "yellow": "#e0af68",     # official yellow (warning)
    "peach": "#ff9e64",      # official orange
    "maroon": "#f7768e",     # (unused slot — official red family)
    "red": "#f7768e",        # official red (error)
    "pink": "#bb9af7",       # (unused slot — official purple family)
    "flamingo": "#e0af68",   # (unused slot — warm family)
    "rosewater": "#c0caf5",  # (unused slot — warm light family)
}

#: Nord — official 16-colour palette: Polar Night #2e3440 #3b4252 #434c5e
#: #4c566a; Snow Storm #d8dee9 #e5e9f0 #eceff4; Frost #8fbcbb #88c0d0
#: #81a1c1 #5e81ac; Aurora #bf616a #d08770 #ebcb8b #a3be8c #b48ead.
NORD = {
    "base": "#2e3440",       # nord0 (Polar Night)
    "mantle": "#272b33",     # derived (Polar Night is the official floor)
    "crust": "#21252b",      # derived
    "surface0": "#3b4252",   # nord1
    "surface1": "#434c5e",   # nord2
    "surface2": "#4c566a",   # nord3
    "overlay0": "#4c566a",   # nord3
    "overlay1": "#566072",   # derived
    "subtext0": "#a9b2bf",   # derived (nord4 toward nord3 blend; >= 4.5:1
                             # on surface0 — the table-header background)
    "subtext1": "#d8dee9",   # nord4 (Snow Storm)
    "text": "#eceff4",       # nord6 (Snow Storm)
    "lavender": "#88c0d0",   # nord8 (Frost — headings / accent)
    "mauve": "#b48ead",      # nord15 (Aurora purple)
    "blue": "#81a1c1",       # nord9 (Frost)
    "sapphire": "#88c0d0",   # (unused slot — Frost family)
    "sky": "#8fbcbb",        # (unused slot — Frost family)
    "teal": "#8fbcbb",       # nord7 (Frost teal)
    "green": "#a3be8c",      # nord14 (Aurora green — decode / success)
    "yellow": "#ebcb8b",     # nord13 (Aurora yellow — warning)
    "peach": "#d08770",      # nord12 (Aurora orange)
    "maroon": "#bf616a",     # (unused slot — Aurora red family)
    "red": "#bf616a",        # nord11 (Aurora red — error). Nord's signature
                             # red is deliberately muted: 3.05:1 on base and
                             # 3.47:1 on mantle pass the 3.0 status floor, but
                             # only 2.46:1 on the surface0 toolbar chip — the
                             # chip carries a text label and the project rule
                             # is that colour is never the only signal.
    "pink": "#b48ead",       # (unused slot — Aurora purple family)
    "flamingo": "#d8dee9",   # (unused slot — light family)
    "rosewater": "#eceff4",  # (unused slot — light family)
}

#: Gruvbox Dark — official: bg0 #282828, dark0_hard #1d2021, dark1 #3c3836,
#: dark2 #504945, dark3 #665c54, dark4 #7c6f64, fg #ebdbb2, fg2 #d5c4a1,
#: fg4 #a89984, gray #928374; bright red #fb4934, green #b8bb26,
#: yellow #fabd2f, blue #83a598, purple #d3869b, aqua #8ec07c; orange
#: #fe8019, normal purple #b16286, normal red #cc241d.
GRUVBOX_DARK = {
    "base": "#282828",       # bg0
    "mantle": "#232323",     # derived (between crust and base)
    "crust": "#1d2021",      # dark0_hard
    "surface0": "#3c3836",   # dark1
    "surface1": "#504945",   # dark2
    "surface2": "#665c54",   # dark3
    "overlay0": "#7c6f64",   # dark4
    "overlay1": "#928374",   # gray
    "subtext0": "#bdae93",   # fg3 (fg4 #a89984 measures 4.17:1 on the
                             # surface0 table header; fg3 keeps >= 4.5:1)
    "subtext1": "#d5c4a1",   # fg2
    "text": "#ebdbb2",       # fg
    "lavender": "#d3869b",   # bright purple (headings / accent)
    "mauve": "#d3869b",      # bright purple (one bright purple in the palette)
    "blue": "#83a598",       # bright blue
    "sapphire": "#83a598",   # (unused slot)
    "sky": "#83a598",        # (unused slot)
    "teal": "#8ec07c",       # bright aqua
    "green": "#b8bb26",      # bright green (decode / success)
    "yellow": "#fabd2f",     # bright yellow (warning)
    "peach": "#fe8019",      # orange
    "maroon": "#cc241d",     # normal red (muted family)
    "red": "#fb4934",        # bright red (error)
    "pink": "#d3869b",       # (unused slot — purple family)
    "flamingo": "#d5c4a1",   # (unused slot — warm light family)
    "rosewater": "#ebdbb2",  # (unused slot — warm light family)
}

#: One Dark (Atom) — official: editor bg #282c34, side bar #21252b, fg
#: #abb2bf, comment #5c6370, red #e06c75, green #98c379, yellow #e5c07b,
#: blue #61afef, magenta #c678dd, cyan #56b6c2, black #181a1f, gutter
#: #4b5263, whitespace #3b4048, cursor line #2c313c.
ONE_DARK = {
    "base": "#282c34",       # editor background
    "mantle": "#21252b",     # side bar / status bar background
    "crust": "#181a1f",      # One Dark black
    "surface0": "#2c313c",   # cursor line / line highlight
    "surface1": "#3b4048",   # editor whitespace
    "surface2": "#4b5263",   # gutter foreground
    "overlay0": "#5c6370",   # comment
    "overlay1": "#676e7b",   # derived
    "subtext0": "#969daa",   # derived (fg toward comment; >= 4.5:1 on both
                             # base and surface0 — One Dark's fg #abb2bf is
                             # dimmer than the other themes', so the ramp sits
                             # higher)
    "subtext1": "#9ea5b3",   # derived
    "text": "#abb2bf",       # fg
    "lavender": "#61afef",   # Atom UI blue (headings / accent)
    "mauve": "#c678dd",      # magenta
    "blue": "#61afef",       # blue
    "sapphire": "#56b6c2",   # (unused slot — cyan family)
    "sky": "#56b6c2",        # (unused slot)
    "teal": "#56b6c2",       # cyan
    "green": "#98c379",      # green (decode / success)
    "yellow": "#e5c07b",     # yellow (warning)
    "peach": "#d19a66",      # One Dark terminal orange
    "maroon": "#e06c75",     # (unused slot — red family)
    "red": "#e06c75",        # red (error)
    "pink": "#c678dd",       # (unused slot — magenta family)
    "flamingo": "#e5c07b",   # (unused slot — warm family)
    "rosewater": "#abb2bf",  # (unused slot — light family)
}

#: GitHub Dark (Primer) — official: canvas.default #0d1117, canvas.inset
#: #010409, canvas.subtle #161b22, border.default #30363d, fg.default
#: #c9d1d9, fg.muted #8b949e, fg.subtle #6e7681, accent #58a6ff, success
#: #3fb950, danger #f85149, attention #d29922, purple #a371f7, light blue
#: #79c0ff, orange #ffa657.
GITHUB_DARK = {
    "base": "#0d1117",       # canvas.default
    "mantle": "#090c10",     # derived (between crust and base)
    "crust": "#010409",      # canvas.inset
    "surface0": "#161b22",   # canvas.subtle
    "surface1": "#30363d",   # border.default
    "surface2": "#3d444d",   # derived
    "overlay0": "#6e7681",   # fg.subtle
    "overlay1": "#7d8590",   # derived
    "subtext0": "#8b949e",   # fg.muted
    "subtext1": "#adbac7",   # derived (fg toward muted)
    "text": "#c9d1d9",       # fg.default
    "lavender": "#79c0ff",   # GitHub dark light blue (headings / accent)
    "mauve": "#a371f7",      # GitHub dark purple
    "blue": "#58a6ff",       # accent blue
    "sapphire": "#79c0ff",   # (unused slot — light blue family)
    "sky": "#79c0ff",        # (unused slot)
    "teal": "#4bafa7",       # derived blue/green blend — Primer dark defines
                             # no cyan token; keeps ram/expert distinct
    "green": "#3fb950",      # success (decode)
    "yellow": "#d29922",     # attention (warning)
    "peach": "#ffa657",      # GitHub dark orange
    "maroon": "#f85149",     # (unused slot — danger family)
    "red": "#f85149",        # danger (error)
    "pink": "#a371f7",       # (unused slot — purple family)
    "flamingo": "#ffa657",   # (unused slot — warm family)
    "rosewater": "#c9d1d9",  # (unused slot — light family)
}

#: Semantic colour assignments — the single source of truth for the UI colour
#: language. Each key maps to a palette *variable name*; every theme supplies
#: its own shade for that variable, so the semantic mapping stays identical
#: across themes while the actual hex values follow the theme. Widgets/screens
#: reference these keys instead of hard-coding hex values.
SEMANTIC_COLORS: dict[str, str] = {
    # -- metrics
    "decode": "green",
    "prefill": "blue",
    "gpu_util": "mauve",
    "vram": "blue",
    "ram": "teal",
    "power": "peach",
    "context": "blue",
    "conversation_cache": "mauve",
    "expert_cache": "teal",
    # -- UI roles
    "text": "text",
    "text_secondary": "subtext0",
    "heading_neutral": "lavender",
    "border": "surface1",
    "bar_track": "surface1",
    "background": "base",
    "warning": "yellow",
    "error": "red",
}


def semantic_color(variables: dict[str, str] | None, key: str) -> str:
    """Resolve a semantic key (or a raw palette variable name) to a hex colour.

    ``variables`` is the active theme's palette (``app.theme_variables``). Only
    values that look like hex colours are accepted; anything else (or a missing
    key) falls back to the Mocha palette, so a colour is always resolvable and
    always Rich-parseable — even before the theme is fully applied.
    """
    var = SEMANTIC_COLORS.get(key, key)
    if variables:
        value = variables.get(var)
        if value and value.startswith("#"):
            return value
    return MOCHA.get(var, MOCHA["blue"])


THEMES: dict[str, Theme] = {}


def _build_theme(name: str, palette: dict[str, str]) -> Theme:
    return Theme(
        name,
        primary=palette["mauve"],
        secondary=palette["blue"],
        accent=palette["lavender"],
        success=palette["green"],
        warning=palette["yellow"],
        error=palette["red"],
        foreground=palette["text"],
        background=palette["base"],
        surface=palette["mantle"],
        panel=palette["surface0"],
        dark=True,
        variables=dict(palette),
    )


THEMES["catppuccin-mocha"] = _build_theme("catppuccin-mocha", MOCHA)
THEMES["catppuccin-macchiato"] = _build_theme("catppuccin-macchiato", MACCHIATO)
THEMES["dracula"] = _build_theme("dracula", DRACULA)
THEMES["tokyo-night"] = _build_theme("tokyo-night", TOKYO_NIGHT)
THEMES["nord"] = _build_theme("nord", NORD)
THEMES["gruvbox-dark"] = _build_theme("gruvbox-dark", GRUVBOX_DARK)
THEMES["one-dark"] = _build_theme("one-dark", ONE_DARK)
THEMES["github-dark"] = _build_theme("github-dark", GITHUB_DARK)

DEFAULT_THEME = "catppuccin-mocha"

# ---------------------------------------------------------------------------
# Palette attribution — every palette above is MIT-licensed, compatible with
# this project's MIT license; the required copyright notices are preserved
# here (and summarised in the README "License" section):
#
#   Dracula      MIT License — Copyright (c) Dracula Theme authors
#                (github.com/dracula/dracula-theme)
#   Tokyo Night  MIT License — Copyright (c) Folke Lemaitre
#                (github.com/folke/tokyo.nvim)
#   Nord         MIT License — Copyright (c) 2016-present Sven Greb / Nord AS
#                (github.com/nordtheme/nord)
#   Gruvbox      MIT/X11 License — Copyright Pavel Pankratov (morhetz)
#                (github.com/morhetz/gruvbox)
#   One Dark     MIT License — Copyright GitHub (Atom one-dark-syntax)
#   GitHub Dark  MIT License — Copyright GitHub (Primer color system)
#
# Only the colour values are used — no code is copied from any of these
# projects.
# ---------------------------------------------------------------------------


def palette_for(theme_name: str) -> dict[str, str]:
    """The full CSS-variable palette behind a theme name."""
    theme = THEMES.get(theme_name)
    if theme is not None:
        return dict(theme.variables)
    return dict(MOCHA)


def register_all(app) -> None:  # pragma: no cover - trivial
    for theme in THEMES.values():
        app.register_theme(theme)


def resolve_theme_name(name: str) -> str:
    if name in THEMES:
        return name
    return DEFAULT_THEME