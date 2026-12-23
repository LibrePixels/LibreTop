"""Reusable TUI widgets: bordered panels, braille line charts, gauge bars.

Textual 8 has no ``Panel`` container, so :class:`Panel` is a thin bordered
widget built on plain ``Widget``. Charts render Unicode braille (2×4 dots per
cell) for high-resolution history graphs; gauge bars render ``█``/``░`` tracks
with an explicit ``—`` state for unavailable values (color is never the only
signal).
"""

from __future__ import annotations

from typing import Iterable

from rich.text import Text
from textual.widget import Widget

from .derived import NA, clamp01
from .themes import semantic_color

# Braille dot bit patterns: left column dots (rows 0-3), right column dots.
_DOTS_LEFT = (0x01, 0x02, 0x04, 0x40)
_DOTS_RIGHT = (0x08, 0x10, 0x20, 0x80)
_BRAILLE_BASE = 0x2800


class Panel(Widget):
    """A bordered, titled container — the basic building block of the UI."""

    DEFAULT_CSS = """
    Panel {
        height: auto;
        min-height: 3;
        border: round $surface1;
        border-title-color: $lavender;
        border-title-align: left;
        background: $base;
        padding: 0 1;
    }
    """

    def __init__(
        self,
        title: str = "",
        *children: Widget,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(id=id, classes=classes)
        self._panel_title = title
        self._children_widgets = list(children)

    def compose(self):
        yield from self._children_widgets

    def on_mount(self) -> None:
        if self._panel_title:
            self.border_title = self._panel_title

    @property
    def panel_title(self) -> str:
        return self._panel_title

    @panel_title.setter
    def panel_title(self, value: str) -> None:
        self._panel_title = value
        self.border_title = value


def _fmt_scale_value(v: float | None) -> str:
    """Compact label for the chart's vertical scale (max / mid / 0)."""
    if v is None:
        return ""
    if v == 0:
        return "0"
    av = abs(v)
    if av >= 1_000_000:
        return f"{v / 1_000_000:.1f}M"
    if av >= 1_000:
        return f"{v / 1_000:.1f}k"
    if av >= 10:
        return f"{v:.0f}"
    if av >= 1:
        return f"{v:.1f}"
    return f"{v:.2f}"


class BrailleChart(Widget):
    """Filled braille area chart, btop style.

    * Newest sample sits at the right edge.
    * The area under the curve is filled down to the baseline, producing a
      continuous solid graph instead of isolated dots.
    * ``None`` samples are gaps — the curve is never drawn across missing
      data (no interpolation over unavailable values).
    * ``0.0`` is *zero activity*: a flat line on the baseline. That is kept
      distinct from ``None`` (unavailable), which draws nothing at all.
    * An optional compact vertical scale (max / mid / 0) is drawn on the
      right edge.
    * Sample values are never fabricated: when there are more samples than
      dot-columns the newest ones are shown (windowed, one per column); when
      there are fewer they are spread across the width (horizontal placement
      of the real samples only).
    """

    DEFAULT_CSS = """
    BrailleChart {
        height: 1fr;
        min-height: 1;
    }
    """

    def __init__(
        self,
        color_var: str = "blue",
        baseline_zero: bool = True,
        scale: bool = False,
        min_positive_height: bool = False,
        stable_columns: bool = False,
        axis_baseline: bool = False,
        scale_width: int | None = None,
        scale_gap: bool = False,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self._color_var = color_var
        self._baseline_zero = baseline_zero
        self._scale = scale
        #: Render-time aid for sparse activity graphs (PREFILL): a *positive*
        #: value whose plotted height would round to the zero axis still gets
        #: one Braille dot above it, so very short/low activity never becomes
        #: invisible. Only ever affects rendering — measured values, statistics,
        #: text readouts and the scale maximum are untouched, zero stays on the
        #: axis, and higher values remain proportional.
        self._min_positive_height = min_positive_height
        #: Place every sample on its own dot column (newest at the right edge)
        #: instead of spreading ``n`` samples across ``cols`` columns. The
        #: spread mapping re-quantises a sample to a varying number of columns
        #: (floor/ceil of ``cols/n``), so an isolated column visibly changes
        #: width as the history scrolls. One column per sample keeps a
        #: historical sample's width fixed while it drifts left by whole
        #: positions, and a run of ``k`` consecutive samples still spans exactly
        #: ``k`` columns (true activity length). Real time gaps (zero samples)
        #: remain as axis-only columns between activity.
        self._stable_columns = stable_columns
        #: Draw the zero axis (bottom braille row) across the whole plot width
        #: as a graphical base, independent of the data. Keeps the axis
        #: continuous over columns that hold no sample (the area left of a
        #: ``stable_columns`` window, or ``None`` gaps). The axis is a base, not
        #: a data value: it never adds dots *above* itself.
        self._axis_baseline = axis_baseline
        #: Opt-in fixed scale-label column width, shared across sibling charts
        #: so their plot grids — and therefore every sample's horizontal
        #: position — line up exactly (the History screen's four per-request
        #: charts). ``None`` keeps the label-width-fit default.
        self._scale_width = scale_width
        #: Opt-in: keep at least one blank character between the plot's right
        #: edge and the scale labels — even when a label fills its whole
        #: column (e.g. ``524.3k`` at the 6-char scale width would otherwise
        #: sit directly against the rightmost dots). Purely visual; scales,
        #: values and sample positions are untouched.
        self._scale_gap = scale_gap
        self._series: list[float | None] = []
        self._scale_max: float | None = None

    def set_series(self, values: Iterable[float | None], scale_max: float | None = None) -> None:
        series = list(values)
        # Only refresh when the data or the stable scale actually changed.
        if series == self._series and scale_max == self._scale_max:
            return
        self._series = series
        self._scale_max = scale_max
        self.refresh()

    def _color(self) -> str:
        return semantic_color(_theme_variables(self), self._color_var)

    def _scale_color(self) -> str:
        return semantic_color(_theme_variables(self), "text_secondary")

    def render(self):
        width, height = self.size
        if width < 4 or height < 1:
            return Text("")

        series = self._series
        numeric_all = [v for v in series if v is not None]

        # --- compact vertical scale reserved on the right -----------------
        scale_w = 0
        scale_labels = [""] * height
        if self._scale:
            scale_w = 3
            if numeric_all:
                data_hi = max(numeric_all)
                lo_v = min(0.0, min(numeric_all)) if self._baseline_zero else min(numeric_all)
                # Stable peak-hold scale when a maximum is provided, so the axis
                # does not jump as the data maximum moves; otherwise the data max.
                hi_v = self._scale_max if (self._scale_max and self._scale_max > 0) else data_hi
                hi_v = max(hi_v, data_hi)  # never clip a value above the scale
                scale_w = min(6, max(3, len(_fmt_scale_value(hi_v)) + 1))
                if hi_v == lo_v:
                    # Flat series with no stable scale (e.g. all-zero history):
                    # a single label at the baseline instead of a repeated 0/0/0.
                    scale_labels[height - 1] = _fmt_scale_value(hi_v)
                else:
                    if height >= 1:
                        scale_labels[0] = _fmt_scale_value(hi_v)
                    if height >= 3:
                        scale_labels[height // 2] = _fmt_scale_value((hi_v + lo_v) / 2)
                    if height >= 2:
                        scale_labels[height - 1] = _fmt_scale_value(lo_v)
            scale_w = min(scale_w, max(0, width - 6))
            if self._scale_width:
                # opt-in fixed label column shared across sibling charts —
                # equal plot widths keep every sample's horizontal position
                # identical in all of them
                scale_w = min(self._scale_width, max(0, width - 6))

        # Opt-in visual separation: reserve at least one blank character
        # between the plot's right edge and the scale labels — even when a
        # label fills its whole column (e.g. ``524.3k`` at a 6-char width
        # would otherwise sit directly against the rightmost dots). Purely
        # layout: scales, values, sample positions and colours untouched.
        gap = 1 if (self._scale_gap and scale_w) else 0
        plot_w = width - scale_w - gap
        if plot_w < 2:
            return Text("")
        cols = plot_w * 2
        rows = height * 4

        # --- place the real samples onto dot columns ----------------------
        points: list[float | None] = [None] * cols
        n = len(series)
        if self._stable_columns and n > 0:
            # Stable grid: one dot column per sample, newest at the right edge.
            # A sample's column depends only on its distance from the newest
            # sample, so as the history scrolls each column drifts left by whole
            # positions and keeps its width. A run of k consecutive samples
            # spans exactly k columns; zero samples stay as axis-only columns.
            start = max(0, n - cols)
            for i in range(start, n):
                points[cols - n + i] = series[i]
        elif n >= cols and n > 0:
            # window: newest `cols` samples, one per column (no averaging)
            recent = series[n - cols:]
            for c in range(cols):
                points[c] = recent[c]
        elif n > 0:
            # spread: nearest source index (horizontal placement only)
            for c in range(cols):
                src = int(c * (n - 1) / (cols - 1)) if cols > 1 else 0
                src = max(0, min(n - 1, src))
                points[c] = series[src]

        # --- vertical plotting scale --------------------------------------
        numeric = [v for v in points if v is not None]
        lo: float | None = None
        hi: float | None = None
        span = 1.0
        if numeric:
            lo = min(0.0, min(numeric)) if self._baseline_zero else min(numeric)
            data_hi = max(numeric)
            # Stable peak-hold maximum keeps the axis fixed; values are plotted
            # against it (real samples unchanged), so the graph stops jumping.
            hi = self._scale_max if (self._scale_max and self._scale_max > 0) else data_hi
            hi = max(hi, data_hi)
            if self._baseline_zero and lo == 0.0 and hi == 0.0:
                hi = 1.0
            if hi <= lo:
                hi = lo + 1.0
            span = hi - lo

        def row_of(value: float) -> int:
            if lo is None or hi is None:
                return rows - 1
            r = round((hi - value) / span * (rows - 1))
            return max(0, min(rows - 1, r))

        # --- filled area: from the curve down to the baseline -------------
        # The zero axis is the bottom braille row (``rows - 1``) — a graphical
        # base, not a data value. With ``min_positive_height`` a *positive*
        # value whose computed height would land on the axis still gets one
        # dot above it, so short/low activity stays visible. Rendering only:
        # the series, statistics and scale are untouched; 0.0 stays on the
        # axis and ``None`` stays a gap.
        grid = [[0] * cols for _ in range(rows)]
        for col in range(cols):
            value = points[col]
            if value is None:
                continue  # gap: no fill, no interpolation across missing data
            top = row_of(value)
            if self._min_positive_height and value > 0 and rows >= 2:
                top = min(top, rows - 2)
            for r in range(top, rows):
                grid[r][col] = 1
        # Graphical zero axis across the full plot width — a base, not data.
        # Covers columns that hold no sample (left of a stable-columns window,
        # or None gaps) so the axis reads as one continuous line; it never adds
        # dots above itself.
        if self._axis_baseline and rows >= 1:
            base = rows - 1
            for col in range(cols):
                grid[base][col] = 1

        # --- compose output ------------------------------------------------
        color = self._color()
        scale_color = self._scale_color()
        blank = "\u2800" * plot_w
        text = Text()
        for ry in range(height):
            if ry:
                text.append("\n")
            chars: list[str] = []
            has_dot = False
            for cx in range(plot_w):
                bits = 0
                for dx in (0, 1):
                    col = cx * 2 + dx
                    if col >= cols:
                        continue
                    for dy in range(4):
                        row = ry * 4 + dy
                        if row >= rows:
                            break
                        if grid[row][col]:
                            bits += _DOTS_LEFT[dy] if dx == 0 else _DOTS_RIGHT[dy]
                            has_dot = True
                chars.append(chr(_BRAILLE_BASE + bits))
            text.append("".join(chars) if has_dot else blank, style=color)
            if scale_w:
                label = scale_labels[ry] if ry < len(scale_labels) else ""
                if gap:
                    text.append(" ", style=scale_color)
                text.append(label.rjust(scale_w), style=scale_color)
        return text


class GaugeBar(Widget):
    """A thin, vertically-centred, btop-style gauge row: ``label ━━━━ value``.

    The bar uses ``━`` (U+2501 heavy horizontal) for both the filled and the
    empty part, so the two have identical thickness *and* sit on the same
    mid-line of the cell — a slim continuous bar centred against the surrounding
    text instead of a bottom-heavy block. The filled part takes the metric's
    semantic colour; the empty track is Surface1. ``None`` renders a dashed
    ``┄`` track (light = no data) and ``—``.

    With ``label_width`` and ``value_width`` given, the label, bar and value
    occupy **fixed columns**: every gauge in a group starts and ends its bar at
    the same column, the value is right-aligned in its own column, and the
    length of the value text never changes the bar width. Without them the row
    falls back to a content-sized layout (label flush left, value flush right)
    used by lone gauges.
    """

    #: heavy horizontal used for the bar; same glyph for filled and track so
    #: both parts have identical thickness and vertical position. ``┄`` (light
    #: dash) marks an unavailable value.
    BAR_CHAR = "\u2501"  # ━
    NONE_CHAR = "\u2504"  # ┄

    DEFAULT_CSS = """
    GaugeBar {
        height: 1;
    }
    """

    def __init__(
        self,
        label: str,
        color_var: str = "blue",
        show_pct: bool = True,
        label_width: int | None = None,
        value_width: int | None = None,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self._label = label
        self._color_var = color_var
        self._show_pct = show_pct
        self._label_width = label_width
        self._value_width = value_width
        self._frac: float | None = None
        self._value_text: str | None = None
        self._value_color_var: str | None = None

    def set(
        self,
        frac: float | None,
        value_text: str | None = None,
        color_var: str | None = None,
    ) -> None:
        self._frac = frac
        self._value_text = value_text
        self._value_color_var = color_var
        self.refresh()

    def _color(self, var: str | None) -> str:
        return semantic_color(_theme_variables(self), var or self._color_var)

    def render(self):
        width = self.size.width
        if width < 6:
            return Text("")
        frac = clamp01(self._frac)
        value = self._value_text if self._value_text is not None else (
            "—" if frac is None else f"{frac * 100:.0f}%"
        )
        if not self._show_pct and self._value_text is None:
            value = ""
        label_style = "bold " + semantic_color(_theme_variables(self), "text_secondary")
        value_color = self._color(self._value_color_var)
        track_color = semantic_color(_theme_variables(self), "bar_track")
        dim = semantic_color(_theme_variables(self), "text_secondary")
        bar = self.BAR_CHAR

        # ---- fixed-column layout (aligned gauges) ------------------------
        if self._label_width is not None and self._value_width is not None:
            lw = self._label_width
            vw = self._value_width
            value = value[:vw]  # never let a long value push the bar
            bar_width = width - (lw + 1) - (vw + 1)
            if bar_width < 2:
                text = Text()
                text.append(self._label.ljust(lw) + " ", style=label_style)
                text.append(value.rjust(vw), style=value_color if frac is not None else dim)
                return text
            text = Text()
            text.append(self._label.ljust(lw) + " ", style=label_style)
            if frac is None:
                text.append(self.NONE_CHAR * bar_width, style=track_color)
            else:
                filled = bar * round(frac * bar_width)
                text.append(filled, style=value_color)
                text.append(bar * (bar_width - len(filled)), style=track_color)
            text.append(" " + value.rjust(vw), style=value_color if frac is not None else dim)
            return text

        # ---- content-sized layout (lone gauges) --------------------------
        # label flush to the panel's left edge, value flush to the right edge,
        # so gauges line up with KvRow / Static rows in the same panel.
        label = f"{self._label} "
        value_str = f" {value}" if value else ""
        bar_width = width - len(label) - len(value_str)
        if bar_width < 4:
            text = Text()
            text.append(label, style=label_style)
            text.append(value_str, style=value_color)
            return text
        text = Text()
        text.append(label, style=label_style)
        if frac is None:
            text.append(self.NONE_CHAR * bar_width, style=track_color)
        else:
            filled = bar * round(frac * bar_width)
            text.append(filled, style=value_color)
            text.append(bar * (bar_width - len(filled)), style=track_color)
        text.append(value_str, style=value_color if frac is not None else dim)
        return text


def _resolve_color(widget: Widget, var: str | None, fallback: str | None = None) -> str:
    """Resolve a semantic key or Catppuccin palette variable to a hex color."""
    if var is None:
        if fallback is not None:
            return fallback
        variables = _theme_variables(widget)
        return semantic_color(variables, "text")
    variables = _theme_variables(widget)
    return semantic_color(variables, var)


def _theme_variables(widget: Widget) -> dict[str, str]:
    app = getattr(widget, "app", None)
    return getattr(app, "theme_variables", None) or {}


def resolve_style(widget: Widget, style: str | None) -> str | None:
    """Resolve Catppuccin palette names inside a Rich style string to hex.

    Rich cannot parse names like ``overlay0`` or ``mauve``; this maps every
    token that exists in the active theme's variables to its hex value and
    leaves standard tokens (``bold``, ``green``, ``#hex``) untouched.
    """
    if not style:
        return style
    app = getattr(widget, "app", None)
    variables = getattr(app, "theme_variables", None) if app is not None else None
    if not variables:
        return style
    return " ".join(variables.get(token, token) for token in style.split())


class KvRow(Widget):
    """One ``label … value`` line, value right-aligned at a fixed column."""

    DEFAULT_CSS = """
    KvRow {
        height: 1;
    }
    """

    def __init__(self, label: str, value: str = NA, color_var: str | None = None, id: str | None = None) -> None:
        super().__init__(id=id)
        self._label = label
        self._value = value
        self._color_var = color_var

    def set(self, value: str, color_var: str | None = None, label: str | None = None) -> None:
        self._value = value
        if color_var is not None:
            self._color_var = color_var
        if label is not None:
            self._label = label
        self.refresh()

    def render(self):
        width = self.size.width
        if width < 4:
            return Text("")
        value = self._value
        label = self._label
        # Truncate the label if the value needs the room.
        max_label = width - len(value) - 1
        if max_label < 1:
            value = value[: max(0, width - 2)]
            label = ""
            max_label = width
        if len(label) > max_label:
            label = label[: max_label - 1] + "…"
        text = Text()
        text.append(label, style="bold " + semantic_color(_theme_variables(self), "text_secondary"))
        pad = " " * max(1, width - len(label) - len(value))
        text.append(pad)
        text.append(value, style=_resolve_color(self, self._color_var))
        return text


class SlotStrip(Widget):
    """Graphical slot occupancy: ``■ ■ ■ □`` (filled/empty), plus a count."""

    DEFAULT_CSS = """
    SlotStrip {
        height: 1;
    }
    """

    def __init__(self, label: str = "Slots", max_slots: int = 32, id: str | None = None) -> None:
        super().__init__(id=id)
        self._label = label
        self._max_slots = max_slots
        self._occupied: int | None = None
        self._total: int | None = None

    def set(self, occupied: int | None, total: int | None) -> None:
        self._occupied = occupied
        self._total = total
        self.refresh()

    def render(self):
        width = self.size.width
        if width < 6:
            return Text("")
        occupied, total = self._occupied, self._total
        variables = _theme_variables(self)
        label = f"{self._label} "  # flush to the panel's left edge
        text = Text()
        text.append(label, style="bold " + semantic_color(variables, "text_secondary"))
        if occupied is None or total is None or total <= 0:
            text.append(NA, style=semantic_color(variables, "text_secondary"))
            return text
        shown = min(total, self._max_slots, max(0, width - 12))
        # Coloured squares mark discrete slot occupancy: filled squares take the
        # metric's semantic colour, empty squares the subtle track colour.
        # Occupancy alone is never a warning, so no heat colours here.
        fill_color = semantic_color(variables, "conversation_cache")
        empty_color = semantic_color(variables, "bar_track")
        for i in range(shown):
            filled = i < occupied
            text.append("■" if filled else "□", style=fill_color if filled else empty_color)
            if i < shown - 1:
                text.append(" ")
        if total > shown:
            text.append(f" +{total - shown}", style=semantic_color(variables, "text_secondary"))
        suffix = f" {occupied}/{total}"
        cells_width = shown * 2 - 1  # squares plus the spaces between them
        pad = " " * max(0, width - len(label) - cells_width - len(suffix))
        text.append(pad)
        text.append(suffix, style=semantic_color(variables, "text"))
        return text