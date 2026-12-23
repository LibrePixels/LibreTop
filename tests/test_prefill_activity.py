"""PREFILL timeline — the overview chart is a continuous server timeline
(``history.prefill_tok_s_mean``, synchronised with Decode) augmented with
*backfilled short prefills*.

The server's ~1 Hz prefill gauge misses a prefill that finishes between two
samples (common with high prefix reuse). The monitor therefore records the
measured speed of such completed requests, stamped with the request's **start**
clock, and :meth:`ServerSession.prefill_series` folds recent entries into the
timeline at their estimated position. These tests cover the backfill detection,
deduplication, timeline placement, flow, lifecycle, isolation and scale rules —
the data-integrity guarantees the hybrid design introduced, now on a timeline.
"""

from __future__ import annotations

from libretop.history import (
    PREFILL_BACKFILL_CAPACITY,
    FetchError,
    ServerSession,
)
from libretop.models import parse_metrics


def _snap(
    state: str = "idle",
    prefill=None,
    tok=None,
    reqs=(),
    gen: int = 1,
    model: str = "m",
    time=None,
    hist=None,
):
    """A minimal deterministic /metrics snapshot. ``reqs`` is a sequence of
    ``(id, prompt_read, prompt_ms, start_time)`` tuples."""
    raw = {
        "time": time,
        "engine": {"gen": gen, "model": model},
        "live": {"state": state, "prefill_tok_s_mean": prefill, "tok_s": tok},
        "requests": [
            {"id": rid, "prompt_read": pr, "prompt_ms": pms, "time": st}
            for (rid, pr, pms, st) in reqs
        ],
        "history": hist if hist is not None else {"prefill_tok_s_mean": [0.0] * 60},
    }
    return parse_metrics(raw, server="s")


def _session(server: str = "s") -> ServerSession:
    return ServerSession(server, scale_defaults={"prefill_tok_s_mean": 3000.0})


class TestBackfillDetection:
    """A completed request whose short prefill live sampling missed is stored
    with its *start* clock; a captured one is not."""

    def test_short_prefill_is_backfilled(self):
        s = _session()
        s.observe(_snap(reqs=[("R0", 100, 200, 1.0)], time=1.0))  # baseline
        # R1 started at t=10, finished between polls; measured 250/0.5 = 500.
        s.observe(
            _snap("idle", reqs=[("R0", 100, 200, 1.0), ("R1", 250, 500, 10.0)], time=12.0)
        )
        assert (10.0, 500.0) in list(s._backfilled_prefills)

    def test_captured_prefill_is_not_backfilled(self):
        s = _session()
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        # live gauge observed during the reading episode -> captured
        s.observe(_snap("reading", prefill=400.0, reqs=[("R0", 1, 1, 1.0)], time=2.0))
        # R1 completes; its prefill was captured live -> no backfill
        s.observe(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 250, 500, 3.0)], time=4.0)
        )
        assert len(s._backfilled_prefills) == 0

    def test_no_duplicate_on_repeated_poll(self):
        s = _session()
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        reqs = [("R0", 1, 1, 1.0), ("R1", 250, 500, 10.0)]
        s.observe(_snap("idle", reqs=reqs, time=12.0))
        s.observe(_snap("idle", reqs=reqs, time=13.0))
        s.observe(_snap("idle", reqs=reqs, time=14.0))
        assert sum(1 for _t, _v in s._backfilled_prefills if _v == 500.0) == 1

    def test_invalid_measurement_or_missing_time_adds_nothing(self):
        s = _session()
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        s.observe(
            _snap(
                "idle",
                reqs=[
                    ("R0", 1, 1, 1.0),
                    ("R1", None, 1000, 10.0),  # no prompt_read
                    ("R2", 100, None, 11.0),  # no prompt_ms
                    ("R3", 100, 500, None),  # no start clock -> cannot place
                ],
                time=12.0,
            )
        )
        assert len(s._backfilled_prefills) == 0

    def test_baseline_requests_are_not_backfilled(self):
        s = _session()
        s.observe(
            _snap(
                "idle",
                reqs=[("R0", 100, 200, 1.0), ("R1", 200, 400, 2.0)],
                time=5.0,
            )
        )
        assert len(s._backfilled_prefills) == 0  # predate the monitor run


