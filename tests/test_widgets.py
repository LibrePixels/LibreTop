"""Widget-level tests: filled braille charts (activity / zeros / gaps /
newest-at-right / scale) and fixed-column gauge alignment.

The widgets are rendered inside a minimal headless app so they get a real
size; the series data is deterministic.
"""

from __future__ import annotations

import pytest
from textual.app import App
from textual.containers import Vertical

from libretop.themes import MACCHIATO, MOCHA, SEMANTIC_COLORS, semantic_color
from libretop.widgets import BrailleChart, GaugeBar

BLANK = "\u2800"  # braille cell with no dots
TRACK = MOCHA["surface1"]  # unfilled bar colour (#45475a)


def _chart_app(**kwargs):
    class _App(App):
        def compose(self):
            yield BrailleChart(id="c", **kwargs)

    return _App()


async def render_chart(series, size=(40, 6), scale_max=None, **kwargs):
    app = _chart_app(**kwargs)
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        chart = app.query_one("#c", BrailleChart)
        chart.set_series(series, scale_max=scale_max)
        await pilot.pause()
        return chart.render().plain


def _gauge_app(count=3, **common):
    common.setdefault("label", "G")

    class _App(App):
        def compose(self):
            with Vertical():
                for i in range(count):
                    yield GaugeBar(id=f"g{i}", **common)

    return _App()


def bar_span(line: str) -> tuple[int, int]:
    """(first, last) column index of the ━ bar track in a rendered row.

    The thin btop-style bar uses ━ (heavy horizontal, U+2501) for both the
    filled and the empty part, so the track is a contiguous run of ━.
    """
    start = line.index("━")
    track = [i for i, ch in enumerate(line) if ch == "━"]
    return start, max(track)


def bar_runs(text) -> list[tuple[int, str]]:
    """``[(n_chars, style), ...]`` for the ━ runs of a rendered gauge Text.

    ``style`` is the Rich style string (contains the hex colour), letting tests
    assert which part of the bar is the metric colour and which is the track.
    """
    plain = text.plain
    runs = []
    for span in text._spans:
        seg = plain[span.start : span.end]
        if "━" in seg:
            runs.append((seg.count("━"), str(span.style)))
    return runs


