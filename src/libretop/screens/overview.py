"""Overview screen — the primary 102×50 dashboard.

Layout (top to bottom):

* DECODE | PREFILL — braille charts with current/last values. Both are
  continuous server timelines that scroll in every state. The PREFILL chart
  additionally folds in the measured speed of completed requests whose short
  prefill the server's ~1 Hz gauge sampling missed, backfilled at their
  estimated timeline position.
* HARDWARE | ACTIVE CONTEXT — gauges and live request context
* CONVERSATION CACHE | EXPERT CACHE — cache occupancy, independent metrics
* RECENT REQUESTS — table that fills the remaining vertical space

Adaptive behaviour is driven by the screen breakpoint classes (``-w-*`` and
``-h-*``) set by the app; see ``app.py``.
"""

from __future__ import annotations

from rich.text import Text
from textual.containers import Horizontal, Vertical
from textual.widgets import DataTable, Static

from .. import derived as d
from ..state import MonitorState
from ..themes import SEMANTIC_COLORS as SEM
from ..widgets import BrailleChart, GaugeBar, KvRow, Panel, SlotStrip, _resolve_color
from .base import ViewBase

# Recent-requests table columns. Each column has a key, header and content
# width; numeric cells are right-aligned by padding to the column width.
# DataTable renders each column as ``width + 2 * cell_padding`` (cell_padding
# defaults to 1), so the effective row width is ``sum(widths) + 2 * n_cols``.
# Tiers pick the columns that fit the available horizontal space, so the extra
# metrics (Prefill, Expert, MTP, TTFT) appear on wide terminals and are
# dropped automatically on narrow ones.
OV_COLUMN_DEFS = {
    "time": ("Time", 8),
    "status": ("Finish", 6),
    "prompt": ("Prompt", 6),
    "reuse": ("Reuse", 6),
    "output": ("Output", 6),
    "toks": ("tok/s", 6),
    "prefill": ("Prefill", 7),
    "expert": ("Expert", 6),
    "mtp": ("MTP", 6),
    "ttft": ("TTFT", 5),
    "dur": ("Dur", 6),
}

OV_CORE = ["time", "status", "prompt", "reuse", "output", "toks", "dur"]
OV_MID = ["time", "status", "prompt", "reuse", "output", "toks", "prefill", "expert", "dur"]
OV_FULL = ["time", "status", "prompt", "reuse", "output", "toks", "prefill", "expert", "mtp", "ttft", "dur"]
OV_MINIMAL = ["time", "status", "output", "toks", "dur"]

# terminal-width thresholds for the column tiers (content width = W - 4;
# effective row width = sum(widths) + 2 * n_cols because cell_padding = 1)
OV_TIER_WIDE = 96  # >= : full set            (effective 90 <= 92)
OV_TIER_MID = 80  # >= : + Prefill, Expert   (effective 75 <= 76)
OV_TIER_CORE = 64  # >= : core columns        (effective 58 <= 60)
OV_TIER_MIN = 46  # >= : minimal columns     (effective 42 <= 42)

FINISH_COLORS = {
    "stop": "green",
    "length": "yellow",
    "error": "red",
    "cancel": "peach",
    "disconnect": "peach",
}


def _align(text: str, width: int, right: bool = True) -> str:
    text = text[:width]
    return text.rjust(width) if right else text.ljust(width)


