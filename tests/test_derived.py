"""Tests for derived statistics, unit conversions and percentage math."""

from __future__ import annotations

import pytest

from libretop import derived as d
from libretop.models import (
    ConversationCache,
    EngineInfo,
    Hardware,
    LiveState,
    MetricsSnapshot,
    RequestRecord,
    Totals,
)


def make_snap(**kwargs) -> MetricsSnapshot:
    snap = MetricsSnapshot(server="test")
    for k, v in kwargs.items():
        setattr(snap, k, v)
    return snap


class TestSafeDiv:
    def test_basic(self):
        assert d.safe_div(10, 4) == 2.5

    def test_zero_denominator(self):
        assert d.safe_div(10, 0) is None

    def test_none_inputs(self):
        assert d.safe_div(None, 4) is None
        assert d.safe_div(10, None) is None
        assert d.safe_div(None, None) is None


class TestFormatting:
    def test_fmt_tokens(self):
        assert d.fmt_tokens(None) == "—"
        assert d.fmt_tokens(950) == "950"
        assert d.fmt_tokens(12400) == "12.4K"
        assert d.fmt_tokens(1234567) == "1.23M"

    def test_fmt_bytes(self):
        assert d.fmt_bytes(None) == "—"
        assert d.fmt_bytes(512) == "512 B"
        assert d.fmt_bytes(1024) == "1.0 KiB"
        assert d.fmt_bytes(32599502848) == "30.4 GiB"  # real GPU mem used
        assert d.fmt_bytes(34242297856) == "31.9 GiB"

    def test_fmt_mib(self):
        assert d.fmt_mib(None) == "—"
        assert d.fmt_mib(15057) == "14.70 GiB"
        assert d.fmt_mib(31232) == "30.50 GiB"

    def test_fmt_pct(self):
        assert d.fmt_pct(None) == "—"
        assert d.fmt_pct(0.9991, 2) == "99.91%"
        assert d.fmt_pct(0.5, 0) == "50%"

    def test_fmt_duration(self):
        assert d.fmt_duration(None) == "—"
        assert d.fmt_duration(7.5) == "7.5s"
        assert d.fmt_duration(83) == "1m23s"
        assert d.fmt_duration(3700) == "1h01m"

    def test_fmt_num(self):
        assert d.fmt_num(None) == "—"
        assert d.fmt_num(132.7) == "132.7"
        assert d.fmt_num(132.66, 0) == "133"

    def test_bar(self):
        assert d.bar(None, 10) == "░" * 10
        assert d.bar(0.5, 10) == "█████" + "░" * 5
        assert d.bar(0.0, 4) == "░" * 4
        assert d.bar(1.0, 4) == "████"
        # clamping: out-of-range fractions clamp into [0, 1]
        assert d.bar(1.5, 4) == "████"
        assert d.bar(-0.5, 4) == "░" * 4


