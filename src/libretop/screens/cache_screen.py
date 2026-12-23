"""Cache screen — conversation / expert / prefix / disk cache views.

Keeps the three reuse notions strictly separate:

* **prefix reuse** — prompt tokens the prefix cache already held (per request
  and in totals);
* **conversation cache reuse** — share of prompt tokens the conversation cache
  gave back across requests;
* **expert cache hit rate** — experts served from VRAM during inference
  (``requests[].hit_rate``), distinct from expert *coverage* (slots resident).

Layout (102x50 priority): the four information panels keep their deduplicated
content on top; the lower half is a 2x2 grid of bounded history charts fed by
the per-server session rings (no extra API calls, no persistent storage):

* **CC usage** — bytes sampled per poll, fixed 0..capacity scale (x: time);
* **Expert hit rate** — per completed request, fixed 0..100 % (x: request
  order — no samples are invented while the server is idle);
* **Prefix reuse** — per completed request, fixed 0..100 % (x: request order;
  a real 0 % is a value, missing data is a gap);
* **Cache events** — per-poll *deltas* of the cumulative parks / restores /
  evictions counters, colour-coded with a legend (x: time).

On short terminals (-h-short) the chart grid is hidden so the panels stay
readable; the charts stretch with the terminal otherwise.
"""

from __future__ import annotations

from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Static

from .. import derived as d
from ..state import MonitorState
from ..themes import SEMANTIC_COLORS as SEM
from ..widgets import BrailleChart, GaugeBar, KvRow, Panel, SlotStrip
from .base import ViewBase

_GIB = 1024.0 ** 3


