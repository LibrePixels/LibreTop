"""B-05 — XeStrata compatibility regression tests.

Based on the two REAL XeStrata snapshots captured from a running server
(``GET /metrics`` and ``GET /metrics?requests=all``, anonymized into
``fixtures/xestrata_metrics*.json`` — request records verbatim, only the
model/GPU/CPU names genericized per the established fixture convention).
They cover:

* request identity without an explicit id — the deterministic synthetic id
  (exact start clock + attribute hash), its stability across the standard
  and full fetch, the explicit-id precedence of Strata, same-time
  disambiguation, the documented indistinguishability limit, and the
  id-less fallback when ``time`` is missing or invalid;
* the shared history buffer — empty-history connect, seeding, repeated
  delivery, standard/full overlap, older-record backfill chronology, the
  500-record bound, restart/rebase, model change, per-server isolation and
  gap detection (A-04) now that XeStrata records carry ids;
* the metric mapping — ``ttft_ms`` (XeStrata) vs ``first_engine_token_s``
  (Strata) and the reference values of the captured request;
* the Cache screen's prefix-reuse scope labelling when the request counters
  (retained window) and the token counters (server totals) diverge;
* Strata ↔ XeStrata switching without history contamination;
* an integration smoke test of all six screens with BOTH fixtures.

Synthetic/stored data only — no inference is performed and the repository
config is never touched.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest
from textual.widgets import DataTable

from libretop import derived as d
from libretop.app import StrataMonitor
from libretop.client import FetchResult, is_metrics_payload
from libretop.config import MonitorConfig, ServerConfig
from libretop.history import ServerSession, SessionStore
from libretop.models import parse_metrics
from libretop.widgets import KvRow

FIXTURES = Path(__file__).parent / "fixtures"
XE = json.loads((FIXTURES / "xestrata_metrics.json").read_text())
XE_FULL = json.loads((FIXTURES / "xestrata_metrics_full.json").read_text())
STRATA = json.loads((FIXTURES / "strata_metrics.json").read_text())

URL_XE = "http://127.0.0.1:8082"
URL_STRATA = "http://127.0.0.1:8081"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


class FakeFetcher:
    """Serves one raw payload for every fetch (standard and full alike —
    the real XeStrata answers both with the same immutable records)."""

    def __init__(self, raw):
        self.raw = raw

    async def fetch(self, url, server="", full=False):
        return FetchResult(snapshot=parse_metrics(self.raw, server=server), raw=self.raw)

    async def aclose(self):
        pass


class StepFetcher:
    """Serves a scripted sequence of payloads; the last one repeats."""

    def __init__(self, steps):
        self.steps = steps
        self.i = 0

    async def fetch(self, url, server="", full=False):
        raw = self.steps[min(self.i, len(self.steps) - 1)]
        self.i += 1
        return FetchResult(snapshot=parse_metrics(raw, server=server), raw=raw)

    async def aclose(self):
        pass


def xe_snapshot(**over):
    raw = copy.deepcopy(XE)
    raw.update(over)
    return parse_metrics(raw, server="xe")


def make_app(tmp_path, fetcher, servers=None, default="xe"):
    if servers is None:
        servers = {"xe": ServerConfig("xe", "XeStrata", URL_XE)}
    cfg = MonitorConfig(
        servers=servers,
        default_server=default,
        refresh_interval=30.0,  # wake-driven: ticks only on refresh_now()
    )
    return StrataMonitor(config=cfg, fetcher=fetcher, config_path=tmp_path / "config.toml")


async def first_tick(app):
    await asyncio.sleep(0.05)


async def tick(app):
    app.refresh_now()
    await asyncio.sleep(0.05)


async def open_view(app, pilot, view):
    await pilot.pause()
    await pilot.pause()
    await pilot.pause()
    app.screen.show_view(view)
    await pilot.pause()
    await pilot.pause()


def screen_text(app) -> str:
    return "\n".join(s.text for s in app.screen._compositor.render_strips())


def row_cells(table: DataTable, row: int = 0) -> list:
    row_keys = list(table._data.keys())
    col_keys = list(table.columns.keys())
    return [table._data[row_keys[row]][ck] for ck in col_keys]


def headers(table: DataTable) -> list[str]:
    return [c.label.plain for c in table.columns.values()]


# ---------------------------------------------------------------------------
# 1. request identity (models)
# ---------------------------------------------------------------------------


class TestSyntheticIdentity:
    def test_xe_requests_get_synthetic_ids(self):
        snap = parse_metrics(XE, server="xe")
        assert len(snap.requests) == 4
        for rec in snap.requests:
            assert rec.id is not None
            assert rec.id.startswith("t:")
            # t:<exact time repr>:<16-hex digest> — no dashes (row-key safe)
            assert "-" not in rec.id
            parts = rec.id.split(":")
            assert len(parts) == 3
            assert parts[1] == repr(rec.time)
            assert len(parts[2]) == 16
            int(parts[2], 16)  # valid hex digest

    def test_synthetic_ids_stable_across_standard_and_full_fetch(self):
        std = parse_metrics(XE, server="xe")
        full = parse_metrics(XE_FULL, server="xe")
        assert [r.id for r in std.requests] == [r.id for r in full.requests]
        # and stable across repeated parses of the same payload
        again = parse_metrics(copy.deepcopy(XE), server="xe")
        assert [r.id for r in again.requests] == [r.id for r in std.requests]

    def test_explicit_ids_take_precedence(self):
        snap = parse_metrics(STRATA, server="strata")
        ids = [r.id for r in snap.requests]
        assert ids == [f"req-{i:04d}" for i in range(1, 12)]
        assert not any(i.startswith("t:") for i in ids)
        # a record carrying both an explicit id and a time keeps its id
        raw = {"requests": [{"id": "req-x", "time": 1234.5, "output_tokens": 7}]}
        rec = parse_metrics(raw).requests[0]
        assert rec.id == "req-x"

    def test_same_time_distinguishable_requests_get_distinct_ids(self):
        base = {"time": 1797975870.0330482, "finish": "stop", "prompt_tokens": 100}
        raw = {
            "requests": [
                dict(base, output_tokens=476),
                dict(base, output_tokens=477),  # one token more, same clock
                dict(base, time=base["time"] + 1e-6),  # a microsecond apart
            ]
        }
        ids = [r.id for r in parse_metrics(raw).requests]
        assert len(set(ids)) == 3
        # the exact float clock is part of the id, unrounded
        assert ids[0].startswith(f"t:{base['time']!r}:")
        assert ids[2].startswith(f"t:{base['time'] + 1e-6!r}:")

    def test_indistinguishable_same_time_records_collapse(self):
        """Documented limitation: identical time AND identical values are
        genuinely indistinguishable — one synthetic id, dedup keeps one."""
        recs = parse_metrics({"requests": [{"time": 5.0, "output_tokens": 3}] * 2}).requests
        assert recs[0].id == recs[1].id

    @pytest.mark.parametrize("time_value", ["abc", True, {}, [], [1], "12.5"])
    def test_invalid_time_stays_idless(self, time_value):
        # a non-numeric time yields no identity — the record keeps the
        # id-less handling of the history merge (baseline only)
        rec = parse_metrics({"requests": [{"time": time_value}]}).requests[0]
        assert rec.time is None
        assert rec.id is None

    def test_missing_time_stays_idless(self):
        rec = parse_metrics({"requests": [{"output_tokens": 1}]}).requests[0]
        assert rec.time is None
        assert rec.id is None

    def test_invalid_time_values_normalize_to_none(self):
        for bad in ("abc", True, {}, [], [1]):
            assert parse_metrics({"requests": [{"time": bad}]}).requests[0].time is None

    def test_xe_payload_is_a_recognized_metrics_answer(self):
        # the client's compatibility gate (A-07/B-02) accepts both snapshots
        assert is_metrics_payload(XE)
        assert is_metrics_payload(XE_FULL)


# ---------------------------------------------------------------------------
# 2. TTFT mapping (models + derived)
# ---------------------------------------------------------------------------


class TestTtftMapping:
    def test_ttft_ms_parsed(self):
        snap = parse_metrics(XE, server="xe")
        assert [r.ttft_ms for r in snap.requests] == [532.0, 293.2, 265.1, 1414.7]
        # Strata has no ttft_ms — it stays None, never a fabricated 0
        st = parse_metrics(STRATA, server="strata")
        assert all(r.ttft_ms is None for r in st.requests)

    def test_request_ttft_s_normalizes_both_servers(self):
        xe = parse_metrics(XE, server="xe").requests[0]
        assert d.request_ttft_s(xe) == pytest.approx(0.532)
        st = parse_metrics(STRATA, server="strata").requests[0]
        # Strata passes through bit-identically (no unit round-trip)
        assert d.request_ttft_s(st) == st.first_engine_token_s == 1.783

    def test_request_ttft_s_missing_is_none(self):
        from libretop.models import RequestRecord

        assert d.request_ttft_s(RequestRecord()) is None
        # a genuine 0.0 ttft stays 0.0 — never swapped for "missing"
        assert d.request_ttft_s(RequestRecord(ttft_ms=0.0)) == 0.0


# ---------------------------------------------------------------------------
# 3. shared history with id-less (XeStrata) records
# ---------------------------------------------------------------------------


class TestXeHistoryBuffer:
    def test_connect_empty_then_requests_arrive(self):
        """The reproduced bug: connecting with an empty history used to drop
        every later id-less record — Requests/History/Cache stayed empty."""
        s = ServerSession("xe")
        s.observe(xe_snapshot(requests=[], requests_kept=0))
        assert len(s.request_records) == 0
        s.observe(xe_snapshot())  # the standard poll now carries 4 records
        recs = list(s.request_records)
        assert len(recs) == 4
        # oldest first, the server's chronological order
        times = [r.time for r in recs]
        assert times == sorted(times)
        assert times[0] == pytest.approx(1797975679.6906526)  # the oldest
        # the aligned sample sequence and the per-request cache rings follow
        assert len(s.request_history) == 4
        assert len(s.expert_hit_ring) == 4
        assert len(s.prefix_reuse_ring) == 4

    def test_first_observation_seeds_nonempty_history(self):
        s = ServerSession("xe")
        s.observe(xe_snapshot())
        assert len(s.request_records) == 4
        assert all(r.id.startswith("t:") for r in s.request_records)

    def test_repeated_delivery_no_duplicates(self):
        s = ServerSession("xe")
        snap = xe_snapshot()
        for _ in range(5):
            s.observe(snap)
        assert len(s.request_records) == 4
        assert len(s.request_history) == 4
        assert len(s.expert_hit_ring) == 4
        assert len(s.prefix_reuse_ring) == 4

    def test_standard_and_full_overlap_no_duplicates(self):
        s = ServerSession("xe")
        s.observe(parse_metrics(XE, server="xe"))       # standard window
        s.observe(parse_metrics(XE_FULL, server="xe"))  # ?requests=all overlap
        assert len(s.request_records) == 4
        s.observe(parse_metrics(XE, server="xe"))  # and back again
        assert len(s.request_records) == 4

    def test_new_request_appends_after_seed(self):
        s = ServerSession("xe")
        s.observe(xe_snapshot())
        newest = copy.deepcopy(XE["requests"][0])
        newest["time"] = XE["time"] + 100.0
        newest["output_tokens"] = 999
        five = copy.deepcopy(XE)
        five["requests"] = [newest] + XE["requests"]  # newest first
        s.observe(parse_metrics(five, server="xe"))
        recs = list(s.request_records)
        assert len(recs) == 5
        assert recs[-1].time == pytest.approx(XE["time"] + 100.0)  # newest last

    def test_older_record_backfilled_in_chronological_order(self):
        """A record older than the buffer (a window skip filled later) keeps
        its true position — the merge prefix, never appended at the end."""
        s = ServerSession("xe")
        n = copy.deepcopy(XE["requests"][0])          # "newest", time ...870
        o = copy.deepcopy(XE["requests"][-1])         # "older",  time ...679
        s.observe(parse_metrics({"requests": [n]}, server="xe"))
        assert len(s.request_records) == 1
        s.observe(parse_metrics({"requests": [n, o]}, server="xe"))
        recs = list(s.request_records)
        assert [r.time for r in recs] == [o["time"], n["time"]]  # oldest first
        # the cache rings follow the same order (hit rates of o then n)
        assert [v for _, v in s.expert_hit_ring] == [o["hit_rate"] * 100, n["hit_rate"] * 100]

    def test_capacity_500_bound(self):
        s = ServerSession("xe")
        base = 1_000_000.0
        for poll in range(6):  # 6 x 100 records = 600 unique, newest first
            window = [
                {"time": base + poll * 100 + i, "output_tokens": i + 1}
                for i in range(99, -1, -1)
            ]
            s.observe(parse_metrics({"requests": window}, server="xe"))
        recs = list(s.request_records)
        assert len(recs) == 500
        times = [r.time for r in recs]
        assert times == sorted(times)                      # chronological
        assert times[0] == base + 100                      # oldest 100 evicted
        assert times[-1] == base + 599                     # newest kept
        assert len({r.id for r in recs}) == 500            # unique identities
        assert len(s.request_history) == 500               # aligned samples

    def test_restart_rebase_resets_history(self):
        s = ServerSession("xe")
        s.observe(xe_snapshot())  # totals.requests = 594
        assert len(s.request_records) == 4
        reset = copy.deepcopy(XE)
        reset["requests"] = []
        reset["totals"]["requests"] = 1  # counter dropped -> rebase
        event = s.observe(parse_metrics(reset, server="xe"))
        assert event == "rebase"
        assert len(s.request_records) == 0
        s.observe(xe_snapshot())  # the new instance seeds again
        assert len(s.request_records) == 4

    def test_model_change_resets_request_history(self):
        s = ServerSession("xe")
        s.observe(xe_snapshot())
        other = copy.deepcopy(XE)
        other["requests"] = []
        other["engine"]["model"] = "another-model"
        s.observe(parse_metrics(other, server="xe"))
        assert len(s.request_records) == 0
        s.observe(xe_snapshot())  # re-seeded under the new model profile
        assert len(s.request_records) == 4

    def test_gap_detection_works_with_synthetic_ids(self):
        """A-04 now covers XeStrata: the cumulative counter can run ahead of
        the records a standard window carries."""
        s = ServerSession("xe")
        a = {"time": 10.0, "output_tokens": 1}
        b = {"time": 20.0, "output_tokens": 2}
        s.observe(parse_metrics(
            {"requests": [a], "totals": {"requests": 10}}, server="xe"))
        assert not s.gap_detected
        s.observe(parse_metrics(
            {"requests": [b, a], "totals": {"requests": 12}}, server="xe"))
        # counter +2 but only one new record arrived -> a gap
        assert s.gap_detected

    def test_per_server_isolation(self):
        store = SessionStore()
        xe = store.get("xe")
        strata = store.get("strata")
        xe.observe(parse_metrics(XE, server="xe"))
        strata.observe(parse_metrics(STRATA, server="strata"))
        assert len(xe.request_records) == 4
        assert len(strata.request_records) == 11
        assert all(r.id.startswith("t:") for r in xe.request_records)
        assert all(r.id.startswith("req-") for r in strata.request_records)

    def test_idless_records_without_time_keep_baseline_behaviour(self):
        """No id AND no usable time: accepted once at the baseline, never
        re-added — the honest behaviour for unidentifiable records."""
        s = ServerSession("xe")
        s.observe(parse_metrics({"requests": [{"output_tokens": 5}]}, server="xe"))
        assert len(s.request_records) == 1
        s.observe(parse_metrics({"requests": [{"output_tokens": 5}]}, server="xe"))
        assert len(s.request_records) == 1  # the same unidentifiable record


# ---------------------------------------------------------------------------
# 4. reference values of the captured request (B-05b)
# ---------------------------------------------------------------------------


class TestReferenceMetrics:
    @pytest.fixture()
    def newest(self):
        return parse_metrics(XE, server="xe").requests[0]

    def test_token_and_speed_values(self, newest):
        assert newest.prompt_total == 2942
        assert newest.prompt_read == 58
        assert newest.reused == 2884
        assert newest.output_tokens == 476
        assert newest.decode_tok_s == pytest.approx(73.5)
        assert newest.duration_s == pytest.approx(7.0)
        # prefill: actually processed tokens over the prefill time
        assert d.safe_div(newest.prompt_read, newest.prompt_ms / 1000.0) == pytest.approx(
            114.44, abs=0.01
        )

    def test_reuse_hit_and_mtp_values(self, newest):
        assert d.prefix_reuse_fraction(newest) == pytest.approx(0.9803, abs=0.0001)
        assert newest.hit_rate == pytest.approx(0.961)
        assert d.mtp_acceptance(newest.drafts_accepted, newest.drafts_offered) == (
            pytest.approx(0.4712, abs=0.0001)
        )

    def test_ttft_value(self, newest):
        assert d.request_ttft_s(newest) == pytest.approx(0.532)

    def test_conversation_cache_scope_diverges_on_xe(self):
        """cc.requests/requests_reused count the retained window (4/3);
        cc.reused_tokens/prompt_tokens mirror the lifetime totals (594
        requests) — the two scopes must never be presented as one."""
        snap = parse_metrics(XE, server="xe")
        cc = snap.conversation_cache
        assert (cc.requests, cc.requests_reused) == (4, 3)
        assert cc.reused_tokens == snap.totals.reused == 64_715_345
        assert cc.prompt_tokens == snap.totals.prompt_tokens == 66_892_906
        assert snap.totals.requests == 594  # the lifetime counter

    def test_unavailable_metrics_stay_unavailable(self):
        snap = parse_metrics(XE, server="xe")
        # no total-expert count -> expert coverage stays None (never 0)
        assert snap.engine.experts is None
        assert d.expert_coverage(snap) is None
        # no disk-cache fields -> every disk value stays None
        cc = snap.conversation_cache
        assert cc.disk_on is None and cc.disk_files is None and cc.disk_mib is None
        # no engine generation on XeStrata
        assert snap.engine.gen is None
        # no declared drafting mechanism -> the header cannot claim one
        assert snap.engine.drafting is None


# ---------------------------------------------------------------------------
# 5. screens fed by the real XeStrata fixture
# ---------------------------------------------------------------------------


class TestXeScreens:
    @pytest.mark.asyncio
    async def test_requests_screen_populated(self, tmp_path):
        app = make_app(tmp_path, FakeFetcher(XE))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_view(app, pilot, "requests")
            table = app.screen.query_one("#req-table", DataTable)
            assert table.row_count == 4
            assert app.screen.query_one("#req-pager-range").render().plain == "1–4 of 4"
            # newest first: TTFT of the captured request (532 ms -> 0.53s)
            hs = headers(table)
            cells = row_cells(table, 0)
            assert cells[hs.index("TTFT")].strip() == "0.53s"
            assert cells[hs.index("tok/s")].strip() == "73.5"
            assert cells[hs.index("Reuse")].strip() == "98.0%"
            # the oldest row (last) carries the 1414.7 ms request
            assert row_cells(table, 3)[hs.index("TTFT")].strip() == "1.41s"

    @pytest.mark.asyncio
    async def test_requests_detail_reference_values(self, tmp_path):
        app = make_app(tmp_path, FakeFetcher(XE))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_view(app, pilot, "requests")
            sc = app.screen
            # row 0 = the captured newest request (synthetic id in the title)
            title = sc.query_one("#req-detail-title").render().plain
            snap = parse_metrics(XE, server="xe")
            assert snap.requests[0].id in title
            assert sc.query_one("#rd-ttft", KvRow)._value == "0.53s"
            assert sc.query_one("#rd-prompt-total", KvRow)._value == "2.9K"
            assert sc.query_one("#rd-cache", KvRow)._value == "2.9K"
            assert sc.query_one("#rd-processed", KvRow)._value == "58"
            assert sc.query_one("#rd-reuse", KvRow)._value == "98.03%"
            assert sc.query_one("#rd-output", KvRow)._value == "476"
            assert sc.query_one("#rd-prefill", KvRow)._value == "114 tok/s"
            assert sc.query_one("#rd-decode", KvRow)._value == "73.5 tok/s"
            assert sc.query_one("#rd-mtp", KvRow)._value == "47.1% (213/452)"
            assert sc.query_one("#rd-expert", KvRow)._value == "96.1%"
            assert sc.query_one("#rd-duration", KvRow)._value == "7.0s"

    @pytest.mark.asyncio
    async def test_requests_row_selection_with_synthetic_ids(self, tmp_path):
        """Row identity and selection survive paging with synthetic ids."""
        app = make_app(tmp_path, FakeFetcher(XE))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_view(app, pilot, "requests")
            table = app.screen.query_one("#req-table", DataTable)
            keys = list(table._data.keys())
            assert len(set(keys)) == 4  # unique row keys
            table.move_cursor(row=3)  # the oldest request
            await pilot.pause()
            await pilot.pause()
            sc = app.screen
            snap = parse_metrics(XE, server="xe")
            oldest = snap.requests[-1]  # newest-first list -> last is oldest
            assert oldest.id in sc.query_one("#req-detail-title").render().plain
            # the oldest request: no reuse, full prompt read, 34.9% MTP
            assert sc.query_one("#rd-reuse", KvRow)._value == "0.00%"
            assert sc.query_one("#rd-processed", KvRow)._value == "1.5K"
            assert sc.query_one("#rd-mtp", KvRow)._value == "34.9% (59/169)"
            assert sc.query_one("#rd-ttft", KvRow)._value == "1.41s"

    @pytest.mark.asyncio
    async def test_overview_ttft_and_recent_requests(self, tmp_path):
        app = make_app(tmp_path, FakeFetcher(XE))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_view(app, pilot, "overview")
            table = app.screen.query_one("#ov-table", DataTable)
            assert table.row_count == 4
            hs = headers(table)
            assert "TTFT" in hs
            assert row_cells(table, 0)[hs.index("TTFT")].strip() == "0.53"
            assert row_cells(table, 0)[hs.index("Expert")].strip() == "96.1%"
            # the model line identifies the anonymized fixture model
            assert "anon-model-flash-next-iq3_s" in screen_text(app)

    @pytest.mark.asyncio
    async def test_history_charts_populated(self, tmp_path):
        app = make_app(tmp_path, FakeFetcher(XE))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_view(app, pilot, "history")
            sc = app.screen
            assert "73.5 tok/s" in sc.query_one("#hist-chart-decode-val").render().plain
            assert "4 req" in sc.query_one("#hist-chart-decode-val").render().plain
            assert "114 tok/s" in sc.query_one("#hist-chart-prefill-val").render().plain
            assert "47.1%" in sc.query_one("#hist-chart-mtp-val").render().plain
            assert "2.9K" in sc.query_one("#hist-chart-context-val").render().plain
            # every one of the four charts holds the same 4 samples
            session = app.sessions.get("xe")
            assert len(session.request_history) == 4

    @pytest.mark.asyncio
    async def test_cache_per_request_charts_populated(self, tmp_path):
        app = make_app(tmp_path, FakeFetcher(XE))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_view(app, pilot, "cache")
            session = app.sessions.get("xe")
            # expert hit rate: 91.3 / 92.7 / 94.4 / 96.1 % (oldest first)
            hits = [v for _, v in session.expert_hit_ring]
            assert hits == pytest.approx([91.3, 92.7, 94.4, 96.1])
            # prefix reuse: a true 0% is a sample, the rest ~98%
            reuse = [v for _, v in session.prefix_reuse_ring]
            assert reuse[0] == pytest.approx(0.0)
            assert reuse[1:] == pytest.approx([98.48, 98.49, 98.03], abs=0.01)
            ec_val = app.screen.query_one("#cache-chart-ec-val").render().plain
            assert "last 96.1%" in ec_val and "4 req" in ec_val
            pf_val = app.screen.query_one("#cache-chart-prefix-val").render().plain
            assert "last 98.0%" in pf_val and "4 req" in pf_val

    @pytest.mark.asyncio
    async def test_prefix_reuse_scope_labels_when_scopes_diverge(self, tmp_path):
        """XeStrata: 4 kept requests vs 594 lifetime — the panel must label
        the two scopes instead of mixing them silently."""
        app = make_app(tmp_path, FakeFetcher(XE))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_view(app, pilot, "cache")
            sc = app.screen
            assert sc.query_one("#cache-prefix-req", KvRow)._label == (
                "Requests reused (history)"
            )
            assert sc.query_one("#cache-prefix-tokens", KvRow)._label == (
                "Reused tokens (totals)"
            )
            assert sc.query_one("#cache-prefix-prompt", KvRow)._label == (
                "Prompt tokens (totals)"
            )
            assert sc.query_one("#cache-prefix-req", KvRow)._value == "3 / 4"
            assert sc.query_one("#cache-prefix-tokens", KvRow)._value == "64.72M"
            assert sc.query_one("#cache-prefix-prompt", KvRow)._value == "66.89M"

    @pytest.mark.asyncio
    async def test_prefix_reuse_labels_plain_when_scopes_coincide(self, tmp_path):
        """Strata fixture: 11 == 11 — the window IS the whole lifetime, the
        labels stay unannotated (no change for existing users)."""
        app = make_app(
            tmp_path, FakeFetcher(STRATA),
            servers={"strata": ServerConfig("strata", "Strata", URL_STRATA)},
            default="strata",
        )
        async with app.run_test(size=(102, 50)) as pilot:
            await open_view(app, pilot, "cache")
            sc = app.screen
            assert sc.query_one("#cache-prefix-req", KvRow)._label == "Requests reused"
            assert sc.query_one("#cache-prefix-tokens", KvRow)._label == "Reused tokens"
            assert sc.query_one("#cache-prefix-prompt", KvRow)._label == "Prompt tokens"

    @pytest.mark.asyncio
    async def test_expert_coverage_and_disk_cache_stay_dashed(self, tmp_path):
        """What XeStrata does not provide must render as — , never 0."""
        app = make_app(tmp_path, FakeFetcher(XE))
        async with app.run_test(size=(102, 50)) as pilot:
            await open_view(app, pilot, "cache")
            sc = app.screen
            assert sc.query_one("#cache-ec-slots").render().plain.strip() == "—"
            assert sc.query_one("#cache-disk-on", KvRow)._value == "—"
            assert sc.query_one("#cache-disk-files", KvRow)._value == "—"
            assert sc.query_one("#cache-disk-size", KvRow)._value == "—"


# ---------------------------------------------------------------------------
# 6. switching between the two servers
# ---------------------------------------------------------------------------


class TestServerSwitching:
    @pytest.mark.asyncio
    async def test_switch_strata_xe_strata_no_contamination(self, tmp_path):
        class TwoServerFetcher:
            def __init__(self):
                self.calls = []

            async def fetch(self, url, server="", full=False):
                self.calls.append((server, full))
                raw = XE if server == "xe" else STRATA
                return FetchResult(snapshot=parse_metrics(raw, server=server), raw=raw)

            async def aclose(self):
                pass

        fetcher = TwoServerFetcher()
        app = make_app(
            tmp_path, fetcher,
            servers={
                "strata": ServerConfig("strata", "Strata", URL_STRATA),
                "xe": ServerConfig("xe", "XeStrata", URL_XE),
            },
            default="strata",
        )
        async with app.run_test(size=(102, 50)):
            await first_tick(app)  # strata watched first
            strata_session = app.sessions.get("strata")
            assert len(strata_session.request_records) == 11
            assert all(r.id.startswith("req-") for r in strata_session.request_records)

            app.select_server("xe")  # switch to XeStrata
            await asyncio.sleep(0.05)
            await asyncio.sleep(0.05)
            xe_session = app.sessions.get("xe")
            assert len(xe_session.request_records) == 4
            assert all(r.id.startswith("t:") for r in xe_session.request_records)
            # strata's history is untouched by the switch
            assert len(strata_session.request_records) == 11

            app.select_server("strata")  # and back
            await asyncio.sleep(0.05)
            await asyncio.sleep(0.05)
            assert len(strata_session.request_records) == 11
            assert len(xe_session.request_records) == 4
            # each server keeps its own namespace — nothing mixed
            assert not any(r.id.startswith("t:") for r in strata_session.request_records)
            assert not any(r.id.startswith("req-") for r in xe_session.request_records)


class TestXeConnectSequence:
    @pytest.mark.asyncio
    async def test_empty_connect_then_requests_fill_everything(self, tmp_path):
        """The reproduced scenario end-to-end: the monitor connects while
        XeStrata has no finished requests; the four that complete afterwards
        must reach the shared buffer (Requests table, History charts, Cache
        per-request charts)."""
        empty = copy.deepcopy(XE)
        empty["requests"] = []
        empty["requests_kept"] = 0
        app = make_app(tmp_path, StepFetcher([empty, XE, XE]))
        async with app.run_test(size=(102, 50)) as pilot:
            await first_tick(app)  # full fetch: empty history
            session = app.sessions.get("xe")
            assert session.seen_snapshot
            assert len(session.request_records) == 0
            await tick(app)  # standard poll: the 4 completed requests arrive
            assert len(session.request_records) == 4
            assert len(session.expert_hit_ring) == 4
            assert len(session.prefix_reuse_ring) == 4
            await open_view(app, pilot, "requests")
            table = app.screen.query_one("#req-table", DataTable)
            assert table.row_count == 4
            assert app.screen.query_one("#req-pager-range").render().plain == "1–4 of 4"


# ---------------------------------------------------------------------------
# 7. integration smoke test — all six screens, both fixtures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected_rows,expected_records",
    [
        pytest.param(XE, 4, 4, id="xestrata"),
        pytest.param(STRATA, 11, 11, id="strata"),
    ],
)
class TestSixScreenSmoke:
    @pytest.mark.asyncio
    async def test_all_screens_render_with_fixture(self, tmp_path, raw, expected_rows,
                                                    expected_records):
        servers = {"xe": ServerConfig("xe", "XeStrata", URL_XE)}
        default = "xe"
        if raw is STRATA:
            servers = {"strata": ServerConfig("strata", "Strata", URL_STRATA)}
            default = "strata"
        app = make_app(tmp_path, FakeFetcher(raw), servers=servers, default=default)
        async with app.run_test(size=(102, 50)) as pilot:
            # 1. Overview — recent requests table + charts
            await open_view(app, pilot, "overview")
            table = app.screen.query_one("#ov-table", DataTable)
            assert table.row_count == expected_rows
            assert len(app.screen.query_one("#ov-decode-chart")._series) > 0

            # 2. Requests — full history table + pager + detail
            await open_view(app, pilot, "requests")
            table = app.screen.query_one("#req-table", DataTable)
            assert table.row_count == expected_rows
            assert app.screen.query_one("#req-pager-range").render().plain == (
                f"1–{expected_rows} of {expected_records}"
            )
            assert app.screen.query_one("#rd-ttft", KvRow)._value != "—"

            # 3. Cache — panels + the two per-request charts fed
            await open_view(app, pilot, "cache")
            session = app.sessions.get(default)
            assert len(session.expert_hit_ring) == expected_records
            assert len(session.prefix_reuse_ring) == expected_records

            # 4. Hardware — static line + the server history charts
            await open_view(app, pilot, "hardware")
            static = app.screen.query_one("#hw-static-line").render().plain
            assert static  # gpu · cpu · cores rendered
            assert len(app.screen.query_one("#hw-chart-gpu_util")._series) == 60

            # 5. History — session/totals panels + four per-request charts
            await open_view(app, pilot, "history")
            assert "req" in app.screen.query_one("#hist-chart-decode-val").render().plain
            hist_session = app.sessions.get(default)
            assert len(hist_session.request_history) == expected_records

            # 6. Servers — the configured server list
            await open_view(app, pilot, "servers")
            srv_table = app.screen.query_one("#srv-table", DataTable)
            assert srv_table.row_count == 1

            # no crash anywhere: the app is still alive and polling
            await tick(app)
            assert app.sessions.get(default).poll_count >= 2