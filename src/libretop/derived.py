"""Derived statistics and formatting helpers.

Pure functions only — no I/O, no Textual. Every ratio guards against a zero
or missing denominator and returns ``None`` ("—") instead of raising or
returning a misleading number.
"""

from __future__ import annotations

from .models import MetricsSnapshot, RequestRecord, Totals

NA = "—"


def safe_div(numerator: float | int | None, denominator: float | int | None) -> float | None:
    """``numerator / denominator`` or ``None`` when either side is missing or
    the denominator is zero."""
    if numerator is None or denominator is None:
        return None
    if denominator == 0:
        return None
    return numerator / denominator


def clamp01(value: float | None) -> float | None:
    if value is None:
        return None
    return max(0.0, min(1.0, value))


# Readable chart-scale steps (× 10**n): keeps peak-hold scale maxima clean
# (200, 300, 500, 3000, …) instead of copying a noisy measured maximum.
_NICE_STEPS = (1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0)


def nice_ceil(x: float | None) -> float:
    """Round *x* up to the smallest readable ``step × 10**n`` value >= *x*.

    ``x <= 0`` (or missing) maps to ``0``. Used for stable peak-hold chart
    scales so the axis maximum is a clean number rather than the exact peak.
    """
    import math

    if x is None or x <= 0:
        return 0.0
    exp = math.floor(math.log10(x))
    base = 10.0 ** exp
    frac = x / base
    for step in _NICE_STEPS:
        if frac <= step + 1e-9:
            return step * base
    return 10.0 * base


# ---------------------------------------------------------------------------
# domain ratios
# ---------------------------------------------------------------------------


def prefix_reuse_fraction(rec: RequestRecord) -> float | None:
    """Share of a finished request's prompt the prefix cache already held."""
    return safe_div(rec.reused, rec.prompt_total)


def request_ttft_s(rec: RequestRecord) -> float | None:
    """Time-to-first-token of a finished request, in **seconds**, from
    whichever field the server provides (B-05):

    * XeStrata sends ``ttft_ms`` (milliseconds) — converted here;
    * Strata sends ``first_engine_token_s`` (seconds) — passed through
      unchanged, so the Strata rendering is bit-identical to before.

    ``None`` when the server provides neither — never a fabricated 0.
    """
    if rec.ttft_ms is not None:
        return rec.ttft_ms / 1000.0
    return rec.first_engine_token_s


def conversation_cache_reuse(snap: MetricsSnapshot) -> float | None:
    """Share of all prompt tokens the conversation cache gave back."""
    cc = snap.conversation_cache
    return safe_div(cc.reused_tokens, cc.prompt_tokens)


def mtp_acceptance(accepted: int | None, offered: int | None) -> float | None:
    """Draft acceptance: accepted / offered speculative draft tokens."""
    return safe_div(accepted, offered)


def last_request_mtp_acceptance(snap: MetricsSnapshot) -> float | None:
    if not snap.requests:
        return None
    rec = snap.requests[0]
    return mtp_acceptance(rec.drafts_accepted, rec.drafts_offered)


def total_mtp_acceptance(snap: MetricsSnapshot) -> float | None:
    t = snap.totals
    return mtp_acceptance(t.drafts_accepted, t.drafts_offered)


def expert_coverage(snap: MetricsSnapshot) -> float | None:
    """Fraction of all experts currently resident in the expert cache."""
    e = snap.engine
    return safe_div(e.expert_slots, e.experts)


def conversation_memory_fraction(snap: MetricsSnapshot) -> float | None:
    """Parked RAM bytes over the configured RAM budget (independent of slots)."""
    cc = snap.conversation_cache
    if cc.bytes is None or cc.budget_mib is None:
        return None
    return safe_div(cc.bytes, cc.budget_mib * 1024 * 1024)


def slot_fraction(cc_parked: int | None, cc_slots: int | None) -> float | None:
    return safe_div(cc_parked, cc_slots)


def gpu_mem_fraction(snap: MetricsSnapshot) -> float | None:
    hw = snap.hardware
    return safe_div(hw.gpu_mem_used, hw.gpu_mem_total)


def ram_fraction(snap: MetricsSnapshot) -> float | None:
    hw = snap.hardware
    return safe_div(hw.ram_used, hw.ram_total)


def power_fraction(snap: MetricsSnapshot) -> float | None:
    hw = snap.hardware
    return safe_div(hw.gpu_power, hw.gpu_power_limit)


def last_decode_tok_s(snap: MetricsSnapshot) -> float | None:
    """Decode speed of the most recent *finished* request (None if none)."""
    if not snap.requests:
        return None
    return snap.requests[0].decode_tok_s


def last_prefill_tok_s(snap: MetricsSnapshot) -> float | None:
    """Prefill throughput of the most recent request with a *measured* prefill
    speed: tokens actually read during prefill divided by the prefill time
    (``prompt_read / prompt_ms``) — the same quantity the Recent Requests table
    shows. Returns None when no request carries such a measurement.
    """
    for rec in snap.requests:
        if rec.prompt_ms:
            speed = safe_div(rec.prompt_read, rec.prompt_ms / 1000.0)
            if speed is not None:
                return speed
    return None