class OverviewView(ViewBase):
    NAV_KEY = "1"

    # -- body construction ----------------------------------------------------

    def compose(self):
        with Vertical(id="ov-content"):
            # -- charts row
            with Horizontal(id="ov-charts"):
                with Panel("DECODE", classes="pt-decode", id="ov-panel-decode"):
                    yield Static("", id="ov-decode-val", classes="ov-value")
                    yield BrailleChart(color_var=SEM["decode"], scale=True, id="ov-decode-chart")
                with Panel("PREFILL", classes="pt-prefill", id="ov-panel-prefill"):
                    yield Static("", id="ov-prefill-val", classes="ov-value")
                    # Prefill rendering aids (see BrailleChart):
                    #  * min_positive_height — a short/low prefill never rounds
                    #    away to the zero axis;
                    #  * stable_columns — one dot column per sample on a fixed
                    #    right-aligned grid, so a historical column keeps its
                    #    width while the graph scrolls left;
                    #  * axis_baseline — the zero axis is drawn as one
                    #    continuous graphical base across the full width.
                    yield BrailleChart(
                        color_var=SEM["prefill"],
                        scale=True,
                        min_positive_height=True,
                        stable_columns=True,
                        axis_baseline=True,
                        id="ov-prefill-chart",
                    )
            # -- hardware + context row
            with Horizontal(id="ov-mid"):
                with Panel("HARDWARE", id="ov-panel-hw"):
                    yield GaugeBar("GPU", color_var=SEM["gpu_util"], label_width=5, value_width=15, id="ov-gpu")
                    yield GaugeBar("VRAM", color_var=SEM["vram"], label_width=5, value_width=15, id="ov-vram")
                    yield GaugeBar("RAM", color_var=SEM["ram"], label_width=5, value_width=15, id="ov-ram")
                    yield GaugeBar("Power", color_var=SEM["power"], label_width=5, value_width=15, id="ov-power")
                    yield Static("", id="ov-hw-stats", classes="ov-dim")
                with Panel("ACTIVE CONTEXT", classes="pt-context", id="ov-panel-ctx"):
                    yield Static("", id="ov-ctx-tokens", classes="ov-value")
                    yield GaugeBar("ctx", color_var=SEM["context"], id="ov-ctx-bar")
                    yield KvRow("Prefix reuse", id="ov-ctx-reuse")
                    yield KvRow("MTP acc (last)", id="ov-ctx-mtp")
                    yield Static("", id="ov-ctx-gen", classes="ov-dim")
            # -- caches row
            with Horizontal(id="ov-caches"):
                with Panel("CONVERSATION CACHE", classes="pt-conversation_cache", id="ov-panel-cc"):
                    yield Static("", id="ov-cc-mem", classes="ov-value")
                    yield GaugeBar("budget", color_var=SEM["conversation_cache"], id="ov-cc-bar")
                    yield SlotStrip("Parked", id="ov-cc-slots")
                    yield Static("", id="ov-cc-counters", classes="ov-dim")
                with Panel("EXPERT CACHE", classes="pt-expert_cache", id="ov-panel-ec"):
                    yield Static("", id="ov-ec-slots", classes="ov-value")
                    yield GaugeBar("covered", color_var=SEM["expert_cache"], id="ov-ec-bar")
                    yield KvRow("Hit rate (last)", id="ov-ec-hit")
                    yield KvRow("Cache size", id="ov-ec-mem")
                    yield KvRow("VRAM free", id="ov-ec-vram")
            # -- recent requests
            with Panel("RECENT REQUESTS", id="ov-panel-requests"):
                # Read-only preview: never takes focus, so the table body stays
                # on the panel's Base background (no focus tint). The full,
                # scrollable/selectable history lives on the Requests screen.
                recent = DataTable(id="ov-table", cursor_type="none", zebra_stripes=False)
                recent.can_focus = False
                yield recent

    # -- data updates -----------------------------------------------------------

    def update_body(self, state: MonitorState) -> None:
        snap = state.snapshot
        if snap is None:
            self._update_empty()
            return

        live = snap.live
        hw = snap.hardware
        engine = snap.engine
        cc = snap.conversation_cache
        session = state.session
        generating = live.state == "generating"
        reading = live.state == "reading"

        # -- DECODE: current speed only while generating; otherwise clearly
        # label the last *finished* request's speed as "last".
        decode_val = self.query_one("#ov-decode-val", Static)
        if generating and live.tok_s is not None:
            mean = (
                f"  ·  mean {d.fmt_num(live.tok_s_mean)}"
                if live.tok_s_mean is not None
                else ""
            )
            decode_val.update(
                self._txt(
                    (f"{d.fmt_num(live.tok_s)} tok/s", "bold " + SEM["decode"]),
                    (mean, SEM["text_secondary"]),
                )
            )
        else:
            last = d.last_decode_tok_s(snap)
            if last is not None:
                decode_val.update(
                    self._txt(
                        ("—", "bold " + SEM["text_secondary"]),
                        (f"  last {d.fmt_num(last)} tok/s", SEM["text_secondary"]),
                    )
                )
            else:
                decode_val.update(self._styled("— tok/s", SEM["text_secondary"]))
        self.query_one("#ov-decode-chart", BrailleChart).set_series(
            snap.history.get("tok_s", []),
            scale_max=session.scale_max("tok_s") if session else None,
        )

        # -- PREFILL: a continuous timeline (the server's prefill gauge history,
        # synchronised with Decode and scrolling in every state) augmented with
        # backfilled short prefills. While reading, show the live gauge speed;
        # otherwise the last *measured* speed (most recent completed request),
        # clearly labelled "last" — never presented as a live value.
        prefill_val = self.query_one("#ov-prefill-val", Static)
        if reading and live.prefill_tok_s_mean is not None:
            prefill_val.update(
                self._txt(
                    (f"{d.fmt_num(live.prefill_tok_s_mean, 0)} tok/s", "bold " + SEM["prefill"])
                )
            )
        else:
            last_prefill = d.last_prefill_tok_s(snap)
            if last_prefill:
                prefill_val.update(
                    self._txt(
                        ("—", "bold " + SEM["text_secondary"]),
                        (f"  last {d.fmt_num(last_prefill, 0)} tok/s", SEM["text_secondary"]),
                    )
                )
            else:
                prefill_val.update(self._styled("— tok/s", SEM["text_secondary"]))
        # The chart plots the server timeline with recent short prefills folded
        # in at their estimated position (session.prefill_series); without a
        # session it falls back to the raw server history.
        self.query_one("#ov-prefill-chart", BrailleChart).set_series(
            session.prefill_series(snap) if session else snap.history.get("prefill_tok_s_mean", []),
            scale_max=session.scale_max("prefill_tok_s_mean") if session else None,
        )

        # -- HARDWARE
        # High utilisation is *not* a warning: local inference normally keeps
        # the GPU busy and VRAM near full, so every gauge keeps its metric's
        # semantic colour (no heat thresholds).
        gpu_frac = (hw.gpu_util / 100.0) if hw.gpu_util is not None else None
        self.query_one("#ov-gpu", GaugeBar).set(
            gpu_frac,
            value_text=d.fmt_pct(gpu_frac, 0) if gpu_frac is not None else d.NA,
        )
        self.query_one("#ov-vram", GaugeBar).set(
            d.gpu_mem_fraction(snap),
            value_text=d.fmt_bytes_pair(hw.gpu_mem_used, hw.gpu_mem_total),
        )
        self.query_one("#ov-ram", GaugeBar).set(
            d.ram_fraction(snap),
            value_text=d.fmt_bytes_pair(hw.ram_used, hw.ram_total),
        )
        self.query_one("#ov-power", GaugeBar).set(
            d.power_fraction(snap),
            value_text=(
                f"{d.fmt_num(hw.gpu_power, 0)}/{d.fmt_num(hw.gpu_power_limit, 0)} W"
                if hw.gpu_power is not None
                else d.NA
            ),
        )
        stats_parts = [
            f"{d.fmt_num(hw.gpu_temp, 0)}°C" if hw.gpu_temp is not None else "—°C",
            f"CPU {d.fmt_num(hw.cpu, 0)}%" if hw.cpu is not None else "CPU —",
        ]
        if hw.gpu_pcie_gen is not None and hw.gpu_pcie_width is not None:
            stats_parts.append(f"PCIe {hw.gpu_pcie_gen} x{hw.gpu_pcie_width}")
        self.query_one("#ov-hw-stats", Static).update(" · ".join(stats_parts))

        # -- ACTIVE CONTEXT
        # While a request runs, show the live context. When idle, fall back to
        # the last *completed* request's context size, clearly labelled "Last
        # request" — it is a historical size, NOT a verified current KV-cache
        # residency, so it must not be presented as live state.
        ctx_tokens = self.query_one("#ov-ctx-tokens", Static)
        prompt_tokens = live.prompt_tokens
        generated = live.generated
        max_ctx = engine.max_context
        ctx_frac = None
        if prompt_tokens is not None:
            used = prompt_tokens + (generated or 0)
            ctx_tokens.update(
                self._txt(
                    (d.fmt_tokens(used), "bold " + SEM["context"]),
                    (f" / {d.fmt_tokens(max_ctx)}", SEM["text_secondary"]),
                )
            )
            ctx_frac = d.safe_div(used, max_ctx)
        else:
            last_req = snap.requests[0] if snap.requests else None
            last_prompt = (
                (last_req.prompt_total or last_req.prompt_tokens) if last_req else None
            )
            last_output = last_req.output_tokens if last_req else None
            if last_req is not None and (last_prompt or last_output):
                used = (last_prompt or 0) + (last_output or 0)
                ctx_tokens.update(
                    self._txt(
                        (d.fmt_tokens(used), SEM["context"]),
                        (f" / {d.fmt_tokens(max_ctx)}", SEM["text_secondary"]),
                        ("  · Last request", SEM["text_secondary"]),
                    )
                )
                ctx_frac = d.safe_div(used, max_ctx)
            else:
                ctx_tokens.update(
                    self._styled(f"— / {d.fmt_tokens(max_ctx)}", SEM["text_secondary"])
                )
        self.query_one("#ov-ctx-bar", GaugeBar).set(
            ctx_frac,
            value_text=d.fmt_pct(ctx_frac, 0) if ctx_frac is not None else d.NA,
        )

        reuse_row = self.query_one("#ov-ctx-reuse", KvRow)
        if reading or generating:
            frac = d.safe_div(live.reused, live.prompt_total)
            reuse_row.set(d.fmt_pct(frac, 2), SEM["text"], label="Prefix reuse")
        else:
            last = snap.requests[0] if snap.requests else None
            frac = d.prefix_reuse_fraction(last) if last else None
            reuse_row.set(
                d.fmt_pct(frac, 2),
                SEM["text_secondary"] if frac is None else SEM["text"],
                label="Prefix reuse (last)",
            )

        mtp_row = self.query_one("#ov-ctx-mtp", KvRow)
        last_acc = d.last_request_mtp_acceptance(snap)
        mtp_row.set(
            d.fmt_pct(last_acc, 2),
            SEM["text_secondary"] if last_acc is None else SEM["text"],
        )

        ctx_gen = self.query_one("#ov-ctx-gen", Static)
        gen_parts = []
        if generated is not None:
            limit = f"/{d.fmt_tokens(live.max_tokens)}" if live.max_tokens else ""
            gen_parts.append(f"gen {d.fmt_tokens(generated)}{limit}")
        if live.elapsed_s is not None:
            gen_parts.append(d.fmt_duration(live.elapsed_s))
        if reading and live.prompt_read is not None and live.prompt_total:
            gen_parts.append(
                f"read {d.fmt_tokens(live.prompt_read)}/{d.fmt_tokens(live.prompt_total)}"
            )
        ctx_gen.update(" · ".join(gen_parts) if gen_parts else "—")

        # -- CONVERSATION CACHE: memory occupancy and slot occupancy are two
        # independent metrics; both are always shown. Memory use is normal
        # operation, so the panel keeps its semantic mauve (no warning colour).
        cc_mem = self.query_one("#ov-cc-mem", Static)
        mem_frac = d.conversation_memory_fraction(snap)
        if cc.bytes is not None and cc.budget_mib is not None:
            cc_mem.update(
                self._txt(
                    (d.fmt_bytes(cc.bytes, 2), "bold " + SEM["conversation_cache"]),
                    (f" / {d.fmt_mib(cc.budget_mib)}", SEM["text_secondary"]),
                )
            )
        else:
            cc_mem.update(self._styled(d.NA, SEM["text_secondary"]))
        self.query_one("#ov-cc-bar", GaugeBar).set(
            mem_frac,
            value_text=d.fmt_pct(mem_frac, 0) if mem_frac is not None else d.NA,
        )
        self.query_one("#ov-cc-slots", SlotStrip).set(cc.parked, cc.slots)
        counters = []
        if cc.parks is not None:
            counters.append(f"Parks {cc.parks}")
        if cc.restores is not None:
            counters.append(f"Restores {cc.restores}")
        if cc.evictions is not None:
            counters.append(f"Evicted {cc.evictions}")
        if cc.refused_total:
            counters.append(f"Refused {cc.refused_total}")
        self.query_one("#ov-cc-counters", Static).update(" · ".join(counters) if counters else "—")

        # -- EXPERT CACHE
        # High expert coverage is desirable (experts resident in VRAM), so the
        # panel keeps its semantic teal — coverage is never a warning colour.
        ec_slots = self.query_one("#ov-ec-slots", Static)
        if engine.expert_slots is not None and engine.experts:
            ec_slots.update(
                self._txt(
                    (d.fmt_int(engine.expert_slots), "bold " + SEM["expert_cache"]),
                    (f" / {d.fmt_int(engine.experts)}", SEM["text_secondary"]),
                )
            )
        else:
            ec_slots.update(self._styled(d.NA, SEM["text_secondary"]))
        cov = d.expert_coverage(snap)
        self.query_one("#ov-ec-bar", GaugeBar).set(
            cov, value_text=d.fmt_pct(cov, 0) if cov is not None else d.NA
        )
        # Real expert-cache hit rate of the last request (experts actually
        # served from VRAM during inference) — distinct from coverage above.
        last_req = snap.requests[0] if snap.requests else None
        hit = last_req.hit_rate if last_req else None
        self.query_one("#ov-ec-hit", KvRow).set(
            d.fmt_pct(hit, 1),
            SEM["text"] if hit is not None else SEM["text_secondary"],
        )
        self.query_one("#ov-ec-mem", KvRow).set(
            d.fmt_mib(engine.expert_cache_mib),
            SEM["text"] if engine.expert_cache_mib is not None else SEM["text_secondary"],
        )
        self.query_one("#ov-ec-vram", KvRow).set(
            d.fmt_mib(engine.vram_free_mib),
            SEM["text"] if engine.vram_free_mib is not None else SEM["text_secondary"],
        )

        # -- RECENT REQUESTS table
        self._update_table(snap)

    def _update_empty(self) -> None:
        """No snapshot yet (connecting / first run offline): placeholders."""
        for wid in ("#ov-decode-val", "#ov-prefill-val", "#ov-ctx-tokens", "#ov-cc-mem", "#ov-ec-slots"):
            self.query_one(wid, Static).update(self._styled("—", SEM["text_secondary"]))
        for wid in ("#ov-decode-chart", "#ov-prefill-chart"):
            self.query_one(wid, BrailleChart).set_series([])
        for wid in ("#ov-gpu", "#ov-vram", "#ov-ram", "#ov-power", "#ov-ctx-bar", "#ov-cc-bar", "#ov-ec-bar"):
            self.query_one(wid, GaugeBar).set(None)
        self.query_one("#ov-cc-slots", SlotStrip).set(None, None)
        self.query_one("#ov-hw-stats", Static).update("")
        self.query_one("#ov-ctx-gen", Static).update("")
        self.query_one("#ov-cc-counters", Static).update("")
        self.query_one("#ov-ctx-reuse", KvRow).set(d.NA, SEM["text_secondary"], label="Prefix reuse")
        self.query_one("#ov-ctx-mtp", KvRow).set(d.NA, SEM["text_secondary"])
        self.query_one("#ov-ec-hit", KvRow).set(d.NA, SEM["text_secondary"])
        self.query_one("#ov-ec-mem", KvRow).set(d.NA, SEM["text_secondary"])
        self.query_one("#ov-ec-vram", KvRow).set(d.NA, SEM["text_secondary"])
        self.query_one("#ov-table", DataTable).clear()

    def _table_columns(self) -> list[str]:
        """Pick the column tier that fits the current terminal width."""
        width = self.app.size.width
        if width >= OV_TIER_WIDE:
            return OV_FULL
        if width >= OV_TIER_MID:
            return OV_MID
        if width >= OV_TIER_CORE:
            return OV_CORE
        return OV_MINIMAL

    def _update_table(self, snap) -> None:
        table = self.query_one("#ov-table", DataTable)
        keys = self._table_columns()
        tier = tuple(keys)
        if getattr(self, "_table_tier", None) != tier or not table.columns:
            table.clear(columns=True)
            for k in keys:
                label, width = OV_COLUMN_DEFS[k]
                table.add_column(label, width=width)
            self._table_tier = tier
        table.clear()
        seen = set()
        for rec in snap.requests[:12]:
            cells = self._cells_for(rec, keys)
            key = rec.id or d.NA
            if key in seen:
                key = f"{key}-{len(seen)}"
            seen.add(key)
            table.add_row(*cells, key=key)

    def _cells_for(self, rec, keys: list[str]) -> list:
        reuse = d.prefix_reuse_fraction(rec)
        acc = d.mtp_acceptance(rec.drafts_accepted, rec.drafts_offered)
        # prefill throughput: tokens actually read during prefill / prefill time
        prefill = None
        if rec.prompt_ms:
            prefill = d.safe_div(rec.prompt_read, rec.prompt_ms / 1000.0)
        # TTFT in seconds, from whichever field the server provides (B-05)
        ttft_s = d.request_ttft_s(rec)
        finish = rec.finish or "—"
        color = FINISH_COLORS.get(finish)
        status = Text(finish, style=_resolve_color(self, color) if color else None)

        def w(key: str) -> int:
            return OV_COLUMN_DEFS[key][1]

        values = {
            "time": _align(d.fmt_clock(rec.time), w("time"), right=False),
            "status": status,
            "prompt": _align(d.fmt_tokens(rec.prompt_total or rec.prompt_tokens), w("prompt")),
            "reuse": _align(d.fmt_pct(reuse, 1), w("reuse")),
            "output": _align(d.fmt_tokens(rec.output_tokens), w("output")),
            "toks": _align(d.fmt_num(rec.decode_tok_s), w("toks")),
            "prefill": _align(d.fmt_num(prefill, 0) if prefill is not None else d.NA, w("prefill")),
            "expert": _align(d.fmt_pct(rec.hit_rate, 1), w("expert")),
            "mtp": _align(d.fmt_pct(acc, 1), w("mtp")),
            "ttft": _align(
                d.fmt_num(ttft_s, 2) if ttft_s is not None else d.NA,
                w("ttft"),
            ),
            "dur": _align(d.fmt_duration(rec.duration_s), w("dur")),
        }
        return [values[k] for k in keys]