class TestPrefillSeriesPlacement:
    """prefill_series folds backfills into the server timeline at the estimated
    slot, never overwriting real data and never inventing out-of-window values."""

    def test_backfill_placed_by_start_clock(self):
        s = _session()
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        # R1 started at t=100, detected at t=103 -> 3 slots from the newest.
        s.observe(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 100.0)], time=103.0)
        )
        series = s.prefill_series(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 100.0)], time=103.0)
        )
        assert len(series) == 60
        # slot index = 60 - 1 - round(103 - 100) = 56
        assert series[56] == 500.0
        # the rest stays at the server baseline (zero), not stretched/fabricated
        assert series[57] == 0.0 and series[0] == 0.0

    def test_does_not_overwrite_real_measurement(self):
        s = _session()
        hist = {"prefill_tok_s_mean": [0.0] * 60}
        hist["prefill_tok_s_mean"][56] = 999.0  # server already recorded a real value
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0, hist=hist))
        s.observe(
            _snap(
                "idle",
                reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 100.0)],
                time=103.0,
                hist=hist,
            )
        )
        series = s.prefill_series(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 100.0)], time=103.0, hist=hist)
        )
        assert series[56] == 999.0  # real data wins over the backfill

    def test_out_of_window_backfill_is_ignored(self):
        s = _session()
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        # R1 started 100 s ago -> slot would be negative -> not placed
        s.observe(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 3.0)], time=103.0)
        )
        series = s.prefill_series(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 3.0)], time=103.0)
        )
        assert 500.0 not in series  # flowed out of the 60-slot window

    def test_server_history_is_not_mutated(self):
        s = _session()
        hist = {"prefill_tok_s_mean": [0.0] * 60}
        snap = _snap(reqs=[("R0", 1, 1, 1.0)], time=1.0, hist=hist)
        s.observe(snap)
        s.observe(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 100.0)], time=103.0, hist=hist)
        )
        s.prefill_series(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 100.0)], time=103.0, hist=hist)
        )
        assert hist["prefill_tok_s_mean"] == [0.0] * 60  # untouched


class TestTimelineFlow:
    """A backfilled peak drifts left as the server clock advances (the timeline
    scrolls), exactly like a real sample would."""

    def test_peak_drifts_left_over_time(self):
        s = _session()
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        s.observe(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 100.0)], time=100.0)
        )
        # detected at t=100 -> slot 59 (newest)
        snap100 = _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 100.0)], time=100.0)
        assert s.prefill_series(snap100)[59] == 500.0
        # 5 s later the peak has drifted 5 slots left
        snap105 = _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 100.0)], time=105.0)
        series = s.prefill_series(snap105)
        assert series[54] == 500.0
        assert series[59] == 0.0


class TestLifecycleIsolation:
    def test_restart_clears_backfills(self):
        s = _session()
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        s.observe(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 10.0)], time=12.0)
        )
        assert len(s._backfilled_prefills) == 1
        s.observe(_snap("idle", reqs=[], gen=999, time=13.0))
        assert len(s._backfilled_prefills) == 0

    def test_model_change_clears_backfills(self):
        s = _session()
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], model="a", time=1.0))
        s.observe(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 10.0)], model="a", time=12.0)
        )
        assert len(s._backfilled_prefills) == 1
        s.observe(_snap("idle", reqs=[], model="b", time=13.0))
        assert len(s._backfilled_prefills) == 0

    def test_servers_are_isolated(self):
        s1, s2 = _session("a"), _session("b")
        s1.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        s2.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        s1.observe(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 10.0)], time=12.0)
        )
        assert len(s1._backfilled_prefills) == 1
        assert len(s2._backfilled_prefills) == 0

    def test_backfill_store_is_bounded(self):
        s = _session()
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        reqs = [("R0", 1, 1, 1.0)]
        t = 10.0
        for i in range(PREFILL_BACKFILL_CAPACITY + 20):
            rid = f"R{i}"
            reqs.append((rid, 500, 1000, t))
            t += 1.0
            s.observe(_snap("idle", reqs=reqs, time=t))
        assert len(s._backfilled_prefills) <= PREFILL_BACKFILL_CAPACITY


class TestScaleIntegration:
    def test_scale_grows_from_backfilled_speed(self):
        s = ServerSession("s", scale_defaults={"prefill_tok_s_mean": 100.0})
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        # 5000 tok/s measured (5000 read in 1 s) grows the scale past 100
        s.observe(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 5000, 1000, 10.0)], time=12.0)
        )
        assert s.scale_max("prefill_tok_s_mean") == 5000.0

    def test_scale_peak_hold_not_shrunk(self):
        s = ServerSession("s", scale_defaults={"prefill_tok_s_mean": 3000.0})
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        s.observe(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 5000, 1000, 10.0)], time=12.0)
        )
        assert s.scale_max("prefill_tok_s_mean") == 5000.0
        # the backfill ages out of the store; the scale must not shrink
        for i in range(70):
            s.observe(_snap("idle", reqs=[("R0", 1, 1, 1.0)], time=100.0 + i))
        assert s.scale_max("prefill_tok_s_mean") == 5000.0


class TestConnectionLoss:
    def test_backfills_kept_across_error(self):
        s = _session()
        s.observe(_snap(reqs=[("R0", 1, 1, 1.0)], time=1.0))
        s.observe(
            _snap("idle", reqs=[("R0", 1, 1, 1.0), ("R1", 500, 1000, 10.0)], time=12.0)
        )
        before = list(s._backfilled_prefills)
        s.observe_error(FetchError("offline", "boom"))
        assert list(s._backfilled_prefills) == before  # history survives outage