def aggregate_prefill_tok_s(totals: Totals | None) -> float | None:
    """Aggregate prefill throughput from the server's cumulative totals.

    The ratio of tokens *actually processed* during prefill to the cumulative
    prefill time — ``sum(processed) / sum(prompt_ms)`` with
    ``processed = prompt_tokens - reused``. Tokens served from the prefix
    cache never went through the model, so counting them (as a plain
    ``prompt_tokens / prompt_ms`` does) inflates the result by the cache-hit
    share: at 99 % reuse a real ~1.5K tok/s turns into a bogus ~170K tok/s.

    Strata's ``totals`` does not expose a processed-token counter directly;
    the per-request field ``prompt_read`` satisfies ``prompt_read ==
    prompt_tokens - reused`` on real data (verified), so the difference is
    the reliable derived source. This is a time-weighted aggregate, *not*
    the arithmetic mean of per-request speeds.

    Returns ``None`` ("—") whenever the totals cannot yield a reliable
    figure: missing fields, zero/missing prefill time, or inconsistent
    counters (``reused`` exceeding ``prompt_tokens``). A fully cached window
    (nothing processed, time > 0) is a truthful ``0.0``, not missing data.
    """
    if totals is None:
        return None
    total = totals.prompt_tokens
    reused = totals.reused
    ms = totals.prompt_ms
    if total is None or reused is None or not ms:
        return None
    processed = total - reused
    if processed < 0:
        return None  # inconsistent counters — "—" beats a bogus speed
    return safe_div(processed, ms / 1000.0)


def current_decode_state(snap: MetricsSnapshot) -> bool:
    return snap.live.state == "generating"


# ---------------------------------------------------------------------------
# formatting
# ---------------------------------------------------------------------------


def fmt_num(value: float | None, digits: int = 1, suffix: str = "") -> str:
    if value is None:
        return NA
    return f"{value:.{digits}f}{suffix}"


def fmt_int(value: int | None) -> str:
    if value is None:
        return NA
    return f"{value:,}".replace(",", " ")


def fmt_tokens(value: int | None) -> str:
    """Compact token counts: 950, 12.4K, 1.23M."""
    if value is None:
        return NA
    n = abs(value)
    sign = "-" if value < 0 else ""
    if n >= 1_000_000:
        return f"{sign}{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{sign}{n / 1_000:.1f}K"
    return f"{sign}{n}"


def fmt_bytes(num_bytes: int | None, digits: int = 1) -> str:
    """Binary units: B, KiB, MiB, GiB, TiB."""
    if num_bytes is None:
        return NA
    n = float(num_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024.0 or unit == "TiB":
            if unit == "B":
                return f"{int(n)} B"
            return f"{n:.{digits}f} {unit}"
        n /= 1024.0
    return NA  # pragma: no cover


def fmt_mib(mib: float | int | None, digits: int = 2) -> str:
    if mib is None:
        return NA
    return fmt_bytes(int(mib) * 1024 * 1024, digits=digits)


_UNITS = ("B", "KiB", "MiB", "GiB", "TiB")


def fmt_bytes_pair(used: int | None, total: int | None, digits: int = 1) -> str:
    """``used/total`` in a single shared binary unit, e.g. ``30.4/31.9 GiB``.

    Compact enough for a fixed-width, right-aligned value column.
    """
    if used is None or total is None:
        return NA
    divs = 0
    n = float(total)
    while n >= 1024.0 and divs < len(_UNITS) - 1:
        n /= 1024.0
        divs += 1
    u = float(used)
    for _ in range(divs):
        u /= 1024.0
    unit = _UNITS[divs]
    if unit == "B":
        return f"{int(u)}/{int(n)} B"
    return f"{u:.{digits}f}/{n:.{digits}f} {unit}"


def fmt_pct(fraction: float | None, digits: int = 1) -> str:
    if fraction is None:
        return NA
    return f"{fraction * 100:.{digits}f}%"


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return NA
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, secs = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes}m{secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"


def fmt_clock(epoch: float | None) -> str:
    """Local HH:MM:SS for an epoch timestamp."""
    if epoch is None:
        return NA
    import time as _time

    return _time.strftime("%H:%M:%S", _time.localtime(epoch))


def fmt_age(seconds: float | None) -> str:
    if seconds is None:
        return NA
    if seconds < 60:
        return f"{seconds:.0f}s ago"
    return fmt_duration(seconds)


def bar(fraction: float | None, width: int, filled: str = "█", empty: str = "░") -> str:
    """Text progress bar; ``None`` renders as an empty dashed track."""
    if width <= 0:
        return ""
    if fraction is None:
        return empty * width
    frac = clamp01(fraction)
    assert frac is not None
    n = round(frac * width)
    return filled * n + empty * (width - n)