class CacheView(ViewBase):
    NAV_KEY = "3"

    def compose(self):
        with VerticalScroll(id="cache-body"):
            with Horizontal(id="cache-row1"):
                with Panel("CONVERSATION CACHE", classes="pt-conversation_cache", id="cache-cc"):
                    yield Static("", id="cache-cc-mem", classes="ov-value")
                    yield GaugeBar("budget", color_var=SEM["conversation_cache"], id="cache-cc-bar")
                    # SlotStrip already carries the occupied/total count
                    yield SlotStrip("Parked", id="cache-cc-slots")
                    yield KvRow("Parks", id="cache-cc-parks")
                    yield KvRow("Restores", id="cache-cc-restores")
                    yield KvRow("Evictions", id="cache-cc-evictions")
                    yield KvRow("Refused (total)", id="cache-cc-refused")
                    yield KvRow("Last refusal", id="cache-cc-lastrefused")
                    yield KvRow("Last event", id="cache-cc-lastevent")
                with Panel("EXPERT CACHE", classes="pt-expert_cache", id="cache-ec"):
                    # resident / total experts (the header) + the coverage
                    # gauge — the duplicate per-item rows are gone
                    yield Static("", id="cache-ec-slots", classes="ov-value")
                    yield GaugeBar("coverage", color_var=SEM["expert_cache"], id="cache-ec-bar")
                    yield KvRow("Cache size", id="cache-ec-size")
                    yield KvRow("VRAM free", id="cache-ec-vram")
                    yield KvRow("Hit rate (last req)", id="cache-ec-hit")
                    yield Static(
                        "Coverage = experts resident in VRAM.\n"
                        "Hit rate = served from VRAM during inference.",
                        id="cache-ec-note",
                    )
            with Horizontal(id="cache-row2"):
                with Panel("PREFIX REUSE", id="cache-prefix"):
                    yield KvRow("Requests reused", id="cache-prefix-req")
                    yield KvRow("Reused tokens", id="cache-prefix-tokens")
                    yield KvRow("Prompt tokens", id="cache-prefix-prompt")
                    # the two reuse notions as graphics carrying the exact
                    # percentages — no duplicate text rows
                    yield GaugeBar("cum. share", color_var=SEM["conversation_cache"], id="cache-prefix-sharebar")
                    yield GaugeBar("last req", color_var="lavender", id="cache-prefix-lastbar")
                with Panel("DISK CACHE", id="cache-disk"):
                    yield KvRow("Enabled", id="cache-disk-on")
                    yield KvRow("Files", id="cache-disk-files")
                    yield KvRow("Size", id="cache-disk-size")
                    yield KvRow("Cap", id="cache-disk-cap")
                    # capacity usage — only meaningful while enabled with a cap
                    yield GaugeBar("capacity", color_var="lavender", id="cache-disk-capbar")
                    yield KvRow("Writes", id="cache-disk-writes")
                    yield KvRow("Reads", id="cache-disk-reads")
            with Horizontal(id="cache-chartrow1"):
                with Panel("CC USAGE GiB · TIME", classes="pt-conversation_cache", id="cache-chart-cc"):
                    yield Static("", id="cache-chart-cc-val", classes="ov-value")
                    yield BrailleChart(
                        color_var=SEM["conversation_cache"], scale=True,
                        stable_columns=True, axis_baseline=True, scale_gap=True,
                        id="cache-chart-cc-graph",
                    )
                with Panel("EXPERT HIT RATE % · PER REQ", classes="pt-expert_cache", id="cache-chart-ec"):
                    yield Static("", id="cache-chart-ec-val", classes="ov-value")
                    yield BrailleChart(
                        color_var=SEM["expert_cache"], scale=True,
                        stable_columns=True, axis_baseline=True, scale_gap=True,
                        id="cache-chart-ec-graph",
                    )
            with Horizontal(id="cache-chartrow2"):
                with Panel("PREFIX REUSE % · PER REQ", id="cache-chart-prefix"):
                    yield Static("", id="cache-chart-prefix-val", classes="ov-value")
                    yield BrailleChart(
                        color_var="lavender", scale=True,
                        stable_columns=True, axis_baseline=True, scale_gap=True,
                        id="cache-chart-prefix-graph",
                    )
                with Panel("CACHE EVENTS · TIME", id="cache-chart-events"):
                    yield Static("", id="cache-chart-events-val", classes="ov-value")
                    # colour-coded event types with the labels as legend; the
                    # series are per-poll deltas of the cumulative counters
                    with Horizontal(classes="cache-event-row"):
                        yield Static("Park", classes="cache-ev-label cache-ev-park")
                        yield BrailleChart(
                            color_var=SEM["conversation_cache"], scale=True,
                            stable_columns=True, axis_baseline=True, scale_gap=True,
                            id="cache-chart-ev-parks",
                        )
                    with Horizontal(classes="cache-event-row"):
                        yield Static("Rest", classes="cache-ev-label cache-ev-rest")
                        yield BrailleChart(
                            color_var="green", scale=True,
                            stable_columns=True, axis_baseline=True, scale_gap=True,
                            id="cache-chart-ev-restores",
                        )
                    with Horizontal(classes="cache-event-row"):
                        yield Static("Evic", classes="cache-ev-label cache-ev-evict")
                        yield BrailleChart(
                            color_var="peach", scale=True,
                            stable_columns=True, axis_baseline=True, scale_gap=True,
                            id="cache-chart-ev-evicts",
                        )

    def update_body(self, state: MonitorState) -> None:
        snap = state.snapshot
        if snap is None:
            return
        cc = snap.conversation_cache
        engine = snap.engine

        # -- conversation cache
        mem_frac = d.conversation_memory_fraction(snap)
        if cc.bytes is not None and cc.budget_mib is not None:
            self.query_one("#cache-cc-mem", Static).update(
                self._txt(
                    (d.fmt_bytes(cc.bytes, 2), "bold " + SEM["conversation_cache"]),
                    (f" / {d.fmt_mib(cc.budget_mib)}", SEM["text_secondary"]),
                )
            )
        else:
            self.query_one("#cache-cc-mem", Static).update(
                self._styled(d.NA, SEM["text_secondary"])
            )
        self.query_one("#cache-cc-bar", GaugeBar).set(
            mem_frac, value_text=d.fmt_pct(mem_frac, 1) if mem_frac is not None else d.NA
        )
        self.query_one("#cache-cc-slots", SlotStrip).set(cc.parked, cc.slots)
        self.query_one("#cache-cc-parks", KvRow).set(d.fmt_int(cc.parks))
        self.query_one("#cache-cc-restores", KvRow).set(d.fmt_int(cc.restores))
        self.query_one("#cache-cc-evictions", KvRow).set(d.fmt_int(cc.evictions))
        self.query_one("#cache-cc-refused", KvRow).set(d.fmt_int(cc.refused_total))
        self.query_one("#cache-cc-lastrefused", KvRow).set(cc.last_refused or "—")
        last_event = cc.last_event or "—"
        if cc.last_tokens is not None:
            last_event += f" ({d.fmt_tokens(cc.last_tokens)} tok)"
        self.query_one("#cache-cc-lastevent", KvRow).set(last_event)

        # -- expert cache
        cov = d.expert_coverage(snap)
        if engine.expert_slots is not None and engine.experts:
            self.query_one("#cache-ec-slots", Static).update(
                self._txt(
                    (d.fmt_int(engine.expert_slots), "bold " + SEM["expert_cache"]),
                    (f" / {d.fmt_int(engine.experts)}", SEM["text_secondary"]),
                )
            )
        else:
            self.query_one("#cache-ec-slots", Static).update(
                self._styled(d.NA, SEM["text_secondary"])
            )
        self.query_one("#cache-ec-bar", GaugeBar).set(
            cov, value_text=d.fmt_pct(cov, 1) if cov is not None else d.NA
        )
        self.query_one("#cache-ec-size", KvRow).set(d.fmt_mib(engine.expert_cache_mib))
        self.query_one("#cache-ec-vram", KvRow).set(d.fmt_mib(engine.vram_free_mib))
        last = snap.requests[0] if snap.requests else None
        self.query_one("#cache-ec-hit", KvRow).set(
            d.fmt_pct(last.hit_rate, 1) if last and last.hit_rate is not None else d.NA
        )

        # -- prefix reuse
        # The request counters (cc.requests / requests_reused) count the
        # server's *retained request window*; the token counters mirror the
        # cumulative server *totals* — the same conversation_cache_view in
        # both engines (verified against the server sources). The two scopes
        # coincide only while nothing has left the window; when they differ
        # (XeStrata: 4 kept vs. 594 lifetime), label each row's scope so the
        # panel never mixes the two silently (B-05).
        window_reqs = cc.requests
        lifetime_reqs = snap.totals.requests
        mixed_scope = (
            window_reqs is not None
            and lifetime_reqs is not None
            and window_reqs != lifetime_reqs
        )
        self.query_one("#cache-prefix-req", KvRow).set(
            f"{cc.requests_reused if cc.requests_reused is not None else '—'} / {cc.requests if cc.requests is not None else '—'}",
            label="Requests reused (history)" if mixed_scope else "Requests reused",
        )
        self.query_one("#cache-prefix-tokens", KvRow).set(
            d.fmt_tokens(cc.reused_tokens),
            label="Reused tokens (totals)" if mixed_scope else "Reused tokens",
        )
        self.query_one("#cache-prefix-prompt", KvRow).set(
            d.fmt_tokens(cc.prompt_tokens),
            label="Prompt tokens (totals)" if mixed_scope else "Prompt tokens",
        )
        # cumulative share and the single last request — the gauges carry the
        # exact percentages; distinct labels keep the notions unambiguous
        share = d.conversation_cache_reuse(snap)
        self.query_one("#cache-prefix-sharebar", GaugeBar).set(
            share, value_text=d.fmt_pct(share, 2) if share is not None else d.NA
        )
        last_reuse = d.prefix_reuse_fraction(last) if last else None
        self.query_one("#cache-prefix-lastbar", GaugeBar).set(
            last_reuse, value_text=d.fmt_pct(last_reuse, 2) if last_reuse is not None else d.NA
        )

        # -- disk cache
        self.query_one("#cache-disk-on", KvRow).set("yes" if cc.disk_on else ("no" if cc.disk_on is False else d.NA))
        self.query_one("#cache-disk-files", KvRow).set(d.fmt_int(cc.disk_files))
        self.query_one("#cache-disk-size", KvRow).set(d.fmt_mib(cc.disk_mib))
        self.query_one("#cache-disk-cap", KvRow).set(d.fmt_mib(cc.disk_cap_mib))
        # capacity gauge only while the cache is enabled *and* a cap is known —
        # otherwise hide it entirely (no empty/inactive placeholder)
        cap_bar = self.query_one("#cache-disk-capbar", GaugeBar)
        if cc.disk_on and cc.disk_cap_mib and cc.disk_mib is not None:
            cap_bar.styles.display = "block"
            cap_bar.set(
                cc.disk_mib / cc.disk_cap_mib,
                value_text=d.fmt_pct(cc.disk_mib / cc.disk_cap_mib, 1),
            )
        else:
            cap_bar.styles.display = "none"
        self.query_one("#cache-disk-writes", KvRow).set(d.fmt_int(cc.disk_writes))
        self.query_one("#cache-disk-reads", KvRow).set(d.fmt_int(cc.disk_reads))

        # -- history charts (bounded per-server session rings)
        session = state.session
        if session is not None:
            self._update_charts(session, cc)

    # -- cache history charts -------------------------------------------------

    def _update_charts(self, session, cc) -> None:
        # conversation cache usage: real per-poll samples (drops included),
        # fixed 0..capacity scale in GiB
        budget_gib = cc.budget_mib / 1024.0 if cc.budget_mib else None
        usage = [v / _GIB for v in session.cc_usage_ring.values if v is not None]
        self.query_one("#cache-chart-cc-graph", BrailleChart).set_series(
            usage, scale_max=budget_gib
        )
        cur_gib = cc.bytes / _GIB if cc.bytes is not None else None
        self.query_one("#cache-chart-cc-val", Static).update(
            f"{d.fmt_num(cur_gib, 2)} / {d.fmt_num(budget_gib, 2)} GiB"
            if cur_gib is not None and budget_gib is not None
            else d.NA
        )

        # expert hit rate: per completed request (x = request order), fixed
        # 0..100 % — no samples while idle, a true 0 % is a value
        hits = [v for v in session.expert_hit_ring.values if v is not None]
        self.query_one("#cache-chart-ec-graph", BrailleChart).set_series(hits, scale_max=100.0)
        last_hit = session.expert_hit_ring.last_value
        self.query_one("#cache-chart-ec-val", Static).update(
            f"last {d.fmt_pct(last_hit / 100.0, 1)} · {len(hits)} req"
            if last_hit is not None
            else "no request samples yet"
        )

        # prefix reuse: per completed request (x = request order), fixed
        # 0..100 %; requests without the metric are gaps, 0 % is a real value
        reuse = [v for v in session.prefix_reuse_ring.values if v is not None]
        self.query_one("#cache-chart-prefix-graph", BrailleChart).set_series(
            reuse, scale_max=100.0
        )
        last_reuse = session.prefix_reuse_ring.last_value
        self.query_one("#cache-chart-prefix-val", Static).update(
            f"last {d.fmt_pct(last_reuse / 100.0, 1)} · {len(reuse)} req"
            if last_reuse is not None
            else "no request samples yet"
        )

        # cache events: per-poll deltas of the cumulative counters
        parks = [v for v in session.cc_parks_ring.values if v is not None]
        restores = [v for v in session.cc_restores_ring.values if v is not None]
        evicts = [v for v in session.cc_evictions_ring.values if v is not None]
        self.query_one("#cache-chart-ev-parks", BrailleChart).set_series(parks)
        self.query_one("#cache-chart-ev-restores", BrailleChart).set_series(restores)
        self.query_one("#cache-chart-ev-evicts", BrailleChart).set_series(evicts)
        self.query_one("#cache-chart-events-val", Static).update(
            self._txt(
                (f"P {int(sum(parks))}", SEM["conversation_cache"]),
                ("   ", SEM["text_secondary"]),
                (f"R {int(sum(restores))}", "green"),
                ("   ", SEM["text_secondary"]),
                (f"E {int(sum(evicts))}", "peach"),
            )
        )