"""Hardware screen — larger historical charts from the server's telemetry.

Charts use the server-provided ``history`` arrays (x-axis = sample index, not
seconds — the server samples ~1 s while active and backs off when idle, so no
fixed time axis is assumed). This screen may scroll; only the Overview is
required to fit without scrolling.
"""

from __future__ import annotations

from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Static

from .. import derived as d
from ..state import MonitorState
from ..themes import SEMANTIC_COLORS as SEM
from ..widgets import BrailleChart, Panel
from .base import ViewBase

# (history key, panel title, semantic colour key, baseline_zero, unit formatter)
# The semantic key drives both the chart colour and the panel-title class
# (``.pt-<key>``); keys without a generated title rule keep the neutral
# lavender default.
HW_CHARTS = [
    ("gpu_util", "GPU UTILIZATION %", "gpu_util", True, lambda v: d.fmt_num(v, 0) + "%"),
    ("gpu_mem_used", "GPU MEMORY", "vram", False, lambda v: d.fmt_bytes(int(v)) if v is not None else d.NA),
    ("gpu_temp", "GPU TEMP °C", "heading_neutral", False, lambda v: d.fmt_num(v, 0) + "°C"),
    ("gpu_power", "GPU POWER W", "power", False, lambda v: d.fmt_num(v, 0) + " W"),
    ("cpu", "CPU %", "heading_neutral", True, lambda v: d.fmt_num(v, 0) + "%"),
    ("ram_used", "SYSTEM MEMORY", "ram", False, lambda v: d.fmt_bytes(int(v)) if v is not None else d.NA),
    ("disk_read_mb", "DISK READ MB/s", "heading_neutral", True, lambda v: d.fmt_num(v, 1)),
    ("tok_s", "DECODE tok/s", "decode", True, lambda v: d.fmt_num(v, 0)),
]