class TestRatios:
    def test_prefix_reuse_fraction(self):
        rec = RequestRecord(reused=11448, prompt_total=13719)
        assert d.prefix_reuse_fraction(rec) == pytest.approx(11448 / 13719)

    def test_prefix_reuse_zero_prompt(self):
        rec = RequestRecord(reused=0, prompt_total=0)
        assert d.prefix_reuse_fraction(rec) is None  # zero denominator

    def test_mtp_acceptance(self):
        assert d.mtp_acceptance(264, 315) == pytest.approx(264 / 315)
        assert d.mtp_acceptance(0, 0) is None
        assert d.mtp_acceptance(None, 100) is None
        assert d.mtp_acceptance(100, None) is None

    def test_last_request_mtp(self):
        rec = RequestRecord(drafts_accepted=264, drafts_offered=315)
        snap = make_snap(requests=[rec])
        assert d.last_request_mtp_acceptance(snap) == pytest.approx(264 / 315)
        assert d.last_request_mtp_acceptance(make_snap(requests=[])) is None

    def test_total_mtp_acceptance(self):
        snap = make_snap(totals=Totals(drafts_accepted=2173, drafts_offered=3480))
        assert d.total_mtp_acceptance(snap) == pytest.approx(2173 / 3480)

    def test_expert_coverage(self):
        snap = make_snap(engine=EngineInfo(expert_slots=9545, experts=10240))
        assert d.expert_coverage(snap) == pytest.approx(9545 / 10240)
        # zero experts -> None, not crash
        snap0 = make_snap(engine=EngineInfo(expert_slots=0, experts=0))
        assert d.expert_coverage(snap0) is None

    def test_conversation_memory_fraction_independent_of_slots(self):
        # 4/4 slots parked but only ~9% of the RAM budget used
        cc = ConversationCache(parked=4, slots=4, bytes=2907333816, budget_mib=31232)
        snap = make_snap(conversation_cache=cc)
        mem = d.conversation_memory_fraction(snap)
        slot = d.slot_fraction(cc.parked, cc.slots)
        assert mem == pytest.approx(0.0895, abs=0.001)  # ~9%
        assert slot == 1.0  # 4/4 slots
        # the two must differ — this is the key independence property
        assert mem != slot

    def test_conversation_memory_no_budget(self):
        cc = ConversationCache(parked=2, slots=4, bytes=1000, budget_mib=None)
        snap = make_snap(conversation_cache=cc)
        assert d.conversation_memory_fraction(snap) is None

    def test_gpu_ram_power_fractions(self):
        snap = make_snap(
            hardware=Hardware(
                gpu_mem_used=32599502848,
                gpu_mem_total=34242297856,
                ram_used=87872790528,
                ram_total=134818283520,
                gpu_power=198.5,
                gpu_power_limit=230.0,
            )
        )
        assert d.gpu_mem_fraction(snap) == pytest.approx(0.952, abs=0.001)
        assert d.ram_fraction(snap) == pytest.approx(0.652, abs=0.001)
        assert d.power_fraction(snap) == pytest.approx(0.863, abs=0.001)

    def test_fractions_missing(self):
        snap = make_snap(hardware=Hardware())
        assert d.gpu_mem_fraction(snap) is None
        assert d.ram_fraction(snap) is None
        assert d.power_fraction(snap) is None

    def test_conversation_cache_reuse(self):
        cc = ConversationCache(reused_tokens=11448, prompt_tokens=428426)
        snap = make_snap(conversation_cache=cc)
        assert d.conversation_cache_reuse(snap) == pytest.approx(11448 / 428426)

    def test_last_decode_tok_s(self):
        snap = make_snap(requests=[RequestRecord(decode_tok_s=154.9)])
        assert d.last_decode_tok_s(snap) == 154.9
        assert d.last_decode_tok_s(make_snap(requests=[])) is None

    def test_current_decode_state(self):
        assert d.current_decode_state(make_snap(live=LiveState(state="generating"))) is True
        assert d.current_decode_state(make_snap(live=LiveState(state="idle"))) is False