class TestBrailleChart:
    @pytest.mark.asyncio
    async def test_activity_is_filled_area_not_isolated_dots(self):
        """A ramp of values fills continuously down to the baseline: the
        bottom row has no blank cell anywhere (btop-style solid area)."""
        series = [float(i * 5) for i in range(20)]  # 0 .. 95
        text = await render_chart(series, size=(40, 6))
        lines = text.split("\n")
        assert len(lines) == 6
        bottom = lines[-1]
        assert all(ch != BLANK for ch in bottom), "filled area must reach baseline"
        # no fully-blank column inside the plot (data present everywhere)
        width = len(lines[0])
        for c in range(width):
            assert any(lines[r][c] != BLANK for r in range(len(lines))), c

    @pytest.mark.asyncio
    async def test_zero_activity_draws_baseline_line(self):
        """0.0 samples mean *zero activity*: a flat line on the baseline,
        not an empty chart."""
        text = await render_chart([0.0] * 10, size=(30, 5))
        lines = text.split("\n")
        assert all(ch != BLANK for ch in lines[-1]), "zero line on baseline"
        for line in lines[:-1]:
            assert all(ch == BLANK for ch in line), "nothing above the baseline"

    @pytest.mark.asyncio
    async def test_none_is_unavailable_not_zero(self):
        """None samples are gaps: nothing is drawn at all (distinct from 0.0)."""
        text = await render_chart([None] * 10, size=(30, 5))
        assert all(ch == BLANK for line in text.split("\n") for ch in line)

    @pytest.mark.asyncio
    async def test_none_creates_gap_without_interpolation(self):
        """A None block in the middle leaves a blank stretch; the curve is
        never drawn across missing data."""
        series = [100.0] * 5 + [None] * 5 + [100.0] * 5
        text = await render_chart(series, size=(30, 5))
        lines = text.split("\n")
        height = len(lines)
        cell_blank = [
            all(lines[r][c] == BLANK for r in range(height)) for c in range(len(lines[0]))
        ]
        assert not cell_blank[0] and not cell_blank[-1], "edges carry data"
        middle = cell_blank[len(cell_blank) // 4 : 3 * len(cell_blank) // 4]
        assert any(middle), "missing data must leave a visible gap"

    @pytest.mark.asyncio
    async def test_newest_sample_at_right_edge(self):
        """The last sample of the series sits at the right edge."""
        series = [0.0] * 19 + [100.0]  # spike only in the newest sample
        text = await render_chart(series, size=(30, 5))
        lines = text.split("\n")
        top = lines[0]
        assert top[-1] != BLANK, "newest (highest) sample reaches the top right"
        assert all(ch == BLANK for ch in top[:-1]), "older samples stay at baseline"
        assert all(ch != BLANK for ch in lines[-1]), "baseline filled everywhere"

    @pytest.mark.asyncio
    async def test_scale_labels_show_max_and_zero(self):
        series = [float(i) for i in range(60)]  # max 59
        text = await render_chart(series, size=(30, 5), scale=True)
        lines = text.split("\n")
        assert lines[0].rstrip().endswith("59")
        assert lines[-1].rstrip().endswith("0")

    @pytest.mark.asyncio
    async def test_tiny_sizes_do_not_crash(self):
        for size in [(1, 1), (2, 1), (3, 2), (4, 1)]:
            text = await render_chart([1.0, 2.0, None, 3.0], size=size)
            assert isinstance(text, str)

    @pytest.mark.asyncio
    async def test_all_zero_series_shows_single_zero_at_baseline(self):
        """An all-zero series (e.g. idle prefill history) must show ONE zero at
        the baseline, not a repeated 0/0/0 scale."""
        text = await render_chart([0.0] * 30, size=(30, 5), scale=True)
        lines = text.split("\n")
        assert len(lines) == 5
        assert lines[-1][-3:].strip() == "0"  # the single zero at the baseline
        assert lines[0][-3:].strip() == ""  # no repeated zero at the top
        assert lines[2][-3:].strip() == ""  # no mid label

    @pytest.mark.asyncio
    async def test_nonzero_series_keeps_full_scale(self):
        text = await render_chart([float(i) for i in range(60)], size=(30, 5), scale=True)
        lines = text.split("\n")
        assert lines[0][-3:].strip() == "59"  # max
        assert lines[-1][-3:].strip() == "0"  # baseline zero


def _plot_width(line: str) -> int:
    """Width of the leading braille run (the plot area) of a rendered line."""
    pw = 0
    for ch in line:
        if 0x2800 <= ord(ch) <= 0x28FF:
            pw += 1
        else:
            break
    return pw


class TestBrailleChartScaleGap:
    """``scale_gap`` (opt-in): >= 1 blank char between the plot's right edge
    and the vertical scale labels — purely visual separation."""

    @pytest.mark.asyncio
    async def test_gap_holds_when_label_fills_its_column(self):
        # a 6-char label ("524.3k") exactly fills a 6-column label field;
        # without the gap it would sit directly against the rightmost dots
        text = await render_chart([524288.0], size=(60, 5), scale=True,
                                  scale_width=6, scale_gap=True)
        lines = text.split("\n")
        for line in lines:
            pw = _plot_width(line)
            assert line[pw] == " ", f"no gap before the label: {line!r}"
        top = next(l for l in lines if l.rstrip().endswith("524.3k"))
        assert top.endswith(" 524.3k")
        # exactly one blank char separates plot from label here
        assert 0x2800 <= ord(top[-8]) <= 0x28FF

    @pytest.mark.asyncio
    async def test_default_off_keeps_previous_layout(self):
        # the default (Overview-style) layout is untouched: the label field
        # starts immediately after the plot when it fills the whole column
        text = await render_chart([524288.0], size=(60, 5), scale=True, scale_width=6)
        top = next(l for l in text.split("\n") if l.rstrip().endswith("524.3k"))
        idx = top.rindex("524.3k")
        assert 0x2800 <= ord(top[idx - 1]) <= 0x28FF  # label touches the plot

    @pytest.mark.asyncio
    async def test_gap_costs_exactly_one_plot_column(self):
        series = [float(i) for i in range(10)]
        off = await render_chart(series, size=(60, 5), scale=True, scale_width=6)
        on = await render_chart(series, size=(60, 5), scale=True, scale_width=6,
                                scale_gap=True)
        assert _plot_width(off.split("\n")[0]) - _plot_width(on.split("\n")[0]) == 1

    @pytest.mark.asyncio
    async def test_gap_keeps_sample_positions_from_right_edge(self):
        # stable_columns: one dot column per sample, newest at the right edge.
        # The gap narrows the plot by one braille cell, so every column shifts
        # left by exactly two dot columns — widths and relative positions hold.
        series = [1.0, 5.0, 2.0]
        off = await render_chart(series, size=(60, 5), scale=True, scale_width=6,
                                 stable_columns=True)
        on = await render_chart(series, size=(60, 5), scale=True, scale_width=6,
                                scale_gap=True, stable_columns=True)

        def cols_above_base(text: str) -> list[int]:
            lines = text.split("\n")
            pw = _plot_width(lines[0])
            grid = [[0] * (pw * 2) for _ in range(len(lines) * 4)]
            left = (0x01, 0x02, 0x04, 0x40)
            right = (0x08, 0x10, 0x20, 0x80)
            for ry, line in enumerate(lines):
                for cx in range(pw):
                    bits = ord(line[cx]) - 0x2800
                    for dy in range(4):
                        if bits & left[dy]:
                            grid[ry * 4 + dy][cx * 2] = 1
                        if bits & right[dy]:
                            grid[ry * 4 + dy][cx * 2 + 1] = 1
            base = len(grid) - 1
            return [c for c in range(pw * 2) if any(grid[r][c] for r in range(base))]

        c_off, c_on = cols_above_base(off), cols_above_base(on)
        assert len(c_off) == len(c_on) == 3  # one dot column per sample
        assert all(a - b == 2 for a, b in zip(c_off, c_on))  # one-cell shift


class TestGaugeBarAlignment:
    @pytest.mark.asyncio
    async def test_bars_start_and_end_at_same_column(self):
        """With fixed label/value widths, gauges of different value lengths
        share the exact same bar columns."""
        app = _gauge_app(count=3, label_width=5, value_width=15)
        async with app.run_test(size=(60, 5)) as pilot:
            await pilot.pause()
            gauges = list(app.query(GaugeBar))
            gauges[0].set(0.97, value_text="97%")
            gauges[1].set(0.95, value_text="30.4/31.9 GiB")
            gauges[2].set(0.88, value_text="204/230 W")
            await pilot.pause()
            lines = [g.render().plain for g in gauges]
            spans = [bar_span(t) for t in lines]
            assert spans[0] == spans[1] == spans[2], lines

    @pytest.mark.asyncio
    async def test_value_length_does_not_change_bar_width(self):
        app = _gauge_app(count=1, label_width=5, value_width=15)
        async with app.run_test(size=(60, 3)) as pilot:
            await pilot.pause()
            g = app.query_one("#g0", GaugeBar)
            g.set(0.5, value_text="x")
            short = g.render().plain
            g.set(0.5, value_text="99.0/125.6 GiB and then some")
            long_ = g.render().plain
            assert bar_span(short) == bar_span(long_)
            # value is right-aligned in its column and truncated to fit
            assert long_.rstrip().endswith("99.0/125.6 GiB")

    @pytest.mark.asyncio
    async def test_none_renders_dashed_track_and_dash(self):
        app = _gauge_app(count=1, label_width=5, value_width=15)
        async with app.run_test(size=(60, 3)) as pilot:
            await pilot.pause()
            g = app.query_one("#g0", GaugeBar)
            g.set(None)
            line = g.render().plain
            assert "┄" in line and "—" in line
            assert "━" not in line  # no solid bar for an unavailable value

    @pytest.mark.asyncio
    async def test_content_sized_fallback_still_works(self):
        """Without fixed widths: label flush left, value flush right, bar between."""
        app = _gauge_app(count=1)
        async with app.run_test(size=(60, 3)) as pilot:
            await pilot.pause()
            g = app.query_one("#g0", GaugeBar)
            g.set(0.42)
            line = g.render().plain
            assert line.startswith("G ")  # label at the panel's left edge (col 1)
            assert "42%" in line
            assert line.rstrip().endswith("42%")  # value flush right
            assert "━" in line

# Exact colour assignments from the revision spec (Catppuccin Mocha).
SPEC_MOCHA = {
    "decode": "#a6e3a1",
    "prefill": "#89b4fa",
    "gpu_util": "#cba6f7",
    "vram": "#89b4fa",
    "ram": "#94e2d5",
    "power": "#fab387",
    "context": "#89b4fa",
    "conversation_cache": "#cba6f7",
    "expert_cache": "#94e2d5",
}


class TestThinBarStyle:
    """btop-style centred bars: filled and track share the same glyph (━, same
    thickness and vertical position), the metric colour marks the filled part,
    Surface1 the track, and 0 % / partial / 100 % / unavailable all render
    correctly."""

    @pytest.mark.asyncio
    async def test_filled_and_track_share_the_same_glyph(self):
        app = _gauge_app(
            count=1, label_width=5, value_width=15,
            color_var=SEMANTIC_COLORS["gpu_util"],
        )
        async with app.run_test(size=(60, 3)) as pilot:
            await pilot.pause()
            g = app.query_one("#g0", GaugeBar)
            g.set(0.5, value_text="50%")
            line = g.render().plain
            # only the centred horizontal bar ━ — no full/half blocks of any height
            assert "█" not in line and "░" not in line and "▀" not in line and "▄" not in line
            assert line.count("━") == 38  # bar_width = 60 - (5+1) - (15+1)

    @pytest.mark.asyncio
    async def test_zero_percent_renders_empty_track(self):
        app = _gauge_app(
            count=1, label_width=5, value_width=15,
            color_var=SEMANTIC_COLORS["gpu_util"],
        )
        async with app.run_test(size=(60, 3)) as pilot:
            await pilot.pause()
            g = app.query_one("#g0", GaugeBar)
            g.set(0.0, value_text="0%")
            text = g.render()
            runs = bar_runs(text)
            assert sum(n for n, _ in runs) == 38
            assert all(TRACK in style for _, style in runs)  # all Surface1
            assert "0%" in text.plain

    @pytest.mark.asyncio
    async def test_partial_fill_metric_colour_then_track(self):
        app = _gauge_app(
            count=1, label_width=5, value_width=15,
            color_var=SEMANTIC_COLORS["gpu_util"],
        )
        async with app.run_test(size=(60, 3)) as pilot:
            await pilot.pause()
            g = app.query_one("#g0", GaugeBar)
            g.set(0.5, value_text="50%")
            runs = bar_runs(g.render())
            assert runs[0] == (19, MOCHA["mauve"])  # round(0.5 * 38) filled
            assert runs[1] == (19, TRACK)  # remainder is the Surface1 track

    @pytest.mark.asyncio
    async def test_full_fill_is_all_metric_colour(self):
        app = _gauge_app(
            count=1, label_width=5, value_width=15,
            color_var=SEMANTIC_COLORS["gpu_util"],
        )
        async with app.run_test(size=(60, 3)) as pilot:
            await pilot.pause()
            g = app.query_one("#g0", GaugeBar)
            g.set(1.0, value_text="100%")
            runs = bar_runs(g.render())
            assert sum(n for n, _ in runs) == 38
            assert all(MOCHA["mauve"] in style for _, style in runs)

    @pytest.mark.asyncio
    async def test_track_colour_is_surface1(self):
        app = _gauge_app(
            count=1, label_width=5, value_width=15,
            color_var=SEMANTIC_COLORS["expert_cache"],
        )
        async with app.run_test(size=(60, 3)) as pilot:
            await pilot.pause()
            g = app.query_one("#g0", GaugeBar)
            g.set(0.25, value_text="25%")
            runs = bar_runs(g.render())
            # second run (the empty part) is Surface1 in every theme
            assert runs[1][1] == TRACK


class TestSemanticColors:
    """The single semantic colour source in themes.py, verified for both
    Catppuccin themes against the revision spec."""

    def test_mocha_matches_spec_table(self):
        for key, hex_value in SPEC_MOCHA.items():
            assert semantic_color(MOCHA, key) == hex_value, key

    def test_macchiato_uses_official_shades(self):
        assert semantic_color(MACCHIATO, "decode") == MACCHIATO["green"] == "#a6da95"
        assert semantic_color(MACCHIATO, "prefill") == MACCHIATO["blue"] == "#8aadf4"
        assert semantic_color(MACCHIATO, "gpu_util") == MACCHIATO["mauve"] == "#c6a0f6"
        assert semantic_color(MACCHIATO, "vram") == MACCHIATO["blue"]
        assert semantic_color(MACCHIATO, "ram") == MACCHIATO["teal"] == "#8bd5ca"
        assert semantic_color(MACCHIATO, "power") == MACCHIATO["peach"] == "#f5a97f"
        assert semantic_color(MACCHIATO, "context") == MACCHIATO["blue"]
        assert semantic_color(MACCHIATO, "conversation_cache") == MACCHIATO["mauve"]
        assert semantic_color(MACCHIATO, "expert_cache") == MACCHIATO["teal"]

    def test_every_metric_key_exists_in_both_themes(self):
        for key in SPEC_MOCHA:
            var = SEMANTIC_COLORS[key]
            assert var in MOCHA and var in MACCHIATO, key

    def test_non_hex_values_fall_back_to_mocha(self):
        # robustness: placeholder / non-colour values never leak into the UI
        assert semantic_color({"text": "auto 87%"}, "text") == MOCHA["text"]
        assert semantic_color(None, "decode") == MOCHA["green"]


class TestChartStableScale:
    """A provided ``scale_max`` fixes the vertical axis (peak hold), so the
    scale stops jumping as the data maximum moves."""

    @pytest.mark.asyncio
    async def test_stable_scale_shows_max_mid_zero_for_all_zero_data(self):
        # all-zero data but a configured max of 200 -> 200 / 100 / 0, not 0/0/0
        text = await render_chart([0.0] * 30, size=(30, 5), scale=True, scale_max=200)
        lines = text.split("\n")
        assert lines[0].endswith("200")  # configured maximum
        assert lines[2].endswith("100")  # midpoint
        assert lines[-1].endswith("0")  # zero baseline

    @pytest.mark.asyncio
    async def test_scale_labels_stable_across_data_changes(self):
        # the same scale_max yields the same axis regardless of the data max
        low = await render_chart([50.0] * 30, size=(30, 5), scale=True, scale_max=200)
        high = await render_chart([180.0] * 30, size=(30, 5), scale=True, scale_max=200)
        lo_lines, hi_lines = low.split("\n"), high.split("\n")
        assert lo_lines[0].endswith("200") and hi_lines[0].endswith("200")
        assert lo_lines[-1].endswith("0") and hi_lines[-1].endswith("0")

    @pytest.mark.asyncio
    async def test_values_plot_against_fixed_max_not_chart_height(self):
        # 50 on a 0..200 scale reaches only ~25% height, so the top rows stay
        # blank (auto-scaling 50..50 would fill the whole chart).
        text = await render_chart([50.0] * 30, size=(30, 5), scale=True, scale_max=200)
        lines = text.split("\n")
        plot = 30 - 4  # scale_w = 4 for "200"
        assert all(lines[0][c] == BLANK for c in range(plot))  # top blank
        assert any(lines[-1][c] != BLANK for c in range(plot))  # baseline filled


# ---------------------------------------------------------------------------
# PREFILL rendering aids: minimum positive height + stable dot columns.
# Widths are measured in *braille dot columns* (each terminal character holds
# two dot columns), the unit in which a spike moves and resizes on screen.
# ---------------------------------------------------------------------------

_BRAILLE_BASE = 0x2800
_LEFT_DOTS = (0x01, 0x02, 0x04, 0x40)   # per braille row dy 0..3, left half
_RIGHT_DOTS = (0x08, 0x10, 0x20, 0x80)  # per braille row dy 0..3, right half


def dot_grid(text: str) -> list[list[int]]:
    """Decode a rendered chart (no scale labels) into ``grid[row][dot_col]``.

    ``row`` counts braille dot rows (4 per terminal line), ``dot_col`` counts
    dot columns (2 per terminal character) — the real on-screen geometry.
    """
    lines = text.split("\n")
    plot_w = len(lines[0])
    grid = [[0] * (plot_w * 2) for _ in range(len(lines) * 4)]
    for ry, line in enumerate(lines):
        for cx in range(plot_w):
            bits = ord(line[cx]) - _BRAILLE_BASE
            for dy in range(4):
                if bits & _LEFT_DOTS[dy]:
                    grid[ry * 4 + dy][cx * 2] = 1
                if bits & _RIGHT_DOTS[dy]:
                    grid[ry * 4 + dy][cx * 2 + 1] = 1
    return grid


def above_baseline(grid: list[list[int]]) -> list[int]:
    """Dot columns carrying at least one dot *above* the zero-axis row.

    The bottom braille row is the graphical zero axis (a base, not data), so
    it is excluded here — these columns are the visible activity.
    """
    base = len(grid) - 1
    return [c for c in range(len(grid[0])) if any(grid[r][c] for r in range(base))]


def col_runs(columns: list[int]) -> list[list[int]]:
    """Group dot columns into contiguous runs — each run is one column width."""
    runs: list[list[int]] = []
    for c in columns:
        if runs and c == runs[-1][-1] + 1:
            runs[-1].append(c)
        else:
            runs.append([c])
    return runs


# Geometry used below: size (40, 6) with scale=False -> plot_w=40, so
# cols = 80 dot columns and rows = 24 braille dot rows.
GEOM_COLS = 80
GEOM_ROWS = 24


class TestPrefillMinPositiveHeight:
    """``min_positive_height``: a *positive* sample whose height would round
    onto the zero axis still shows one dot above it. Rendering aid only —
    values, statistics, the scale and the axis itself are untouched."""

    SERIES_TINY = [0.0] * 59 + [50.0]  # 50 of a 0..3000 scale rounds to the axis

    @pytest.mark.asyncio
    async def test_true_zero_gets_nothing_above_the_axis(self):
        text = await render_chart(
            [0.0] * 60, size=(40, 6), scale_max=3000,
            min_positive_height=True, axis_baseline=True,
        )
        grid = dot_grid(text)
        assert above_baseline(grid) == [], "zero must stay exactly on the axis"
        # the persistent zero axis is still drawn across the full width
        assert all(grid[-1]), "zero baseline row must remain"

    @pytest.mark.asyncio
    async def test_tiny_positive_rounding_to_zero_gets_one_dot(self):
        text = await render_chart(
            self.SERIES_TINY, size=(40, 6), scale_max=3000,
            min_positive_height=True, axis_baseline=True,
        )
        grid = dot_grid(text)
        # exactly one dot column of activity (the newest sample, right edge),
        # exactly ONE dot above the axis — nothing higher
        assert above_baseline(grid) == [GEOM_COLS - 1]
        col = GEOM_COLS - 1
        above = [r for r in range(GEOM_ROWS - 1) if grid[r][col]]
        assert above == [GEOM_ROWS - 2], "exactly one dot row above the axis"

    @pytest.mark.asyncio
    async def test_flag_off_keeps_rounding_to_axis(self):
        """Default charts (Decode/Hardware) keep the old behaviour: a value
        that rounds onto the axis draws nothing above it."""
        text = await render_chart(
            self.SERIES_TINY, size=(40, 6), scale_max=3000, axis_baseline=True,
        )
        assert above_baseline(dot_grid(text)) == []

    @pytest.mark.asyncio
    async def test_normal_and_high_values_stay_proportional(self):
        """The aid never changes heights that do not round to the axis: the
        grid with and without the flag is identical for real values."""
        for value in (1500.0, 3000.0, 730.0):
            series = [0.0] * 59 + [value]
            with_flag = dot_grid(await render_chart(
                series, size=(40, 6), scale_max=3000,
                min_positive_height=True, axis_baseline=True,
            ))
            without = dot_grid(await render_chart(
                series, size=(40, 6), scale_max=3000, axis_baseline=True,
            ))
            assert with_flag == without, f"value {value} must render unchanged"
        # 3000 of 3000 still reaches the very top (proportional, not boosted)
        full = dot_grid(await render_chart(
            [0.0] * 59 + [3000.0], size=(40, 6), scale_max=3000,
            min_positive_height=True, axis_baseline=True,
        ))
        assert full[0][GEOM_COLS - 1], "highest value reaches the top row"

    @pytest.mark.asyncio
    async def test_zero_and_missing_samples_never_get_boosted(self):
        series = [0.0] * 30 + [None] * 10 + [0.0] * 19 + [50.0]
        text = await render_chart(
            series, size=(40, 6), scale_max=3000,
            min_positive_height=True, axis_baseline=True,
        )
        grid = dot_grid(text)
        # only the positive sample shows above the axis; 0.0 and None stay put
        assert above_baseline(grid) == [GEOM_COLS - 1]

    @pytest.mark.asyncio
    async def test_rendering_preserves_series_and_scale(self):
        """The aid is render-time only: the stored series and the scale max
        (and therefore every measured value / statistic) are untouched."""
        series = list(self.SERIES_TINY)
        app = _chart_app(min_positive_height=True)
        async with app.run_test(size=(40, 6)) as pilot:
            await pilot.pause()
            chart = app.query_one("#c", BrailleChart)
            chart.set_series(series, scale_max=3000)
            await pilot.pause()
            chart.render()
            await pilot.pause()
            assert chart._series == series, "stored series must not change"
            assert chart._scale_max == 3000, "scale maximum must not change"


class TestPrefillStableColumns:
    """``stable_columns``: one dot column per sample on a fixed right-aligned
    grid, so an isolated historical sample only translates left — its width
    never spontaneously changes (the spread mapping re-quantised it between
    1 and 2 dot columns as the history scrolled)."""

    @staticmethod
    def _spike_series(pos: int, value: float = 487.0, n: int = 60) -> list:
        return [0.0] * pos + [value] + [0.0] * (n - 1 - pos)

    @pytest.mark.asyncio
    async def test_isolated_sample_width_stable_across_shifts(self):
        """An isolated sample keeps exactly one dot-column width while it
        scrolls left, moving in whole dot-column steps (no 1→2→1 oscillation)."""
        widths, positions = [], []
        for pos in range(59, 43, -1):  # the spike ages: newest -> older
            text = await render_chart(
                self._spike_series(pos), size=(40, 6), scale_max=3000,
                stable_columns=True, axis_baseline=True,
            )
            cols = above_baseline(dot_grid(text))
            runs = col_runs(cols)
            assert len(runs) == 1, f"spike at {pos} must be one column, got {runs}"
            widths.append(len(runs[0]))
            positions.append(runs[0][0])
        assert widths == [1] * len(widths), f"width oscillated: {widths}"
        # newest sample sits at the right edge; each age step shifts left by
        # exactly one dot column
        assert positions == [GEOM_COLS - 1 - (59 - pos) for pos in range(59, 43, -1)]

    @pytest.mark.asyncio
    async def test_width_identical_for_tiny_and_tall_samples(self):
        """A tall column and a tiny column are the same width: the aid never
        widens anything artificially."""
        grids = []
        for value in (45.0, 487.0, 3000.0):
            text = await render_chart(
                self._spike_series(50, value), size=(40, 6), scale_max=3000,
                min_positive_height=True, stable_columns=True, axis_baseline=True,
            )
            grids.append(above_baseline(dot_grid(text)))
        assert all(len(g) == 1 for g in grids), f"widths differ: {grids}"
        assert len({g[0] for g in grids}) == 1, "column position must not depend on value"

    @pytest.mark.asyncio
    async def test_two_isolated_samples_keep_real_gap(self):
        """Two activities separated by an idle interval render as two single
        columns with an axis-only stretch between them (no smoothing, no
        interpolation across the inactive interval)."""
        series = self._spike_series(50)
        series[59] = 487.0
        text = await render_chart(
            series, size=(40, 6), scale_max=3000,
            stable_columns=True, axis_baseline=True,
        )
        grid = dot_grid(text)
        runs = col_runs(above_baseline(grid))
        assert [len(r) for r in runs] == [1, 1], f"expected two single columns: {runs}"
        # the gap between them is real: axis only, nothing above it
        gap = range(runs[0][-1] + 1, runs[1][0])
        assert all(grid[-1][c] for c in gap), "axis stays continuous over the gap"
        assert not any(grid[r][c] for r in range(GEOM_ROWS - 1) for c in gap)

    @pytest.mark.asyncio
    async def test_contiguous_activity_spans_exact_columns(self):
        """k consecutive active samples span exactly k dot columns — the true
        activity length, neither widened nor compressed."""
        for k in (1, 3, 5, 12):
            series = [0.0] * (60 - k) + [200.0] * k
            text = await render_chart(
                series, size=(40, 6), scale_max=3000,
                stable_columns=True, axis_baseline=True,
            )
            runs = col_runs(above_baseline(dot_grid(text)))
            assert len(runs) == 1 and len(runs[0]) == k, f"k={k}: {runs}"
            assert runs[0][-1] == GEOM_COLS - 1, "run must end at the newest sample"

    @pytest.mark.asyncio
    async def test_shifts_cross_character_boundaries_stably(self):
        """A column moving across a terminal-character boundary (two dot
        columns share one braille character) keeps its one-dot width."""
        cols_seen = []
        for pos in (59, 58, 57, 56):  # crosses char cells 39 -> 38 -> ...
            text = await render_chart(
                self._spike_series(pos), size=(40, 6), scale_max=3000,
                stable_columns=True, axis_baseline=True,
            )
            cols = above_baseline(dot_grid(text))
            assert len(cols) == 1, f"pos {pos}: width changed {cols}"
            cols_seen.append(cols[0])
        # whole-dot-column steps, even where the character cell changes
        assert cols_seen == [GEOM_COLS - 1 - d for d in range(4)]
        chars = {c // 2 for c in cols_seen}
        assert len(chars) > 1, "test must actually cross a character boundary"

    @pytest.mark.asyncio
    async def test_resize_keeps_one_column_per_sample(self):
        """After a terminal resize the grid rebuilds: still one dot column per
        sample, newest still at the right edge."""
        for width in (40, 60):
            cols = width * 2
            text = await render_chart(
                self._spike_series(59), size=(width, 6), scale_max=3000,
                stable_columns=True, axis_baseline=True,
            )
            run_cols = above_baseline(dot_grid(text))
            assert run_cols == [cols - 1], f"width {width}: {run_cols}"

    @pytest.mark.asyncio
    async def test_axis_baseline_continuous_over_gaps_and_left_area(self):
        """The graphical zero axis runs across the whole plot — including the
        area left of the sample window and None gaps — without ever adding
        dots above itself."""
        series = [0.0] * 30 + [None] * 10 + [0.0] * 20
        text = await render_chart(
            series, size=(40, 6),
            stable_columns=True, axis_baseline=True,
        )
        grid = dot_grid(text)
        assert all(grid[-1]), "axis must be one continuous line"
        assert above_baseline(grid) == [], "axis alone draws nothing above itself"

    @pytest.mark.asyncio
    async def test_more_samples_than_columns_keeps_newest_window(self):
        """With more samples than dot columns the stable grid degrades to the
        window: the newest ``cols`` samples, one per column."""
        # oldest samples must fall out of the window
        old_only = [1.0] * 20 + [0.0] * 80
        text = await render_chart(
            old_only, size=(40, 6), stable_columns=True, axis_baseline=True,
        )
        assert above_baseline(dot_grid(text)) == [], "oldest samples must scroll out"
        # newest window fills every column
        recent = [0.0] * 20 + [1.0] * 80
        text = await render_chart(
            recent, size=(40, 6), stable_columns=True, axis_baseline=True,
        )
        cols = above_baseline(dot_grid(text))
        assert cols == list(range(GEOM_COLS)), "newest window fills all columns"
