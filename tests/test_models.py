"""Tests for metrics parsing / normalization (models.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from libretop.models import parse_metrics

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


class TestRealFixture:
    def test_parses_real_metrics(self):
        snap = parse_metrics(load_fixture("strata_metrics.json"), server="strata")
        assert snap.server == "strata"
        # engine
        assert snap.engine.model == "anon-model-35b-anon-q4_k_s"
        assert snap.engine.max_context == 524288
        assert snap.engine.kv == "int8"
        assert snap.engine.drafting == "mtp"
        assert snap.engine.mtp_max == 4
        assert snap.engine.expert_slots == 9545
        assert snap.engine.experts == 10240
        # live
        assert snap.live.state == "idle"
        # requests
        assert len(snap.requests) == 11
        first = snap.requests[0]
        assert first.id == "req-0001"
        assert first.finish == "stop"
        assert first.prompt_total == 13719
        assert first.reused == 11448
        assert first.decode_tok_s == pytest.approx(154.9)
        assert first.hit_rate == pytest.approx(0.996)  # expert cache hit rate
        assert first.drafts_offered == 315
        assert first.drafts_accepted == 264
        # conversation cache
        cc = snap.conversation_cache
        assert cc.budget_mib == 31232
        assert cc.slots == 4
        assert cc.parked == 4
        assert cc.bytes == 2907333816
        assert cc.parks == 10
        assert cc.evictions == 6
        # hardware
        assert snap.hardware.gpu_mem_total == 34242297856
        assert snap.hardware.ram_total == 134818283520
        assert snap.hardware.gpu_pcie_gen == 4
        # history
        assert len(snap.history["tok_s"]) == 60
        # totals
        assert snap.totals.requests == 11
        assert snap.totals.drafts_accepted == 2173

    def test_idle_fixture(self):
        snap = parse_metrics(load_fixture("strata_metrics_idle.json"))
        assert snap.live.state == "idle"
        assert snap.requests == []
        assert snap.engine.model == "anon-model-3b"

    def test_history_preserves_none_vs_zero(self):
        """Prefill-gap diagnosis: the monitor must keep the server's ``null``
        (unavailable -> chart gap) distinct from ``0.0`` (zero activity ->
        chart baseline). Normalisation must not conflate, drop or fill them —
        this is what makes the Prefill chart faithful to Strata's sparse 1 Hz
        telemetry rather than a monitor bug."""
        snap = parse_metrics(
            {"history": {"prefill_tok_s_mean": [0.0, None, 0.0, 250.0, None]}}
        )
        series = snap.history["prefill_tok_s_mean"]
        assert series == [0.0, None, 0.0, 250.0, None]
        assert series[0] == 0.0 and series[1] is None  # zero vs gap stay distinct


class TestDefensiveParsing:
    def test_non_dict_root(self):
        for bad in [None, 42, "str", [], ["a"]]:
            snap = parse_metrics(bad)
            assert snap.engine.model is None
            assert snap.requests == []
            assert snap.live.state is None

    def test_missing_sections(self):
        snap = parse_metrics({})
        assert snap.engine.max_context is None
        assert snap.conversation_cache.budget_mib is None
        assert snap.hardware.gpu_util is None

    def test_null_values_become_none(self):
        snap = parse_metrics(
            {
                "engine": {"model": None, "max_context": None},
                "live": {"state": None, "tok_s": None},
                "hardware": {"gpu_util": None, "gpu_pcie_rx_mb": None},
            }
        )
        assert snap.engine.model is None
        assert snap.engine.max_context is None
        assert snap.live.state is None
        assert snap.live.tok_s is None
        assert snap.hardware.gpu_util is None
        assert snap.hardware.gpu_pcie_rx_mb is None

    def test_wrong_types_become_none(self):
        snap = parse_metrics(
            {
                "engine": {"model": 123, "max_context": "big", "mtp_max": True},
                "live": {"state": 5, "tok_s": "fast"},
                "hardware": {"gpu_util": [1], "cpu": {}},
                "conversation_cache": {"bytes": "lots"},
            }
        )
        # bools and wrong types must not be accepted as numbers
        assert snap.engine.model is None
        assert snap.engine.max_context is None
        assert snap.engine.mtp_max is None  # bool rejected
        assert snap.live.state is None
        assert snap.live.tok_s is None
        assert snap.hardware.gpu_util is None
        assert snap.hardware.cpu is None
        assert snap.conversation_cache.bytes is None

    def test_partial_request_fields(self):
        snap = parse_metrics({"requests": [{"id": "x", "finish": "stop"}]})
        assert len(snap.requests) == 1
        rec = snap.requests[0]
        assert rec.id == "x"
        assert rec.finish == "stop"
        assert rec.prompt_tokens is None
        assert rec.decode_tok_s is None
        assert rec.hit_rate is None

    def test_non_dict_request_skipped(self):
        snap = parse_metrics({"requests": [{"id": "a"}, "junk", None, 42]})
        assert len(snap.requests) == 1
        assert snap.requests[0].id == "a"

    def test_history_nulls_preserved(self):
        snap = parse_metrics({"history": {"tok_s": [1.0, None, 3.0]}})
        assert snap.history["tok_s"] == [1.0, None, 3.0]

    def test_history_non_list_ignored(self):
        snap = parse_metrics({"history": {"tok_s": "not a list", "cpu": [1, 2]}})
        assert "tok_s" not in snap.history
        assert snap.history["cpu"] == [1.0, 2.0]

    def test_float_integral_context(self):
        # max_context given as a float should still parse
        snap = parse_metrics({"engine": {"max_context": 524288.0}})
        assert snap.engine.max_context == 524288