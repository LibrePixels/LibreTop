"""Stable peak-hold chart scales.

Covers the readable rounding (:func:`nice_ceil`), the grow/hold behaviour of
the per-server, per-metric scale maxima, and every reset trigger (server
restart, model change, manual reset). Scale state must survive theme / size /
screen changes — those never touch the session, which the app-level tests in
``test_app.py`` verify.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from libretop.derived import nice_ceil
from libretop.history import ServerSession
from libretop.models import parse_metrics

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "strata_metrics.json").read_text())


def _snap(tok=None, model=None, gen=None):
    """A snapshot with an overridden decode history maximum / model / gen."""
    raw = copy.deepcopy(FIXTURE)
    if tok is not None:
        raw["history"]["tok_s"] = [tok] * 10 + [0.0] * 50
    if model is not None:
        raw["engine"]["model"] = model
    if gen is not None:
        raw["engine"]["gen"] = gen
    return parse_metrics(raw, server="strata")


def _session(**defaults):
    return ServerSession("strata", scale_defaults={k: float(v) for k, v in defaults.items()})


class TestNiceCeil:
    @pytest.mark.parametrize(
        "value,expected",
        [
            (162, 200),
            (250, 300),
            (300, 300),
            (350, 400),
            (450, 500),
            (750, 800),
            (3000, 3000),
            (3500, 4000),
            (1, 1),
            (9, 10),
            (11, 20),
            (0.5, 0.5),
            (0, 0),
            (-5, 0),
            (None, 0),
        ],
    )
    def test_rounds_up_to_readable(self, value, expected):
        assert nice_ceil(value) == expected


class TestPeakHold:
    def test_starts_at_configured_default(self):
        s = _session(tok_s=200)
        assert s.scale_max("tok_s") == 200.0

    def test_grows_to_readable_value_above_default(self):
        s = _session(tok_s=200)
        s.observe(_snap(tok=250))
        assert s.scale_max("tok_s") == 300.0  # nice_ceil(250)

    def test_holds_when_performance_drops(self):
        s = _session(tok_s=200)
        s.observe(_snap(tok=250))  # grows to 300
        s.observe(_snap(tok=100))  # quiet period
        assert s.scale_max("tok_s") == 300.0  # never lowered

    def test_old_max_leaving_history_does_not_shrink(self):
        s = _session(tok_s=200)
        s.observe(_snap(tok=250))  # peak 300
        s.observe(_snap(tok=10))  # the high sample is gone from history
        assert s.scale_max("tok_s") == 300.0

    def test_zero_activity_keeps_stable_default_scale(self):
        s = _session(prefill_tok_s_mean=3000)
        s.observe(_snap())  # prefill history is all-zero / None
        assert s.scale_max("prefill_tok_s_mean") == 3000.0

    def test_metric_without_default_starts_from_data(self):
        s = ServerSession("strata", scale_defaults={})
        s.observe(_snap(tok=250))
        # gpu_util has no configured default; peak-hold starts from the data
        assert s.scale_max("gpu_util") is not None


class TestScaleResets:
    def test_server_restart_resets(self):
        s = _session(tok_s=200)
        s.observe(_snap(tok=250))  # 300
        s.observe(_snap(tok=50, gen=999))  # new engine generation -> restart
        assert s.scale_max("tok_s") == 200.0  # back to default (50 < 200)

    def test_model_change_resets(self):
        s = _session(tok_s=200)
        s.observe(_snap(tok=250))  # 300
        s.observe(_snap(tok=50, model="other-model"))  # model change
        assert s.scale_max("tok_s") == 200.0

    def test_manual_reset(self):
        s = _session(tok_s=200)
        s.observe(_snap(tok=250))  # 300
        s.reset_scales()
        assert s.scale_max("tok_s") == 200.0  # configured default

    def test_metrics_have_independent_scales(self):
        s = _session(tok_s=200, prefill_tok_s_mean=3000)
        s.observe(_snap(tok=250))  # decode data grows the decode scale only
        assert s.scale_max("tok_s") == 300.0
        assert s.scale_max("prefill_tok_s_mean") == 3000.0  # untouched by decode


class TestPerServerIsolation:
    def test_servers_are_independent(self):
        s1 = ServerSession("a", scale_defaults={"tok_s": 200.0})
        s2 = ServerSession("b", scale_defaults={"tok_s": 200.0})
        s1.observe(_snap(tok=250))  # only s1 sees high data
        assert s1.scale_max("tok_s") == 300.0
        assert s2.scale_max("tok_s") == 200.0  # s2 untouched

    def test_reset_one_server_leaves_other(self):
        s1 = ServerSession("a", scale_defaults={"tok_s": 200.0})
        s2 = ServerSession("b", scale_defaults={"tok_s": 200.0})
        s1.observe(_snap(tok=250))
        s2.observe(_snap(tok=250))
        s1.reset_scales()
        assert s1.scale_max("tok_s") == 200.0
        assert s2.scale_max("tok_s") == 300.0