class TestAggregatePrefillTokS:
    """Correct aggregate prefill throughput for the server-totals average:
    tokens *actually processed* (total prompt tokens minus cache-served) over
    the cumulative prefill time. Cache tokens must never inflate the number,
    and the aggregate must not be confused with an arithmetic mean."""

    @staticmethod
    def _totals(prompt_tokens, reused, prompt_ms):
        return Totals(prompt_tokens=prompt_tokens, reused=reused, prompt_ms=prompt_ms)

    def test_no_cache(self):
        # 10k tokens, nothing cached, 5 s of prefill -> 2000 tok/s
        assert d.aggregate_prefill_tok_s(self._totals(10_000, 0, 5_000)) == 2_000.0

    def test_partial_cache(self):
        # 10k tokens, 40 % served from cache -> 6000 processed in 5 s
        assert d.aggregate_prefill_tok_s(self._totals(10_000, 4_000, 5_000)) == 1_200.0

    def test_near_complete_cache(self):
        # 100k tokens, 99 % cached -> only 1000 tokens really processed
        assert d.aggregate_prefill_tok_s(self._totals(100_000, 99_000, 10_000)) == 100.0

    def test_complete_cache_is_truthful_zero(self):
        # fully cached window: nothing went through the model -> 0.0 tok/s,
        # a real measurement, not missing data
        assert d.aggregate_prefill_tok_s(self._totals(50_000, 50_000, 2_000)) == 0.0

    def test_multiple_requests_are_time_weighted(self):
        # Server totals as the cumulative sum of three very different
        # requests (the identity prompt_read == prompt_tokens - reused):
        #   r1: 67 664 tokens, 67 429 cached,  482.5 ms ->   235 processed
        #   r2:  5 000 tokens,      0 cached, 2500   ms ->  5000 processed
        #   r3: 200 000 tokens, 199 500 cached, 800  ms ->   500 processed
        t = self._totals(67_664 + 5_000 + 200_000, 67_429 + 199_500, 482.5 + 2_500 + 800)
        agg = d.aggregate_prefill_tok_s(t)
        assert agg == pytest.approx((235 + 5_000 + 500) / 3.7825)  # ~1516 tok/s
        # the arithmetic mean of the per-request speeds is a different number
        mean = (235 / 0.4825 + 5_000 / 2.5 + 500 / 0.8) / 3  # ~1037 tok/s
        assert agg != pytest.approx(mean)

    def test_zero_prefill_time_is_unavailable(self):
        assert d.aggregate_prefill_tok_s(self._totals(10_000, 0, 0)) is None
        assert d.aggregate_prefill_tok_s(self._totals(10_000, 0, None)) is None

    def test_missing_metrics_are_unavailable(self):
        assert d.aggregate_prefill_tok_s(None) is None
        assert d.aggregate_prefill_tok_s(self._totals(None, 0, 5_000)) is None
        assert d.aggregate_prefill_tok_s(self._totals(10_000, None, 5_000)) is None

    def test_inconsistent_counters_are_unavailable(self):
        # reused > prompt_tokens: corrupt/inconsistent counters — refuse to
        # guess instead of showing a (negative) bogus speed
        assert d.aggregate_prefill_tok_s(self._totals(1_000, 1_500, 500)) is None

    def test_original_regression_cache_inflated_average(self):
        # The exact live totals behind the bogus "172646 tok/s": 77 408 331
        # prompt tokens, 76 716 159 (99.1 %) served from cache, 448 363.8 ms
        # of prefill time. The old formula counted the cached tokens:
        #   77 408 331 / 448.36 s = 172 646 tok/s  (bogus)
        # Correct: 692 172 actually processed / 448.36 s = ~1 544 tok/s.
        t = self._totals(77_408_331, 76_716_159, 448_363.8)
        agg = d.aggregate_prefill_tok_s(t)
        assert agg == pytest.approx(692_172 / 448.3638, abs=0.5)
        bogus = 77_408_331 / 448.3638
        assert bogus / agg > 100  # the cache no longer inflates the number
        assert agg < 5_000  # plausible prefill speed for this model class

    def test_stored_data_identity_with_prompt_read(self):
        # On the stored real capture the derived processed count equals the
        # sum of the server's own per-request prompt_read values (fixture
        # totals cover exactly its request window).
        import json
        from pathlib import Path

        from libretop.models import parse_metrics

        raw = json.loads(
            (Path(__file__).parent / "fixtures" / "strata_metrics.json").read_text()
        )
        snap = parse_metrics(raw)
        processed_sum = sum(r.prompt_read or 0 for r in snap.requests)
        assert snap.totals.prompt_tokens - snap.totals.reused == processed_sum
        agg = d.aggregate_prefill_tok_s(snap.totals)
        expected = processed_sum / (snap.totals.prompt_ms / 1000.0)
        assert agg == pytest.approx(expected)
