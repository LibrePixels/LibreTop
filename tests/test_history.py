"""Tests for history/session management: ring buffers, restart detection,
counter resets, per-server isolation and session aggregates."""

from __future__ import annotations

from libretop.history import FetchError, RingBuffer, ServerSession, SessionStore
from libretop.models import MetricsSnapshot, Totals


def snap(gen=None, requests=0, time=None, tok_s=None, state="idle"):
    s = MetricsSnapshot(server="x")
    if gen is not None:
        s.engine.gen = gen
    if time is not None:
        s.time = time
    s.totals = Totals(requests=requests)
    s.live.state = state
    if tok_s is not None:
        s.live.tok_s = tok_s
    return s


class TestRingBuffer:
    def test_capacity_bound(self):
        rb = RingBuffer(5)
        for i in range(20):
            rb.append(float(i), float(i))
        assert len(rb) == 5
        assert rb.values == [15.0, 16.0, 17.0, 18.0, 19.0]

    def test_mean(self):
        rb = RingBuffer(10)
        for v in (1.0, 2.0, 3.0):
            rb.append(0.0, v)
        assert rb.mean() == 2.0

    def test_mean_ignores_none(self):
        rb = RingBuffer(10)
        rb.append(0.0, 2.0)
        rb.append(1.0, None)
        rb.append(2.0, 4.0)
        assert rb.mean() == 3.0

    def test_last_value_skips_none(self):
        rb = RingBuffer(10)
        rb.append(0.0, 5.0)
        rb.append(1.0, None)
        assert rb.last_value == 5.0

    def test_clear(self):
        rb = RingBuffer(5)
        rb.append(0.0, 1.0)
        rb.clear()
        assert len(rb) == 0
        assert rb.mean() is None


class TestRestartDetection:
    def test_gen_change_is_restart(self):
        sess = ServerSession("x")
        sess.observe(snap(gen=1, time=100.0, requests=5))
        assert sess.restarts == 0
        # new engine generation -> restart
        event = sess.observe(snap(gen=2, time=101.0, requests=0))
        assert event == "restart"
        assert sess.restarts == 1
        # session rebased: baseline now reflects the new instance
        assert sess.baseline_totals.get("requests") == 0.0

    def test_clock_jump_backwards_is_restart(self):
        sess = ServerSession("x")
        sess.observe(snap(gen=1, time=1000.0, requests=3))
        event = sess.observe(snap(gen=1, time=500.0, requests=3))  # clock rewound
        assert event == "restart"

    def test_counter_reset_without_gen_change(self):
        sess = ServerSession("x")
        sess.observe(snap(gen=1, time=100.0, requests=10))
        # same gen, but requests counter dropped -> counter reset / rebase
        event = sess.observe(snap(gen=1, time=101.0, requests=2))
        assert event == "rebase"
        assert sess.baseline_totals.get("requests") == 2.0

    def test_no_false_restart_on_normal_growth(self):
        sess = ServerSession("x")
        sess.observe(snap(gen=1, time=100.0, requests=5))
        event = sess.observe(snap(gen=1, time=101.0, requests=6))
        assert event == "ok"
        assert sess.restarts == 0


class TestSessionAggregates:
    def test_session_totals_delta(self):
        sess = ServerSession("x")
        sess.observe(snap(gen=1, time=100.0, requests=5))
        sess.observe(snap(gen=1, time=101.0, requests=8))
        stot = sess.session_totals()
        assert stot["requests"] == 3.0  # 8 - 5 baseline

    def test_session_totals_after_restart_rebase(self):
        sess = ServerSession("x")
        sess.observe(snap(gen=1, time=100.0, requests=100))
        sess.observe(snap(gen=2, time=101.0, requests=3))  # restart
        sess.observe(snap(gen=2, time=102.0, requests=5))
        stot = sess.session_totals()
        # baseline was rebased to 3 at restart, now 5 -> delta 2
        assert stot["requests"] == 2.0

    def test_decode_ring_only_samples_while_generating(self):
        sess = ServerSession("x")
        sess.observe(snap(gen=1, time=100.0, state="idle", tok_s=None))
        assert len(sess.decode_ring) == 0
        sess.observe(snap(gen=1, time=101.0, state="generating", tok_s=130.0))
        assert len(sess.decode_ring) == 1
        sess.observe(snap(gen=1, time=102.0, state="idle", tok_s=None))
        assert len(sess.decode_ring) == 1  # idle not recorded

    def test_uptime_and_stale(self):
        sess = ServerSession("x")
        assert sess.uptime_s(mono=10.0) is None  # no snapshot yet
        sess.observe(snap(gen=1, time=100.0), mono=10.0)
        assert sess.uptime_s(mono=15.0) == 5.0
        assert sess.stale_seconds(mono=12.0) == 2.0


class TestConnectionErrors:
    def test_error_tracked(self):
        sess = ServerSession("x")
        sess.observe_error(FetchError("offline", "conn refused"), mono=1.0)
        assert sess.last_error is not None
        assert sess.last_error.kind == "offline"
        assert sess.consecutive_errors == 1
        assert sess.last_snapshot is None

    def test_recovery_clears_error(self):
        sess = ServerSession("x")
        sess.observe_error(FetchError("timeout"), mono=1.0)
        sess.observe(snap(gen=1, time=100.0), mono=2.0)
        assert sess.last_error is None
        assert sess.consecutive_errors == 0
        assert sess.last_snapshot is not None


class TestServerIsolation:
    def test_sessions_are_independent(self):
        store = SessionStore(history_capacity=50)
        a = store.get("strata")
        b = store.get("xestrata")
        assert a is not b
        a.observe(snap(gen=1, time=100.0, requests=7))
        assert b.last_snapshot is None  # b unaffected
        assert store.get("strata") is a  # stable identity

    def test_history_capacity_respected(self):
        store = SessionStore(history_capacity=10)
        sess = store.get("x")
        for i in range(30):
            sess.observe(
                snap(gen=1, time=100.0 + i, state="generating", tok_s=float(i)),
                mono=float(i),
            )
        assert len(sess.decode_ring) <= 10