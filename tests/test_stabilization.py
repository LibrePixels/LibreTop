"""Stabilization regression tests (consolidated audits: Qwen F-01..F-12 and
the external ChatGPT audit A-01..A-14).

Every test here reproduces an original problem and pins the fixed semantics:
it fails on the pre-stabilization implementation and must stay green after
the fix. Session-level tests drive :class:`ServerSession` directly; app-level
tests use the same mocked-fetcher pattern as ``test_full_history.py``. All
HTTP is mocked; the repository config is never touched.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from libretop.app import FULL_RETRIES, StrataMonitor
from libretop.client import FetchResult, HttpxMetricsFetcher
from libretop.config import MonitorConfig, ServerConfig
from libretop.history import FetchError, ServerSession
from libretop.models import EngineInfo, MetricsSnapshot, RequestRecord, Totals

URL_A = "http://127.0.0.1:8081"
FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# helpers (shared with test_full_history.py by design, not by import)
# ---------------------------------------------------------------------------


def rec(rid: str | None = "r1", **kw) -> RequestRecord:
    return RequestRecord(id=rid, **kw)


def records(n: int, prefix: str = "r", decode: float = 100.0, hit: float = 0.5,
            time_base: float = 1000.0) -> list:
    """``n`` request records, newest first (``{prefix}0000`` is the newest)."""
    out = []
    for i in range(n):
        out.append(
            rec(
                f"{prefix}{i:04d}",
                decode_tok_s=decode,
                hit_rate=hit,
                reused=10,
                prompt_tokens=100,
                prompt_total=100,
                prompt_read=90,
                prompt_ms=1000.0,
                output_tokens=50,
                duration_s=1.5,
                first_engine_token_s=0.1,
                drafts_accepted=3,
                drafts_offered=5,
                finish="stop",
                time=time_base - i * 30.0,
            )
        )
    return out


def snap(requests=None, gen: int = 1, time: float = 1000.0,
         totals_requests: int | None = None, kept: int | None = None) -> MetricsSnapshot:
    s = MetricsSnapshot(server="s")
    s.time = time
    s.engine = EngineInfo(gen=gen, model="m1")
    s.totals = Totals(requests=totals_requests)
    if requests:
        s.requests = requests
    s.requests_kept = kept if kept is not None else (len(requests) if requests else 0)
    return s


def ok(requests=None, **kw) -> FetchResult:
    return FetchResult(snapshot=snap(requests=requests, **kw), raw={})


def snap_t(totals: dict | None = None, requests=None, gen: int = 1,
           time: float = 1000.0) -> MetricsSnapshot:
    """A snapshot with explicit totals counters (A-05 / A-06 tests)."""
    s = MetricsSnapshot(server="s")
    s.time = time
    s.engine = EngineInfo(gen=gen, model="m1")
    s.totals = Totals(**(totals or {}))
    if requests:
        s.requests = requests
    return s


def make_fetcher(handler) -> HttpxMetricsFetcher:
    """The real fetcher class with a mocked transport (A-07 tests)."""
    fetcher = HttpxMetricsFetcher.__new__(HttpxMetricsFetcher)
    fetcher._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return fetcher


class FetchRecorder:
    """Mock fetcher recording every call; ``standard``/``full`` answer."""

    def __init__(self, standard=None, full=None):
        self.standard = standard
        self.full = full
        self.calls: list[tuple[str, str, bool]] = []

    @staticmethod
    def _resolve(value):
        return value() if callable(value) else value

    async def fetch(self, url, server="", full=False):
        self.calls.append((url, server, full))
        result = self._resolve(self.full if full else self.standard)
        if result is None:
            return FetchResult(error=FetchError("offline", "not scripted"))
        return result

    async def aclose(self):
        pass


def make_app(tmp_path, fetcher, servers=None, default="strata"):
    if servers is None:
        servers = {"strata": ServerConfig("strata", "Strata", "http://127.0.0.1:8081")}
    cfg = MonitorConfig(
        servers=servers,
        default_server=default,
        refresh_interval=30.0,
    )
    return StrataMonitor(config=cfg, fetcher=fetcher, config_path=tmp_path / "config.toml")


async def first_tick(app):
    await asyncio.sleep(0.05)


async def tick(app):
    app.refresh_now()
    await asyncio.sleep(0.05)


def full_calls(recorder, server=None):
    return [c for c in recorder.calls if c[2] and (server is None or c[1] == server)]


# ---------------------------------------------------------------------------
# A-01: dedup + chronological order across full / standard / full sequences
# ---------------------------------------------------------------------------


class TestHistoryMerge:
    def test_full_standard_full_preserves_exact_order(self):
        """ChatGPT-audit reproduction: full 500 -> standard 12 -> full 500
        (overlapping ids). The re-baselined seen-id set forgot the buffer's
        older ids, so the third fetch re-appended 488 old records and wrecked
        the chronological order. The merged buffer must stay exact."""
        s = ServerSession("s")
        s.observe(snap(requests=records(500), kept=500))
        s.observe(snap(requests=records(12), kept=500))
        s.observe(snap(requests=records(500), kept=500))
        ids = [r.id for r in s.request_records]
        assert len(ids) == len(set(ids)), "duplicate request ids in the buffer"
        assert ids == [f"r{i:04d}" for i in range(499, -1, -1)], (
            "buffer must stay oldest-first chronological across the merge"
        )

    def test_repeated_full_fetches_are_idempotent(self):
        s = ServerSession("s")
        s.observe(snap(requests=records(500), kept=500))
        for _ in range(4):
            s.observe(snap(requests=records(500), kept=500))
        assert len(s.request_records) == 500
        assert [r.id for r in s.request_records] == [
            f"r{i:04d}" for i in range(499, -1, -1)
        ]
        assert len(s.request_history) == 500

    def test_cache_rings_not_double_sampled_on_refetch(self):
        """expert_hit_ring must sample every request exactly once, even when
        a full fetch re-sends records already buffered. Distinct hit rates per
        record make double sampling observable."""
        s = ServerSession("s")
        batch = records(500)
        for i, r in enumerate(batch):
            r.hit_rate = i / 1000.0  # r0000 -> 0.0 ... r0499 -> 0.499
        s.observe(snap(requests=batch, kept=500))
        expected = [round((499 - i) / 10.0, 6) for i in range(500)]  # oldest first
        assert s.expert_hit_ring.values == pytest.approx(expected)
        s.observe(snap(requests=records(12), kept=500))       # standard poll
        s.observe(snap(requests=batch, kept=500))             # full re-fetch
        assert s.expert_hit_ring.values == pytest.approx(expected), (
            "a re-sent request must never be sampled twice into the rings"
        )

    def test_gap_fill_inserts_older_records_in_chronological_order(self):
        """A standard poll can skip records (window of 12); a later full fetch
        reveals the skipped ones — they are OLDER than the buffer tail and
        must land before it, not be appended after it."""
        s = ServerSession("s")
        s.observe(snap(requests=records(500), kept=500))
        # newest-12 of a newer batch; the older 488 of that batch are skipped
        s.observe(snap(requests=records(12, prefix="n", time_base=20000.0), kept=500))
        # the full fetch reveals the skipped batch
        s.observe(snap(requests=records(500, prefix="n", time_base=20000.0), kept=500))
        ids = [r.id for r in s.request_records]
        assert ids == [f"n{i:04d}" for i in range(499, -1, -1)], (
            "gap-filled records must be merged in server order"
        )

    def test_partial_window_merge_with_server_turnover(self):
        """Server deque turned over between polls: the buffer keeps its
        older (server-evicted) records as a prefix, the response follows in
        server order, overlap dedups, capacity holds."""
        s = ServerSession("s")
        s.observe(snap(requests=records(500), kept=500))
        # a newer batch partly observed via a standard poll
        s.observe(snap(requests=records(12, prefix="n", time_base=20000.0), kept=500))
        # 500 + 12 merged -> the 12 oldest r* dropped
        assert [r.id for r in s.request_records][0] == "r0487"
        # full fetch of the server's current deque (only the n batch remains)
        s.observe(snap(requests=records(500, prefix="n", time_base=20000.0), kept=500))
        ids = [r.id for r in s.request_records]
        assert len(ids) == 500
        assert ids == [f"n{i:04d}" for i in range(499, -1, -1)]

    def test_idless_records_seeded_once_never_reduplicated(self):
        """Records without a usable id cannot be deduped across polls: they
        seed once and are never re-added (no unbounded duplication)."""
        s = ServerSession("s")
        batch = [rec("", decode_tok_s=100.0, hit_rate=0.5, finish="stop")] + records(11)
        s.observe(snap(requests=batch, kept=12))
        assert len(s.request_records) == 12
        s.observe(snap(requests=batch, kept=12))   # same window again
        s.observe(snap(requests=batch, kept=12))
        assert len(s.request_records) == 12, "idless record duplicated across polls"

    def test_bounded_over_many_shifting_polls(self):
        """Long-run boundedness: many overlapping polls never grow the buffer
        or the rings beyond capacity (the merge needs no growing id set)."""
        s = ServerSession("s")
        s.observe(snap(requests=records(500), kept=500))
        for k in range(60):
            # a sliding window of 12 over a stream of fresh requests
            window = records(12, prefix=f"s{k:03d}", time_base=20000.0 + k * 400.0)
            s.observe(snap(requests=window, kept=500))
            assert len(s.request_records) <= 500
            assert len(s.request_history) <= 500
            assert len(s.expert_hit_ring) <= 500
            assert len(s.prefix_reuse_ring) <= 500
        ids = [r.id for r in s.request_records]
        assert len(ids) == len(set(ids))

    def test_cache_rings_follow_the_merged_buffer_order(self):
        """B-01: a record that lands late (a gap filled by a later full
        fetch) must keep its true chronological position in BOTH per-request
        cache rings — they are derived from the same merged buffer as the
        History charts, not appended as records happen to arrive.
        Reproduction sequence (ids newest first): [3,2,1] -> [6,5] ->
        [6,5,4,3,2,1]; request 4 arrives last but belongs between 3 and 5."""
        s = ServerSession("s")

        def batch(ids):  # ids newest first — the response order
            return [
                rec(
                    str(i),
                    hit_rate=i / 10.0,
                    prompt_total=100,
                    prompt_tokens=100,
                    reused=i,
                    finish="stop",
                )
                for i in ids
            ]

        s.observe(snap(requests=batch([3, 2, 1]), kept=6))
        s.observe(snap(requests=batch([6, 5]), kept=6))
        s.observe(snap(requests=batch([6, 5, 4, 3, 2, 1]), kept=6))
        assert [r.id for r in s.request_records] == ["1", "2", "3", "4", "5", "6"]
        # hit_rate = id/10 -> ring stores id*10, in request order
        assert s.expert_hit_ring.values == pytest.approx([10, 20, 30, 40, 50, 60])
        # reused = id, prompt_total = 100 -> ring stores id, in request order
        assert s.prefix_reuse_ring.values == pytest.approx([1, 2, 3, 4, 5, 6])

    @pytest.mark.asyncio
    async def test_switch_back_full_does_not_duplicate_buffer(self, tmp_path):
        """App level: switch away and back re-fetches in full; the existing
        buffer must merge (stay 500, exact order), never duplicate/reorder."""
        fr = FetchRecorder(standard=ok(records(12), kept=500),
                           full=ok(records(500), kept=500))
        app = make_app(tmp_path, fr, servers={
            "a": ServerConfig("a", "A", "http://a:8081"),
            "b": ServerConfig("b", "B", "http://b:8082"),
        }, default="a")
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            app.cycle_server()                    # -> b
            await asyncio.sleep(0.05)
            app.cycle_server()                    # -> back to a
            await asyncio.sleep(0.05)
            assert len(full_calls(fr, "a")) == 2  # initial + switch-back
            ids = [r.id for r in app.sessions.get("a").request_records]
            assert len(ids) == 500
            assert ids == [f"r{i:04d}" for i in range(499, -1, -1)]

    @pytest.mark.asyncio
    async def test_outage_recovery_merges_missed_requests_in_order(self, tmp_path):
        """App level: full seed -> standard poll -> outage -> recovery full
        fetch. The recovery response re-sends the whole server deque plus the
        requests finished during the outage; the merge must keep the buffer
        chronological instead of re-appending the already-buffered old ids."""
        caught = {"reqs": records(500)}
        down = FetchResult(error=FetchError("offline", "refused"))
        fr = FetchRecorder(
            standard=ok(records(12), kept=500),
            full=lambda: ok(caught["reqs"], kept=len(caught["reqs"])),
        )
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)                 # full seed: 500
            session = app.sessions.get("strata")
            assert len(session.request_records) == 500
            await tick(app)                       # standard poll (seen -> 12)
            fr.standard = down                    # the server goes down
            await tick(app)
            assert session.last_error is not None
            # during the outage 3 more requests finished
            caught["reqs"] = [
                rec("m2", finish="stop", time=1030.0),
                rec("m1", finish="stop", time=1020.0),
                rec("m0", finish="stop", time=1010.0),
            ] + records(500)
            fr.standard = ok(records(12), kept=500)
            await tick(app)                       # recovery: full fetch
            ids = [r.id for r in session.request_records]
            assert len(ids) == 500
            assert ids[-3:] == ["m0", "m1", "m2"], (
                "missed requests must merge in chronological order after the seed"
            )
            assert ids[:-3] == [f"r{i:04d}" for i in range(496, -1, -1)], (
                "the re-sent server deque must not reorder or duplicate the buffer"
            )


# ---------------------------------------------------------------------------
# A-02: full-fetch failure handling — transient errors never permanently
#       disable full history; only a successful-but-ignored response does
# ---------------------------------------------------------------------------


def err(kind: str, msg: str = "boom") -> FetchResult:
    return FetchResult(error=FetchError(kind, msg))


class TestFullFetchFailureHandling:
    @pytest.mark.asyncio
    async def test_full_timeout_falls_back_and_is_not_unsupported(self, tmp_path):
        """F-01 reproduction: a transient timeout on the full fetch must NOT
        mark the server unsupported. The tick falls back to standard (polling
        keeps working) and the failure retries are bounded."""
        fr = FetchRecorder(standard=ok(records(12), kept=500), full=err("timeout"))
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert fr.calls[0] == (URL_A, "strata", True)
            assert fr.calls[1] == (URL_A, "strata", False)  # same-tick fallback
            assert "strata" not in app._full_unsupported, (
                "a transient timeout is not evidence of non-support"
            )
            assert len(app.sessions.get("strata").request_records) == 12
            # bounded retries, then standard-only — never a per-tick full fetch
            for _ in range(6):
                await tick(app)
            attempts = len(full_calls(fr))
            assert attempts <= 3, f"full attempts must stay bounded, got {attempts}"
            assert "strata" not in app._full_unsupported
            assert app.sessions.get("strata").last_snapshot is not None

    @pytest.mark.asyncio
    async def test_full_offline_is_not_unsupported(self, tmp_path):
        fr = FetchRecorder(standard=ok(records(12), kept=500), full=err("offline"))
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert "strata" not in app._full_unsupported
            assert app.sessions.get("strata").last_snapshot is not None

    @pytest.mark.asyncio
    async def test_http_500_on_full_is_transient(self, tmp_path):
        """A server error (500) on ?requests=all says nothing about support —
        it must not permanently disable full history."""
        fr = FetchRecorder(standard=ok(records(12), kept=500),
                           full=err("http_error", "HTTP 500"))
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert "strata" not in app._full_unsupported
            assert fr.calls[1] == (URL_A, "strata", False)  # standard fallback
            await tick(app)
            assert "strata" not in app._full_unsupported

    @pytest.mark.asyncio
    async def test_http_429_on_full_is_transient(self, tmp_path):
        fr = FetchRecorder(standard=ok(records(12), kept=500),
                           full=err("http_error", "HTTP 429"))
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert "strata" not in app._full_unsupported

    @pytest.mark.asyncio
    async def test_bad_json_on_full_is_transient(self, tmp_path):
        fr = FetchRecorder(standard=ok(records(12), kept=500),
                           full=err("bad_json", "not valid JSON"))
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert "strata" not in app._full_unsupported
            assert fr.calls[1] == (URL_A, "strata", False)

    @pytest.mark.asyncio
    async def test_recovering_server_regains_full_history(self, tmp_path):
        """The required recovery path: one transient full-fetch timeout, then
        the next full attempt succeeds and seeds the complete history."""
        state = {"full_ok": False}

        def full_answer():
            if state["full_ok"]:
                return ok(records(500), kept=500)
            return err("timeout")

        fr = FetchRecorder(standard=ok(records(12), kept=500), full=full_answer)
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)                 # full times out -> 12 seeded
            assert len(app.sessions.get("strata").request_records) == 12
            state["full_ok"] = True
            await tick(app)                       # bounded retry succeeds
            session = app.sessions.get("strata")
            assert len(session.request_records) == 500, (
                "the full history must be recovered after a transient timeout"
            )
            assert "strata" not in app._full_unsupported

    @pytest.mark.asyncio
    async def test_genuinely_rejecting_server_settles_to_standard(self, tmp_path):
        """A server answering 404 to ?requests=all: same-tick fallback,
        bounded retries, then standard-only polling — and still NOT the
        permanent 'unsupported' verdict (only ignored-parameter evidence is)."""
        fr = FetchRecorder(standard=ok(records(12), kept=500),
                           full=err("http_error", "HTTP 404"))
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert fr.calls == [(URL_A, "strata", True), (URL_A, "strata", False)]
            assert "strata" not in app._full_unsupported
            for _ in range(6):
                await tick(app)
            assert len(full_calls(fr)) <= 3, "full attempts must stay bounded"
            assert app.sessions.get("strata").last_snapshot is not None

    @pytest.mark.asyncio
    async def test_ignored_parameter_on_full_response_is_permanent(self, tmp_path):
        """The one convincing evidence: a SUCCESSFUL full response that still
        carries fewer requests than requests_kept -> permanently unsupported."""
        fr = FetchRecorder(standard=ok(records(12), kept=500),
                           full=ok(records(12), kept=500))
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert "strata" in app._full_unsupported
            for _ in range(3):
                await tick(app)
            assert len(full_calls(fr)) == 1, "no further full attempts"


# ---------------------------------------------------------------------------
# A-03: full-fetch trigger decoupled from session existence
# ---------------------------------------------------------------------------


class TestHistoryInitState:
    @pytest.mark.asyncio
    async def test_precreated_session_still_fetches_full_first(self, tmp_path):
        """F-03 reproduction: creating the session (e.g. by an early state
        refresh) must NOT suppress the first-connection full fetch."""
        fr = FetchRecorder(standard=ok(records(12), kept=500),
                           full=ok(records(500), kept=500))
        app = make_app(tmp_path, fr)
        app.sessions.get("strata")  # pre-create the session before the first poll
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert fr.calls[0][2] is True, (
                "first poll must be full even with a pre-created session"
            )
            assert len(app.sessions.get("strata").request_records) == 500

    @pytest.mark.asyncio
    async def test_removal_and_readd_fetches_full_again(self, tmp_path):
        """Deleting and re-adding a server under the same key starts from a
        fresh history-init state (full fetch again)."""
        fr = FetchRecorder(standard=ok(records(12), kept=500),
                           full=ok(records(500), kept=500))
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert len(app.sessions.get("strata").request_records) == 500
            app.remove_server("strata")
            app.add_server("Strata", "127.0.0.1", "8081")  # same key, fresh start
            await asyncio.sleep(0.05)
            assert len(full_calls(fr)) == 2
            assert len(app.sessions.get("strata").request_records) == 500


# ---------------------------------------------------------------------------
# A-04: gap detection between standard polls (cumulative counter vs. observed
#       new records — no assumption of sequential ids)
# ---------------------------------------------------------------------------


class TestGapDetection:
    def test_gap_detected_when_counter_ahead_of_observations(self):
        s = ServerSession("s")
        s.observe(snap(requests=records(12), totals_requests=100))   # baseline
        # 12 more finished, all 12 observed -> no gap
        s.observe(snap(requests=records(12, prefix="a"), totals_requests=112))
        assert s.gap_detected is False
        # 18 more finished but only 12 could be observed -> gap of 6
        s.observe(snap(requests=records(12, prefix="b"), totals_requests=130))
        assert s.gap_detected is True

    def test_no_gap_on_restart_or_model_change(self):
        s = ServerSession("s")
        s.observe(snap(requests=records(12), totals_requests=100))
        # engine restart: the counter resets — never a "gap"
        s.observe(snap(requests=records(12, prefix="a"), gen=2, totals_requests=3))
        assert s.gap_detected is False
        # model change: the per-request history is dropped by design
        s2 = ServerSession("s")
        s2.observe(snap(requests=records(12), totals_requests=100))
        snap_m = snap(requests=records(12, prefix="b"), totals_requests=140)
        snap_m.engine.model = "m2"
        s2.observe(snap_m)
        assert s2.gap_detected is False

    def test_no_gap_on_missing_counter_or_idless_window(self):
        s = ServerSession("s")
        s.observe(snap(requests=records(12), totals_requests=100))
        # incomplete metrics: the counter is missing -> no detection
        s.observe(snap(requests=records(12, prefix="a"), totals_requests=None))
        assert s.gap_detected is False
        # a window carrying idless records cannot be counted reliably:
        # the counter jumps by 20, but one window record has no id
        s2 = ServerSession("s")
        s2.observe(snap(requests=records(12), totals_requests=100))
        window = records(12, prefix="b")
        window[3].id = ""  # one record without a usable id
        s2.observe(snap(requests=window, totals_requests=120))
        assert s2.gap_detected is False, (
            "an idless record makes the observed count unreliable"
        )

    @pytest.mark.asyncio
    async def test_gap_schedules_one_shot_full_fetch(self, tmp_path):
        """App level: the cumulative counter advances by more than the records
        a standard poll observed -> one full fetch is scheduled and fills the
        gap; afterwards polling is standard again."""
        fr = FetchRecorder(
            standard=_state_machine([
                ok(records(12, prefix="a"), kept=500, totals_requests=112),
                ok(records(12, prefix="b"), kept=500, totals_requests=130),
            ]),
            full=_state_machine([
                ok(records(12), kept=12, totals_requests=100),                    # seed
                ok(records(18, prefix="g", time_base=20000.0), kept=18,
                   totals_requests=130),                                          # gap fill
            ]),
        )
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)                 # full seed (12, totals=100)
            session = app.sessions.get("strata")
            assert session.gap_detected is False
            await tick(app)                       # 12 observed == 12 counted
            assert session.gap_detected is False
            assert "strata" not in app._full_pending
            await tick(app)                       # 18 counted, 12 observed
            assert session.gap_detected is True
            assert "strata" in app._full_pending, "the gap must schedule a full fetch"
            await tick(app)                       # the full fetch lands
            ids = [r.id for r in session.request_records]
            assert len(ids) == 54
            assert ids[-18:] == [f"g{i:04d}" for i in range(17, -1, -1)], (
                "the gap-filled records merge in chronological order"
            )
            assert "strata" not in app._full_pending

    @pytest.mark.asyncio
    async def test_gap_full_fetch_does_not_loop_on_server_side_loss(self, tmp_path):
        """A full response IS the server's complete truth: a gap remaining
        after it (records lost server-side) must never schedule another full
        fetch — no per-poll full-fetch loop."""
        fr = FetchRecorder(
            standard=_state_machine([
                ok(records(12, prefix="a"), kept=500, totals_requests=130),
                ok(records(12, prefix="c"), kept=500, totals_requests=160),
            ]),
            full=_state_machine([
                ok(records(12), kept=12, totals_requests=100),                    # seed
                ok(records(12, prefix="b"), kept=12, totals_requests=160),        # gap full
            ]),
        )
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)                 # full seed (12, totals=100)
            session = app.sessions.get("strata")
            await tick(app)                       # 30 counted, 12 observed -> gap
            assert session.gap_detected is True
            assert "strata" in app._full_pending
            await tick(app)                       # the gap-triggered full fetch ...
            assert fr.calls[-1][2] is True
            # ... its response still shows a gap server-side, but a full
            # answer must not re-schedule:
            await tick(app)                       # standard poll
            assert fr.calls[-1][2] is False, "no full-fetch loop after a full answer"
            assert len(full_calls(fr)) == 2, "exactly one gap-triggered full fetch"


def _state_machine(results):
    """A zero-arg callable serving ``results`` in order (the last repeats)."""
    it = iter(results)
    last = results[-1]

    def serve():
        nonlocal last
        try:
            last = next(it)
        except StopIteration:
            pass
        return last

    return serve


# ---------------------------------------------------------------------------
# A-05: cumulative-counter reset detection against the LAST VALID value
# ---------------------------------------------------------------------------


class TestCounterResetDetection:
    def test_drop_against_last_valid_value_is_detected(self):
        """ChatGPT-A-05 reproduction: 100 -> 150 -> 120 with an unchanged
        engine gen. The old comparison against the *baseline* (120 < 100?
        no) missed the drop, so Monitor Session showed 0, 50, 20."""
        s = ServerSession("s")
        s.observe(snap_t(totals={"requests": 100}))
        assert s.session_totals()["requests"] == 0.0
        s.observe(snap_t(totals={"requests": 150}))
        assert s.session_totals()["requests"] == 50.0
        event = s.observe(snap_t(totals={"requests": 120}))  # drop vs. last valid 150
        assert event == "rebase"
        assert s.session_totals()["requests"] == 0.0

    def test_individual_counter_reset_rebases_only_itself(self):
        """A single counter dropping while ``requests`` keeps growing is a
        counter reset — not an engine restart: only that counter rebases,
        the histories stay."""
        s = ServerSession("s")
        s.observe(snap_t(totals={"requests": 10, "drafts_accepted": 100}))
        s.observe(snap_t(totals={"requests": 12, "drafts_accepted": 110}))
        assert s.session_totals()["drafts_accepted"] == 10.0
        event = s.observe(snap_t(totals={"requests": 14, "drafts_accepted": 5}))
        assert event == "ok", "a lone counter reset is not a session rebase"
        st = s.session_totals()
        assert st["drafts_accepted"] == 0.0, "the reset counter rebases to 0"
        assert st["requests"] == 4.0, "unaffected counters keep their deltas"
        assert s.restarts == 0

    def test_missing_metric_is_never_a_reset(self):
        s = ServerSession("s")
        s.observe(snap_t(totals={"requests": 10, "decode_ms": 500.0}))
        # decode_ms missing in this poll -> no comparison, no reset
        event = s.observe(snap_t(totals={"requests": 11, "decode_ms": None}))
        assert event == "ok"
        assert s.session_totals()["requests"] == 1.0

    def test_restart_detection_still_works(self):
        """The existing gen/clock restart detection is untouched by A-05."""
        s = ServerSession("s")
        s.observe(snap_t(totals={"requests": 5}, gen=1, time=100.0))
        assert s.observe(snap_t(totals={"requests": 0}, gen=2, time=101.0)) == "restart"
        s.observe(snap_t(totals={"requests": 3}, gen=2, time=1000.0))
        assert s.observe(snap_t(totals={"requests": 3}, gen=2, time=500.0)) == "restart"

    def test_restart_clears_the_stale_ruler(self):
        """Minor (A-05 follow-up): after a restart/rebase the reset ruler
        (``_last_totals``) must not keep the previous engine instance's
        values — a counter missing in the restart snapshot and reappearing
        later is a first valid sight, never a 'drop' of the old instance."""
        s = ServerSession("s")
        s.observe(snap_t(totals={"requests": 100}))
        # engine restart; the first post-restart poll lacks the counter
        assert s.observe(snap_t(totals={}, gen=2)) == "restart"
        # the new engine reports requests=3: a first valid sight, NOT a drop
        event = s.observe(snap_t(totals={"requests": 3}, gen=2))
        assert event == "ok", "stale pre-restart ruler must not fake a reset"
        assert s.session_totals()["requests"] == 0.0

    def test_rebase_rebuilds_the_ruler(self):
        s = ServerSession("s")
        s.observe(snap_t(totals={"requests": 100, "drafts_accepted": 80}))
        assert s.observe(
            snap_t(totals={"requests": 10, "drafts_accepted": 80})
        ) == "rebase"
        assert s._last_totals["requests"] == 10.0
        assert s._last_totals["drafts_accepted"] == 80.0
        # the fresh ruler is consistent with the post-rebase baseline
        assert s.baseline_totals["requests"] == 10.0


# ---------------------------------------------------------------------------
# A-06: a counter missing from the baseline must not count its whole value
# ---------------------------------------------------------------------------


class TestBaselineGaps:
    def test_late_appearing_counter_is_baselined_not_cumulated(self):
        """Qwen F-04 / A-06: ``drafts_offered`` missing at session start and
        appearing later with a cumulative 50 must NOT report 50 as session
        work — the first valid sighting baselines the counter."""
        s = ServerSession("s")
        s.observe(snap_t(totals={"requests": 100}))       # drafts_offered missing
        s.observe(snap_t(totals={"requests": 100, "drafts_offered": 50}))
        st = s.session_totals()
        assert st["drafts_offered"] == 0.0, (
            "pre-monitor work is unknown — never counted as session work"
        )
        s.observe(snap_t(totals={"requests": 100, "drafts_offered": 60}))
        assert s.session_totals()["drafts_offered"] == 10.0

    def test_baseline_still_set_on_first_observation(self):
        s = ServerSession("s")
        s.observe(snap_t(totals={"requests": 7, "prompt_tokens": 1000}))
        assert s.baseline_totals["requests"] == 7.0
        assert s.baseline_totals["prompt_tokens"] == 1000.0


# ---------------------------------------------------------------------------
# A-07: HTTP response compatibility validation
# ---------------------------------------------------------------------------


class TestResponseCompatibility:
    @pytest.mark.asyncio
    async def test_unrelated_json_is_not_compatible(self):
        """The ChatGPT reproduction: {"status": "ok"} is valid JSON but not
        a Strata/XeStrata metrics answer — Test connection must not call an
        unrelated HTTP service a compatible server."""
        fetcher = make_fetcher(
            lambda req: httpx.Response(200, json={"status": "ok"})
        )
        result = await fetcher.fetch("http://x:8081")
        await fetcher.aclose()
        assert not result.ok
        assert result.error.kind == "bad_payload"

    @pytest.mark.asyncio
    async def test_empty_object_is_not_compatible(self):
        fetcher = make_fetcher(lambda req: httpx.Response(200, json={}))
        result = await fetcher.fetch("http://x:8081")
        await fetcher.aclose()
        assert not result.ok
        assert result.error.kind == "bad_payload"

    @pytest.mark.asyncio
    async def test_non_object_json_is_not_compatible(self):
        fetcher = make_fetcher(lambda req: httpx.Response(200, json=["not", "a", "dict"]))
        result = await fetcher.fetch("http://x:8081")
        await fetcher.aclose()
        assert not result.ok
        assert result.error.kind == "bad_payload"

    @pytest.mark.asyncio
    async def test_real_fixture_variants_are_compatible(self):
        """Both existing fixture variants (active + idle) parse as compatible
        snapshots — validation never rejects a genuine server answer."""
        for name in ("strata_metrics.json", "strata_metrics_idle.json"):
            payload = json.loads((FIXTURES / name).read_text())
            fetcher = make_fetcher(
                lambda req, p=payload: httpx.Response(200, json=p)
            )
            result = await fetcher.fetch("http://x:8081", "strata")
            await fetcher.aclose()
            assert result.ok, f"{name} must stay compatible"
            assert result.snapshot is not None

    @pytest.mark.asyncio
    async def test_partial_metrics_stay_compatible(self):
        """Optional metrics may be missing (defensive schema); a payload
        with recognizable Strata roots is compatible even when sparse."""
        payload = {"live": {"state": "idle"}, "totals": {"requests": 3}}
        fetcher = make_fetcher(lambda req: httpx.Response(200, json=payload))
        result = await fetcher.fetch("http://x:8081")
        await fetcher.aclose()
        assert result.ok
        assert result.snapshot.totals.requests == 3

    @pytest.mark.asyncio
    async def test_test_connection_rejects_unrelated_service(self, tmp_path):
        """App level: the Servers-screen Test connection reports an
        unrelated JSON service as incompatible, not reachable+compatible."""
        cfg = MonitorConfig(
            servers={"x": ServerConfig("x", "X", "http://x:8081")},
            refresh_interval=30.0,
        )
        app = StrataMonitor(
            config=cfg,
            fetcher=make_fetcher(lambda req: httpx.Response(200, json={"status": "ok"})),
            config_path=tmp_path / "config.toml",
        )
        async with app.run_test(size=(102, 50)):
            result = await app.test_connection("x")
            assert not result.ok
            assert result.error.kind == "bad_payload"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            {"history": None},          # B-02: right key, wrong type
            {"hardware": "x"},          # B-02: right key, wrong type
            {"live": 42},
            {"requests": {"not": "a list"}},
            {"totals": "nope"},
            {"time": 123},              # too generic to identify a metrics answer
        ],
    )
    async def test_wrong_typed_root_values_are_rejected(self, payload):
        """B-02: a root key with the wrong data type (or only a generic
        timestamp) is not a recognizable metrics structure."""
        fetcher = make_fetcher(
            lambda req, p=payload: httpx.Response(200, json=p)
        )
        result = await fetcher.fetch("http://x:8081")
        await fetcher.aclose()
        assert not result.ok, f"{payload} must not pass validation"
        assert result.error.kind == "bad_payload"

    @pytest.mark.asyncio
    async def test_mixed_valid_and_invalid_keys_stay_compatible(self):
        """B-02 keeps tolerating partial answers: one correctly typed
        structural key is enough (others may be wrong or missing)."""
        payload = {"history": None, "hardware": "x", "live": {"state": "idle"}}
        fetcher = make_fetcher(lambda req: httpx.Response(200, json=payload))
        result = await fetcher.fetch("http://x:8081")
        await fetcher.aclose()
        assert result.ok


# ---------------------------------------------------------------------------
# A-08: the entry point must report a corrupted config cleanly
# ---------------------------------------------------------------------------


class TestEntryPoint:
    def test_run_reports_config_error_cleanly(self, tmp_path, monkeypatch, capsys):
        """Qwen F-02: a corrupted config file must produce a readable stderr
        message and exit code 1 — never a raw Python traceback — and the
        corrupted file must not be overwritten."""
        from libretop.app import run

        broken = tmp_path / "broken.toml"
        content = "[monitor\nbroken toml = = ="
        broken.write_text(content)
        monkeypatch.setenv("LIBRETOP_CONFIG", str(broken))
        with pytest.raises(SystemExit) as excinfo:
            run()
        assert excinfo.value.code == 1
        err = capsys.readouterr().err
        assert "libretop" in err
        assert "Traceback" not in err
        assert broken.read_text() == content, "the corrupted file must survive"


# ---------------------------------------------------------------------------
# A-09: CRUD operations are transactional — a failed save rolls back
# ---------------------------------------------------------------------------


def _corrupt_config(tmp_path) -> Path:
    """A config file that cannot be parsed -> every save is refused with a
    ConfigError (the real-world corruption scenario; ``save_config`` also
    mkdirs missing parents, so a missing directory would NOT fail)."""
    path = tmp_path / "config.toml"
    path.write_text("[monitor\nbroken")
    return path


class TestCrudTransactionality:
    @pytest.mark.asyncio
    async def test_add_server_save_failure_rolls_back(self, tmp_path):
        fr = FetchRecorder(standard=ok(records(12), kept=500))
        app = make_app(tmp_path, fr)
        notes: list[str] = []
        async with app.run_test(size=(102, 50)):
            app.notify = lambda msg, **kw: notes.append(str(msg))
            _corrupt_config(tmp_path)  # the app's config_path points here
            app.add_server("New", "10.0.0.5", "9000")
            assert "new" not in app.config.servers, "failed save must roll back"
            assert not any("Added server" in n for n in notes), (
                "a failed operation must not announce success"
            )
            assert any("refusing to overwrite" in n for n in notes), (
                "the error is surfaced"
            )

    @pytest.mark.asyncio
    async def test_update_server_save_failure_rolls_back(self, tmp_path):
        fr = FetchRecorder(standard=ok(records(12), kept=500))
        app = make_app(tmp_path, fr)
        notes: list[str] = []
        async with app.run_test(size=(102, 50)):
            app.notify = lambda msg, **kw: notes.append(str(msg))
            await first_tick(app)
            _corrupt_config(tmp_path)
            app.update_server("strata", "Renamed", "10.0.0.9", "9100")
            srv = app.config.server("strata")
            assert srv.name == "Strata" and srv.url == URL_A, "edit must roll back"
            assert not any("Updated server" in n for n in notes)
            assert any("refusing to overwrite" in n for n in notes)

    @pytest.mark.asyncio
    async def test_remove_server_save_failure_keeps_everything(self, tmp_path):
        fr = FetchRecorder(standard=ok(records(12), kept=500))
        app = make_app(tmp_path, fr)
        notes: list[str] = []
        async with app.run_test(size=(102, 50)):
            app.notify = lambda msg, **kw: notes.append(str(msg))
            await first_tick(app)  # the session exists with history
            _corrupt_config(tmp_path)
            assert app.remove_server("strata") is False
            assert app.config.server("strata") is not None, "server must survive"
            assert "strata" in app.sessions, "session/history must survive"
            assert len(app.sessions.get("strata").request_records) == 12
            assert app.active_key == "strata", "active selection must survive"
            assert not any("Removed server" in n for n in notes)
            assert any("refusing to overwrite" in n for n in notes)

    @pytest.mark.asyncio
    async def test_set_default_save_failure_rolls_back(self, tmp_path):
        fr = FetchRecorder(standard=ok(records(12), kept=500))
        app = make_app(tmp_path, fr, servers={
            "a": ServerConfig("a", "A", "http://a:8081"),
            "b": ServerConfig("b", "B", "http://b:8082"),
        }, default="a")
        notes: list[str] = []
        async with app.run_test(size=(102, 50)):
            app.notify = lambda msg, **kw: notes.append(str(msg))
            _corrupt_config(tmp_path)
            app.set_default("b")
            assert app.config.default_server == "a", "default must roll back"
            assert not any("now the default" in n for n in notes)
            assert any("refusing to overwrite" in n for n in notes)


# ---------------------------------------------------------------------------
# A-10: concurrent HTTP fetches vs. config changes
# ---------------------------------------------------------------------------


class GatedFetcher:
    """Blocks fetches on a gate; serves queued results once released. Models
    a slow server while the user edits the config. When the queue is empty it
    answers an offline error (so stray polls cannot mask the assertions).
    ``gate_urls`` restricts the blocking to specific URLs — the poll loop's
    own server then keeps polling normally instead of racing for the queue."""

    def __init__(self, results=(), gate_urls=None, default=None):
        self.calls: list[tuple[str, str, bool]] = []
        self.gate = asyncio.Event()
        self.results = list(results)
        self.gate_urls = set(gate_urls) if gate_urls is not None else None
        self.default = default if default is not None else FetchResult(
            error=FetchError("offline", "gated default")
        )

    async def fetch(self, url, server="", full=False):
        self.calls.append((url, server, full))
        if self.gate_urls is None or url in self.gate_urls:
            await self.gate.wait()
        if self.results:
            return self.results.pop(0)
        return self.default

    async def aclose(self):
        pass


class TestFetchConcurrency:
    @pytest.mark.asyncio
    async def test_endpoint_change_during_fetch_discards_stale(self, tmp_path):
        fr = GatedFetcher([ok(records(500), kept=500)])
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await asyncio.sleep(0.05)  # the first (full) fetch is in flight
            app.update_server("strata", "Strata", "10.9.9.9", "9999")
            fr.gate.set()
            await asyncio.sleep(0.1)
            # the stale answer landed nowhere: the new endpoint's own poll
            # failed (gated default) and nothing else ever applied
            session = app.sessions.get("strata")
            assert session.last_snapshot is None
            assert len(session.request_records) == 0

    @pytest.mark.asyncio
    async def test_removal_during_fetch_does_not_resurrect(self, tmp_path):
        fr = GatedFetcher([ok(records(500), kept=500)])
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await asyncio.sleep(0.05)  # the first fetch is in flight
            app.remove_server("strata")
            fr.gate.set()
            await asyncio.sleep(0.1)
            assert app.config.server("strata") is None
            assert "strata" not in app.sessions, "a deleted server must not resurrect"

    @pytest.mark.asyncio
    async def test_remove_and_readd_same_key_does_not_pollute(self, tmp_path):
        """A stale in-flight result for a deleted-and-recreated server (same
        key, same url) must not poison the new server's full-history state."""
        stale_full = ok(records(12), kept=500)  # looks like an ignored param
        fr = GatedFetcher([stale_full, ok(records(500), kept=500)])
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await asyncio.sleep(0.05)  # full fetch in flight
            app.remove_server("strata")
            app.add_server("Strata", "127.0.0.1", "8081")  # same key + url
            fr.gate.set()
            await asyncio.sleep(0.1)
            assert "strata" not in app._full_unsupported, (
                "a stale result must not mark the new server unsupported"
            )
            # the new server got its own full fetch and clean history
            assert len(app.sessions.get("strata").request_records) == 500

    @pytest.mark.asyncio
    async def test_switch_during_full_fetch_keeps_sessions_isolated(self, tmp_path):
        fr = GatedFetcher([ok(records(500), kept=500)])
        app = make_app(tmp_path, fr, servers={
            "a": ServerConfig("a", "A", "http://a:8081"),
            "b": ServerConfig("b", "B", "http://b:8082"),
        }, default="a")
        async with app.run_test(size=(102, 50)):
            await asyncio.sleep(0.05)  # a's full fetch in flight
            app.cycle_server()         # -> b becomes watched
            fr.gate.set()
            await asyncio.sleep(0.1)
            # a's own session received its own data ...
            assert app.sessions.get("a").last_snapshot is not None
            assert len(app.sessions.get("a").request_records) == 500
            # ... and b's session was not touched by it (b's own poll failed
            # against the gated default, which is enough for the isolation)
            b_session = app.sessions.get("b")
            assert b_session.last_snapshot is None
            assert len(b_session.request_records) == 0

    @pytest.mark.asyncio
    async def test_endpoint_change_during_test_connection_is_state_safe(self, tmp_path):
        """Test connection runs against the url it was asked about; an
        endpoint edit while it is in flight changes no session / full-history
        state. Only the test target's URL is gated, so the poll loop (watching
        the other server) cannot interfere."""
        fr = GatedFetcher(gate_urls={"http://x-test:8081"},
                          default=ok(records(12), kept=500))
        app = make_app(tmp_path, fr, servers={
            "x": ServerConfig("x", "X", "http://x-test:8081"),
            "y": ServerConfig("y", "Y", "http://y:8082"),
        }, default="y")
        async with app.run_test(size=(102, 50)):
            task = asyncio.create_task(app.test_connection("x"))
            await asyncio.sleep(0.05)  # the one-shot fetch is in flight
            app.update_server("x", "X", "10.9.9.9", "9999")
            fr.gate.set()
            result = await task
            assert result.ok  # the result refers to the url it was asked about
            # ... and the stale result itself changed no session / full-history
            # state. (The ``_full_pending`` entry for "x" comes from the
            # endpoint change itself — update_server schedules a full fetch
            # for the new endpoint — not from the test result.)
            assert "x" not in app._full_unsupported
            assert "x" not in app.sessions