class HardwareView(ViewBase):
    NAV_KEY = "4"

    def compose(self):
        with VerticalScroll(id="hw-body"):
            with Panel("SYSTEM", id="hw-static"):
                yield Static("", id="hw-static-line", classes="ov-dim")
                yield Static("", id="hw-pcie-line", classes="ov-dim")
            with Horizontal(id="hw-row1"):
                yield from self._chart_panel("gpu_util", "GPU UTILIZATION %", "gpu_util")
                yield from self._chart_panel("gpu_mem_used", "GPU MEMORY", "vram")
            with Horizontal(id="hw-row2"):
                yield from self._chart_panel("gpu_temp", "GPU TEMP °C", "heading_neutral")
                yield from self._chart_panel("gpu_power", "GPU POWER W", "power")
            with Horizontal(id="hw-row3"):
                yield from self._chart_panel("cpu", "CPU %", "heading_neutral")
                yield from self._chart_panel("ram_used", "SYSTEM MEMORY", "ram")
            with Horizontal(id="hw-row4"):
                yield from self._chart_panel("disk_read_mb", "DISK READ MB/s", "heading_neutral")
                yield from self._chart_panel("tok_s", "DECODE tok/s", "decode")

    def _chart_panel(self, key: str, title: str, color_sem: str):
        # ``pt-<key>`` resolves to the metric colour when a rule was generated
        # for it; otherwise the panel keeps its neutral lavender title.
        with Panel(title, classes=f"pt-{color_sem}", id=f"hw-panel-{key}"):
            yield Static("", id=f"hw-val-{key}", classes="ov-value")
            yield BrailleChart(
                color_var=SEM[color_sem],
                id=f"hw-chart-{key}",
                scale=True,
                # Every hardware chart is drawn from a zero baseline up to a
                # meaningful maximum (100 %, the real capacity, the power
                # limit, …) so a near-full gauge reads as near-full height.
                baseline_zero=True,
            )

    def _chart_scale(self, key: str, snap, session):
        """Stable vertical maximum for one hardware chart.

        Capacity-style metrics (memory, power) use the *real* limit read from
        the API so the plotted height matches the used/total ratio; util and
        temperature use a fixed 0–100 reference (the chart still expands — and
        never hides a value — if the data exceeds it); disk read and decode use
        the adaptive peak-hold scale (decode shares the Overview scale).
        """
        hw = snap.hardware
        held = session.scale_max(key) if session else None
        gib = 1024 ** 3
        if key in ("gpu_util", "cpu"):
            return 100.0
        if key == "gpu_temp":
            return 100.0  # default reference; BrailleChart grows past it if needed
        if key == "gpu_mem_used":
            # plotted in GiB (see update_body) -> scale in GiB too
            if hw.gpu_mem_total:
                return hw.gpu_mem_total / gib
            return held / gib if held else None
        if key == "ram_used":
            if hw.ram_total:
                return hw.ram_total / gib
            return held / gib if held else None
        if key == "gpu_power":
            return float(hw.gpu_power_limit) if hw.gpu_power_limit else held
        # disk_read_mb, tok_s — adaptive peak hold (tok_s shared with Overview)
        return held

    def update_body(self, state: MonitorState) -> None:
        snap = state.snapshot
        static_line = self.query_one("#hw-static-line", Static)
        pcie_line = self.query_one("#hw-pcie-line", Static)
        if snap is None:
            static_line.update("—")
            pcie_line.update("")
            return
        st = snap.hardware_static
        hw = snap.hardware
        parts = []
        if st.gpu_name:
            parts.append(st.gpu_name)
        if st.cpu_name:
            parts.append(st.cpu_name)
        if st.cores:
            parts.append(f"{st.cores}c/{st.threads}t")
        static_line.update(" · ".join(parts) if parts else "—")
        pcie_parts = []
        if hw.gpu_pcie_gen is not None:
            gmax = f"/{hw.gpu_pcie_gen_max}" if hw.gpu_pcie_gen_max else ""
            pcie_parts.append(f"PCIe gen {hw.gpu_pcie_gen}{gmax} x{hw.gpu_pcie_width or '?'}")
        if hw.gpu_pcie_rx_mb is not None:
            pcie_parts.append(f"RX {d.fmt_num(hw.gpu_pcie_rx_mb, 1)} MB/s")
        if hw.gpu_pcie_tx_mb is not None:
            pcie_parts.append(f"TX {d.fmt_num(hw.gpu_pcie_tx_mb, 1)} MB/s")
        if hw.disk_read_mb is not None or hw.disk_write_mb is not None:
            pcie_parts.append(
                f"disk R {d.fmt_num(hw.disk_read_mb, 1)} / W {d.fmt_num(hw.disk_write_mb, 1)} MB/s"
            )
        pcie_line.update(" · ".join(pcie_parts) if pcie_parts else "PCIe/disk: —")

        history = snap.history
        session = state.session
        gib = 1024 ** 3
        for key, title, color, _bz, fmt in HW_CHARTS:
            series = history.get(key, [])
            scale_max = self._chart_scale(key, snap, session)
            chart = self.query_one(f"#hw-chart-{key}", BrailleChart)
            val = self.query_one(f"#hw-val-{key}", Static)
            current = getattr(hw, self._hw_attr(key), None)
            if key in ("gpu_mem_used", "ram_used"):
                # Plot memory in GiB so the axis reads in the same unit as the
                # used/total value; the height then matches used/total directly.
                total = hw.gpu_mem_total if key == "gpu_mem_used" else hw.ram_total
                chart.set_series(
                    [v / gib if v is not None else None for v in series],
                    scale_max=scale_max,
                )
                if current is not None and total:
                    val.update(d.fmt_bytes_pair(current, total))
                elif current is not None:
                    val.update(d.fmt_bytes(current))
                elif series:
                    lastv = next((v for v in reversed(series) if v is not None), None)
                    val.update(
                        (d.fmt_bytes(int(lastv)) if lastv is not None else d.NA) + " (last)"
                    )
                else:
                    val.update(d.NA)
                continue
            chart.set_series(series, scale_max=scale_max)
            if current is not None:
                val.update(fmt(current))
            elif series:
                lastv = next((v for v in reversed(series) if v is not None), None)
                val.update((fmt(lastv) if lastv is not None else d.NA) + " (last)")
            else:
                val.update(d.NA)

    @staticmethod
    def _hw_attr(key: str) -> str:
        return {
            "gpu_util": "gpu_util",
            "gpu_mem_used": "gpu_mem_used",
            "gpu_temp": "gpu_temp",
            "gpu_power": "gpu_power",
            "cpu": "cpu",
            "ram_used": "ram_used",
            "disk_read_mb": "disk_read_mb",
            "tok_s": "tok_s",
        }[key]