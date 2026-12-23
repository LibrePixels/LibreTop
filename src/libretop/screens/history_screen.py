"""History screen — monitor-run performance and server aggregates.

Two clearly separated sections:

* **Monitor session** — work observed while this monitor ran (server totals
  minus the session baseline) plus local speed samples from bounded ring
  buffers. In-memory only; no SQLite persistence in v1.
* **Server totals** — cumulative counters since the server (re)started, with
  MTP acceptance and decode/prefill averages derived from them.

After a detected server restart the session baseline is rebased, so old and
new instance statistics are never mixed.

The lower half is a 2x2 grid of *per-request* history charts (Decode, Prefill,
MTP acceptance, context size). All four read the session's shared
``request_history`` sequence — one bounded buffer of structured samples — so
every request keeps the same horizontal position in all charts and a missing
metric is a gap, never a shift. The x-axis is request order ("PER REQ"), the
newest request at the right edge.
"""

from __future__ import annotations

from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Static

from .. import derived as d
from ..state import MonitorState
from ..themes import SEMANTIC_COLORS as SEM
from ..widgets import BrailleChart, KvRow, Panel
from .base import ViewBase


class HistoryView(ViewBase):
    NAV_KEY = "5"

    def compose(self):
        with VerticalScroll(id="hist-body"):
            with Horizontal(id="hist-row1"):
                with Panel("MONITOR SESSION", id="hist-session"):
                    yield KvRow("Uptime", id="hist-uptime")
                    yield KvRow("Polls ok/total", id="hist-polls")
                    yield KvRow("Restarts detected", id="hist-restarts")
                    yield KvRow("Requests (session)", id="hist-req")
                    yield KvRow("Prompt tokens", id="hist-prompt")
                    yield KvRow("Output tokens", id="hist-output")
                    yield KvRow("Prefix reused", id="hist-reused")
                    yield KvRow("Decode mean", id="hist-decode-mean")
                    yield KvRow("Prefill mean", id="hist-prefill-mean")
                    yield KvRow("Speed samples", id="hist-samples")
                with Panel("SERVER TOTALS", id="hist-totals"):
                    yield KvRow("Since", id="hist-since")
                    yield KvRow("Requests", id="hist-t-req")
                    yield KvRow("Prompt tokens", id="hist-t-prompt")
                    yield KvRow("Output tokens", id="hist-t-output")
                    yield KvRow("Prefix reused", id="hist-t-reused")
                    yield KvRow("Reuse share", id="hist-t-reuse-share")
                    yield KvRow("Decode avg", id="hist-t-decode")
                    yield KvRow("Prefill avg", id="hist-t-prefill")
                    yield KvRow("MTP drafts", id="hist-t-drafts")
                    yield KvRow("MTP acceptance", id="hist-t-mtp")
            with Horizontal(id="hist-chartrow1"):
                with Panel("DECODE tok/s · PER REQ", classes="pt-decode", id="hist-chart-decode"):
                    yield Static("", id="hist-chart-decode-val", classes="ov-value")
                    yield BrailleChart(
                        color_var=SEM["decode"], scale=True,
                        stable_columns=True, axis_baseline=True, scale_width=6, scale_gap=True,
                        id="hist-chart-decode-graph",
                    )
                with Panel("PREFILL tok/s · PER REQ", classes="pt-prefill", id="hist-chart-prefill"):
                    yield Static("", id="hist-chart-prefill-val", classes="ov-value")
                    yield BrailleChart(
                        color_var=SEM["prefill"], scale=True,
                        stable_columns=True, axis_baseline=True, scale_width=6, scale_gap=True,
                        # a short/low prefill never rounds away to the axis
                        min_positive_height=True,
                        id="hist-chart-prefill-graph",
                    )
            with Horizontal(id="hist-chartrow2"):
                with Panel("MTP ACCEPTANCE % · PER REQ", id="hist-chart-mtp"):
                    yield Static("", id="hist-chart-mtp-val", classes="ov-value")
                    # fixed 0..100 %; a request without speculation is a gap,
                    # a real 0 % acceptance stays on the axis
                    yield BrailleChart(
                        color_var="mauve", scale=True,
                        stable_columns=True, axis_baseline=True, scale_width=6, scale_gap=True,
                        id="hist-chart-mtp-graph",
                    )
                with Panel("CONTEXT tok · PER REQ", classes="pt-context", id="hist-chart-context"):
                    yield Static("", id="hist-chart-context-val", classes="ov-value")
                    # total input context incl. cache-served tokens; fixed
                    # 0..max-context scale when the model's max is known
                    yield BrailleChart(
                        color_var=SEM["context"], scale=True,
                        stable_columns=True, axis_baseline=True, scale_width=6, scale_gap=True,
                        id="hist-chart-context-graph",
                    )
            # compact, unobtrusive note (replaces the old NOTE panel)
            yield Static(
                "Session = from monitor start · Server totals = from server start. "
                "History is in-memory only (bounded buffers), reset on exit or restart.",
                id="hist-note-text",
            )

    def update_body(self, state: MonitorState) -> None:
        snap = state.snapshot
        session = state.session
        if snap is None or session is None:
            return

        # -- session section
        self.query_one("#hist-uptime", KvRow).set(d.fmt_duration(session.uptime_s()))
        self.query_one("#hist-polls", KvRow).set(f"{session.ok_count} / {session.poll_count}")
        self.query_one("#hist-restarts", KvRow).set(str(session.restarts))
        stot = session.session_totals()
        self.query_one("#hist-req", KvRow).set(d.fmt_int(_as_int(stot.get("requests"))))
        self.query_one("#hist-prompt", KvRow).set(d.fmt_tokens(_as_int(stot.get("prompt_tokens"))))
        self.query_one("#hist-output", KvRow).set(d.fmt_tokens(_as_int(stot.get("output_tokens"))))
        self.query_one("#hist-reused", KvRow).set(d.fmt_tokens(_as_int(stot.get("reused"))))

        decode_mean = session.decode_ring.mean()
        self.query_one("#hist-decode-mean", KvRow).set(
            f"{d.fmt_num(decode_mean)} tok/s" if decode_mean is not None else d.NA
        )
        prefill_mean = session.prefill_ring.mean()
        self.query_one("#hist-prefill-mean", KvRow).set(
            f"{d.fmt_num(prefill_mean, 0)} tok/s" if prefill_mean is not None else d.NA
        )
        self.query_one("#hist-samples", KvRow).set(
            f"{len(session.decode_ring)} decode · {len(session.prefill_ring)} prefill"
        )

        # -- server totals section
        t = snap.totals
        self.query_one("#hist-since", KvRow).set(d.fmt_clock(t.since))
        self.query_one("#hist-t-req", KvRow).set(d.fmt_int(t.requests))
        self.query_one("#hist-t-prompt", KvRow).set(d.fmt_tokens(t.prompt_tokens))
        self.query_one("#hist-t-output", KvRow).set(d.fmt_tokens(t.output_tokens))
        self.query_one("#hist-t-reused", KvRow).set(d.fmt_tokens(t.reused))
        self.query_one("#hist-t-reuse-share", KvRow).set(
            d.fmt_pct(d.safe_div(t.reused, t.prompt_tokens), 2)
        )
        decode_avg = d.safe_div(t.output_tokens, (t.decode_ms or 0) / 1000.0) if t.decode_ms else None
        self.query_one("#hist-t-decode", KvRow).set(
            f"{d.fmt_num(decode_avg)} tok/s" if decode_avg is not None else d.NA
        )
        # Aggregate prefill speed of *actually processed* tokens: cache-served
        # tokens (prompt_tokens - prompt_read) never ran through the model and
        # must not inflate the average (see derived.aggregate_prefill_tok_s).
        prompt_avg = d.aggregate_prefill_tok_s(t)
        self.query_one("#hist-t-prefill", KvRow).set(
            f"{d.fmt_num(prompt_avg, 0)} tok/s" if prompt_avg is not None else d.NA
        )
        self.query_one("#hist-t-drafts", KvRow).set(
            f"{d.fmt_int(t.drafts_accepted)} / {d.fmt_int(t.drafts_offered)}"
        )
        self.query_one("#hist-t-mtp", KvRow).set(d.fmt_pct(d.total_mtp_acceptance(snap), 2))

        # -- per-request history charts --------------------------------------
        # ONE shared sequence: every chart indexes the same samples, so a
        # request keeps the same horizontal position everywhere; a missing
        # metric is None (a gap), never a removed sample.
        samples = list(session.request_history)
        decode = [s.decode for s in samples]
        prefill = [s.prefill for s in samples]
        mtp = [None if s.mtp is None else s.mtp * 100.0 for s in samples]
        context = [s.context for s in samples]

        self.query_one("#hist-chart-decode-graph", BrailleChart).set_series(decode)
        self.query_one("#hist-chart-decode-val", Static).update(_last_value(
            decode, lambda v: f"last {d.fmt_num(v)} tok/s", len(decode)
        ))

        self.query_one("#hist-chart-prefill-graph", BrailleChart).set_series(prefill)
        self.query_one("#hist-chart-prefill-val", Static).update(_last_value(
            prefill, lambda v: f"last {d.fmt_num(v, 0)} tok/s", len(prefill)
        ))

        self.query_one("#hist-chart-mtp-graph", BrailleChart).set_series(mtp, scale_max=100.0)
        self.query_one("#hist-chart-mtp-val", Static).update(_last_value(
            mtp, lambda v: f"last {d.fmt_pct(v / 100.0, 1)}", len(mtp)
        ))

        max_ctx = snap.engine.max_context
        self.query_one("#hist-chart-context-graph", BrailleChart).set_series(
            context, scale_max=float(max_ctx) if max_ctx else None
        )
        self.query_one("#hist-chart-context-val", Static).update(_last_value(
            context,
            lambda v: (
                f"last {d.fmt_tokens(int(v))} · max {d.fmt_tokens(max_ctx)}"
                if max_ctx
                else f"last {d.fmt_tokens(int(v))} · auto scale"
            ),
            len(context),
        ))


def _last_value(series: list, fmt, count: int) -> str:
    """Value-row text: the last *available* value plus the sample count, or
    the no-samples marker. Missing entries never block the readout."""
    last = next((v for v in reversed(series) if v is not None), None)
    if last is None:
        return "no request samples yet" if not count else d.NA
    return f"{fmt(last)} · {count} req"


def _as_int(value: float | None) -> int | None:
    if value is None:
        return None
    return int(value)