class StaleFailFetcher:
    """The FIRST full fetch blocks on the gate, then times out; later full
    fetches time out immediately; standard fetches answer ok."""

    def __init__(self):
        self.calls: list[tuple[str, str, bool]] = []
        self.gate = asyncio.Event()
        self._full_count = 0

    async def fetch(self, url, server="", full=False):
        self.calls.append((url, server, full))
        if full:
            self._full_count += 1
            if self._full_count == 1:
                await self.gate.wait()
            return FetchResult(error=FetchError("timeout", "timed out"))
        return FetchResult(snapshot=snap(requests=records(12), kept=500), raw={})

    async def aclose(self):
        pass


class TestStaleFullFailure:
    @pytest.mark.asyncio
    async def test_removal_during_failing_full_fetch_touches_no_state(self, tmp_path):
        """B-03: the retry-budget mutation (and the same-tick fallback) must
        not run for a server that was removed while the full fetch was in
        flight — a stale request changes no state, and a re-created server
        starts with a clean, fresh budget."""
        ff = StaleFailFetcher()
        app = make_app(tmp_path, ff)
        async with app.run_test(size=(102, 50)):
            await asyncio.sleep(0.05)   # the first (full) fetch is in flight
            app.remove_server("strata")  # gone while the fetch runs
            ff.gate.set()               # ... the full fetch now times out
            await asyncio.sleep(0.1)
            # stale: no retry budget granted for the removed key ...
            assert "strata" not in app._full_retry_left
            # ... and no fallback fetch was spent on it
            assert len(ff.calls) == 1, f"no stale fallback, got {ff.calls}"
            # re-add: the new server's own full fetch fails transiently ->
            # fresh budget + working standard fallback
            app.add_server("Strata", "127.0.0.1", "8081")
            await asyncio.sleep(0.1)
            assert app._full_retry_left.get("strata") == FULL_RETRIES
            assert app.sessions.get("strata").last_snapshot is not None


# ---------------------------------------------------------------------------
# A-11: response size limit, enforced while loading
# ---------------------------------------------------------------------------

_11MIB = 11 * 1024 * 1024


class TestResponseSizeLimit:
    @pytest.mark.asyncio
    async def test_oversized_response_rejected(self):
        big = b'{"live": {"state": "idle"}, "pad": "' + b"x" * _11MIB + b'"}'
        fetcher = make_fetcher(lambda req: httpx.Response(200, content=big))
        result = await fetcher.fetch("http://x:8081")
        await fetcher.aclose()
        assert not result.ok
        assert result.error.kind == "response_too_large"

    @pytest.mark.asyncio
    async def test_client_survives_oversized_response(self):
        """The connection is released cleanly: the next fetch works."""
        big = b'{"live": {"state": "idle"}, "pad": "' + b"x" * _11MIB + b'"}'
        small = json.loads((FIXTURES / "strata_metrics_idle.json").read_text())
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(200, content=big)
            return httpx.Response(200, json=small)

        fetcher = make_fetcher(handler)
        first = await fetcher.fetch("http://x:8081")
        assert not first.ok
        assert first.error.kind == "response_too_large"
        second = await fetcher.fetch("http://x:8081")
        assert second.ok, "the fetcher must stay usable after an oversized answer"
        await fetcher.aclose()

    @pytest.mark.asyncio
    async def test_500_record_history_stays_well_under_the_limit(self):
        """The full-history answer (500 records) must never hit the limit."""
        payload = json.loads((FIXTURES / "strata_metrics.json").read_text())
        assert len(json.dumps(payload)) < 10 * 1024 * 1024

    @pytest.mark.asyncio
    async def test_oversized_full_fetch_does_not_disable_full_history(self, tmp_path):
        """App level: a too-large full answer is transient (A-02) — the
        server keeps standard polling and is not marked unsupported."""
        fr = FetchRecorder(standard=ok(records(12), kept=500),
                           full=err("response_too_large", "response too large"))
        app = make_app(tmp_path, fr)
        async with app.run_test(size=(102, 50)):
            await first_tick(app)
            assert "strata" not in app._full_unsupported
            assert app.sessions.get("strata").last_snapshot is not None