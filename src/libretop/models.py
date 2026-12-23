"""Data model and normalization for the Strata ``/metrics`` payload.

Every field is optional: a missing key, a ``null`` value, or a wrong data type
all normalize to ``None`` ("not available"), which the UI renders as ``—``.
The monitor never invents values for fields the server does not provide.

Request identity (Strata vs. XeStrata)
--------------------------------------
Strata's finished-request records carry an explicit ``id`` (``req-NNNN``),
which always takes precedence. XeStrata's records carry **no id at all** —
the engine's own history deque keys them only by their exact start clock
(``time``, a full-precision ``time.time()`` float). For such a record the
monitor derives a deterministic *synthetic* identity (see
:func:`_synthetic_request_id`): the exact ``time`` value plus a hash of the
record's other fields. The synthetic id is stable across the standard and
the ``?requests=all`` fetch (both answer with the same immutable record),
never collides with an explicit server id (distinct ``t:`` namespace), and
uses no randomness and no position in the response. **Limitation:** two
records with an identical ``time`` *and* identical values for every other
field are indistinguishable — they receive the same synthetic id and are
treated as one request (dedup keeps a single occurrence). A record with no
usable ``time`` stays id-less: the history merge accepts it only during the
baseline observation, exactly as before.

Field meanings were verified against the Strata server source
(``serve/server.py``, ``serve/server_parts/engines.py``, ``serve/telemetry.py``)
and the XeStrata server source (``serve/server.py`` — request records,
``conversation_cache_view``, ``_latency_summary``):

* ``live.state`` is one of ``idle`` / ``reading`` / ``generating`` / ``unloaded``.
* ``live.reused`` — prompt tokens the prefix cache already held for the
  running request (RESUME).
* ``requests[].reused`` — prefix-cache tokens for that finished request;
  ``requests[].hit_rate`` is the **expert cache** hit rate (hits/lookups),
  *not* prefix reuse.
* ``requests[].gen`` / ``engine.gen`` — engine process generation; a change
  means the server (re)started and old statistics must not be mixed in.
* ``engine.drafting`` / ``engine.mtp_max`` / ``engine.lookup`` — speculative
  decoding setup (MTP drafts, prompt lookup).
* ``conversation_cache.bytes`` — RAM actually parked; ``budget_mib`` — the
  configured RAM budget. Slot occupancy and memory occupancy are independent.
* ``conversation_cache.requests`` / ``requests_reused`` count the requests in
  the server's *retained history window* (``len(hist)``), while
  ``reused_tokens`` / ``prompt_tokens`` mirror the server's cumulative
  *totals* — the two scopes coincide only while nothing has left the window
  (identical ``conversation_cache_view`` in both engines; the Cache screen
  labels the scopes when they differ).
* ``history.*`` — up to 60 samples, newest last; sampled ~1 s while the server
  has a reader, backing off when idle, so the span is not exactly 60 s.

XeStrata differences from Strata (verified against its server source):

* TTFT arrives as ``requests[].ttft_ms`` (milliseconds); Strata sends
  ``requests[].first_engine_token_s`` (seconds). Both are parsed; the UI
  normalises through :func:`~libretop.derived.request_ttft_s`.
* Request records carry no ``id`` (see *Request identity* above) and no
  ``gen``; the engine info carries no ``gen`` and no ``drafting``/``experts``
  either — the monitor never guesses those and renders ``—``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# defensive getters
# ---------------------------------------------------------------------------


def _num(value: Any) -> float | None:
    """int/float -> float; bool, str, None, anything else -> None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    return None


def _num_list(value: Any) -> list[float | None]:
    if not isinstance(value, list):
        return []
    out: list[float | None] = []
    for item in value:
        if item is None:
            out.append(None)
        else:
            n = _num(item)
            out.append(n)
    return out


# ---------------------------------------------------------------------------
# sections
# ---------------------------------------------------------------------------


@dataclass
class EngineInfo:
    model: str | None = None
    max_context: int | None = None
    version: str | None = None
    gen: int | None = None
    kv: str | None = None
    images: bool | None = None
    drafting: str | None = None
    mtp_max: int | None = None
    lookup: int | None = None
    expert_slots: int | None = None
    experts: int | None = None
    expert_cache_mib: int | None = None
    vram_free_mib: int | None = None
    conversation_cache_mib: int | None = None
    conversation_cache_slots: int | None = None


@dataclass
class LiveState:
    state: str | None = None  # idle | reading | generating | unloaded
    queued: int | None = None
    phase: str | None = None
    prompt_tokens: int | None = None
    prompt_read: int | None = None
    prompt_total: int | None = None
    generated: int | None = None
    max_tokens: int | None = None
    elapsed_s: float | None = None
    tok_s: float | None = None
    tok_s_mean: float | None = None
    prefill_tok_s_mean: float | None = None
    reused: int | None = None
    tok_s_window_s: float | None = None


@dataclass
class RequestRecord:
    id: str | None = None
    time: float | None = None
    duration_s: float | None = None
    finish: str | None = None
    gen: int | None = None
    prompt_tokens: int | None = None
    reused: int | None = None
    output_tokens: int | None = None
    first_engine_token_s: float | None = None  # Strata: TTFT in seconds
    ttft_ms: float | None = None               # XeStrata: TTFT in milliseconds
    prompt_total: int | None = None
    prompt_read: int | None = None
    engine_generated: int | None = None
    prompt_ms: float | None = None
    decode_ms: float | None = None
    decode_tok_s: float | None = None
    hit_rate: float | None = None  # expert cache hit rate for this request
    pcie_share: float | None = None
    drafts_offered: int | None = None
    drafts_accepted: int | None = None
    reasoning_recoveries: int | None = None
    ram_blobs: int | None = None
    file_blobs: int | None = None
    file_mb: float | None = None


@dataclass
class ConversationCache:
    enabled: bool | None = None
    budget_mib: int | None = None
    slots: int | None = None
    parked: int | None = None
    bytes: int | None = None
    evictions: int | None = None
    parks: int | None = None
    restores: int | None = None
    last_event: str | None = None
    last_tokens: int | None = None
    last_at: float | None = None
    refused_total: int | None = None
    last_refused: str | None = None
    disk_on: bool | None = None
    disk_files: int | None = None
    disk_mib: float | None = None
    disk_cap_mib: float | None = None
    disk_writes: int | None = None
    disk_reads: int | None = None
    requests: int | None = None
    requests_reused: int | None = None
    reused_tokens: int | None = None
    prompt_tokens: int | None = None
    last_reused: int | None = None
    last_prompt: int | None = None


@dataclass
class Hardware:
    gpu_util: float | None = None
    gpu_mem_used: int | None = None
    gpu_mem_total: int | None = None
    gpu_temp: float | None = None
    gpu_power: float | None = None
    gpu_power_limit: float | None = None
    gpu_pcie_gen: int | None = None
    gpu_pcie_gen_max: int | None = None
    gpu_pcie_width: int | None = None
    gpu_pcie_rx_mb: float | None = None
    gpu_pcie_tx_mb: float | None = None
    cpu: float | None = None
    ram_used: int | None = None
    ram_total: int | None = None
    disk_read_mb: float | None = None
    disk_write_mb: float | None = None
    tok_s: float | None = None
    tok_s_mean: float | None = None
    prefill_tok_s_mean: float | None = None


@dataclass
class HardwareStatic:
    gpu_name: str | None = None
    cpu_name: str | None = None
    cores: int | None = None
    threads: int | None = None
    gpu_count: int | None = None


@dataclass
class Totals:
    since: float | None = None
    requests: int | None = None
    prompt_tokens: int | None = None
    reused: int | None = None
    output_tokens: int | None = None
    prompt_ms: float | None = None
    decode_ms: float | None = None
    drafts_offered: int | None = None
    drafts_accepted: int | None = None


@dataclass
class MetricsSnapshot:
    """One normalized ``/metrics`` response for one server."""

    server: str
    time: float | None = None
    engine: EngineInfo = field(default_factory=EngineInfo)
    live: LiveState = field(default_factory=LiveState)
    requests: list[RequestRecord] = field(default_factory=list)
    conversation_cache: ConversationCache = field(default_factory=ConversationCache)
    hardware: Hardware = field(default_factory=Hardware)
    hardware_static: HardwareStatic = field(default_factory=HardwareStatic)
    totals: Totals = field(default_factory=Totals)
    history: dict[str, list[float | None]] = field(default_factory=dict)
    requests_kept: int | None = None


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------


def _parse_engine(raw: Any) -> EngineInfo:
    info = EngineInfo()
    if not isinstance(raw, dict):
        return info
    info.model = _str(raw.get("model"))
    info.max_context = _int(raw.get("max_context"))
    info.version = _str(raw.get("version"))
    info.gen = _int(raw.get("gen"))
    info.kv = _str(raw.get("kv"))
    info.images = _bool(raw.get("images"))
    info.drafting = _str(raw.get("drafting"))
    info.mtp_max = _int(raw.get("mtp_max"))
    info.lookup = _int(raw.get("lookup"))
    info.expert_slots = _int(raw.get("expert_slots"))
    info.experts = _int(raw.get("experts"))
    info.expert_cache_mib = _int(raw.get("expert_cache_mib"))
    info.vram_free_mib = _int(raw.get("vram_free_mib"))
    info.conversation_cache_mib = _int(raw.get("conversation_cache_mib"))
    info.conversation_cache_slots = _int(raw.get("conversation_cache_slots"))
    return info


def _parse_live(raw: Any) -> LiveState:
    live = LiveState()
    if not isinstance(raw, dict):
        return live
    live.state = _str(raw.get("state"))
    live.queued = _int(raw.get("queued"))
    live.phase = _str(raw.get("phase"))
    live.prompt_tokens = _int(raw.get("prompt_tokens"))
    live.prompt_read = _int(raw.get("prompt_read"))
    live.prompt_total = _int(raw.get("prompt_total"))
    live.generated = _int(raw.get("generated"))
    live.max_tokens = _int(raw.get("max_tokens"))
    live.elapsed_s = _num(raw.get("elapsed_s"))
    live.tok_s = _num(raw.get("tok_s"))
    live.tok_s_mean = _num(raw.get("tok_s_mean"))
    live.prefill_tok_s_mean = _num(raw.get("prefill_tok_s_mean"))
    live.reused = _int(raw.get("reused"))
    live.tok_s_window_s = _num(raw.get("tok_s_window_s"))
    return live


#: The record fields (beside ``time``, which is part of the synthetic id
#: itself) whose values take part in the synthetic-identity hash, in one
#: fixed canonical order. Any field a server adds or omits changes the hash
#: consistently — the same record always hashes to the same id.
_ID_ATTR_FIELDS = (
    "duration_s",
    "finish",
    "gen",
    "prompt_tokens",
    "reused",
    "output_tokens",
    "first_engine_token_s",
    "ttft_ms",
    "prompt_total",
    "prompt_read",
    "engine_generated",
    "prompt_ms",
    "decode_ms",
    "decode_tok_s",
    "hit_rate",
    "pcie_share",
    "drafts_offered",
    "drafts_accepted",
    "reasoning_recoveries",
    "ram_blobs",
    "file_blobs",
    "file_mb",
)


def _synthetic_request_id(rec: RequestRecord) -> str | None:
    """Deterministic stand-in identity for a record without an explicit id
    (B-05 — XeStrata compatibility).

    Basis: the record's exact ``time`` (the server's full-precision start
    clock — *not* rounded to seconds or milliseconds, so two requests that
    started even a microsecond apart stay distinct) plus a SHA-1 digest of
    every other field, which separates requests that share one ``time``.
    The result is stable across fetches (the server's finished records are
    immutable and identical in the standard and ``?requests=all`` answers),
    contains no randomness and no response index, and lives in its own
    ``t:<time>:<digest>`` namespace that an explicit server id (``req-NNNN``)
    can never reach.

    Returns ``None`` when ``time`` is missing or unusable — such a record
    keeps the id-less handling of the history merge (never a fabricated
    identity). **Limitation:** two records with the same ``time`` and the
    same values for every other field are genuinely indistinguishable; they
    receive the same id and the merge treats them as one request.
    """
    if rec.time is None:
        return None
    parts = [repr(rec.time)]
    for name in _ID_ATTR_FIELDS:
        value = getattr(rec, name)
        parts.append("" if value is None else repr(value))
    digest = hashlib.sha1("\x1f".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"t:{rec.time!r}:{digest}"


def _parse_request(raw: Any) -> RequestRecord:
    rec = RequestRecord()
    if not isinstance(raw, dict):
        return rec
    rec.id = _str(raw.get("id"))
    rec.time = _num(raw.get("time"))
    rec.duration_s = _num(raw.get("duration_s"))
    rec.finish = _str(raw.get("finish"))
    rec.gen = _int(raw.get("gen"))
    rec.prompt_tokens = _int(raw.get("prompt_tokens"))
    rec.reused = _int(raw.get("reused"))
    rec.output_tokens = _int(raw.get("output_tokens"))
    rec.first_engine_token_s = _num(raw.get("first_engine_token_s"))
    rec.ttft_ms = _num(raw.get("ttft_ms"))
    rec.prompt_total = _int(raw.get("prompt_total"))
    rec.prompt_read = _int(raw.get("prompt_read"))
    rec.engine_generated = _int(raw.get("engine_generated"))
    rec.prompt_ms = _num(raw.get("prompt_ms"))
    rec.decode_ms = _num(raw.get("decode_ms"))
    rec.decode_tok_s = _num(raw.get("decode_tok_s"))
    rec.hit_rate = _num(raw.get("hit_rate"))
    rec.pcie_share = _num(raw.get("pcie_share"))
    rec.drafts_offered = _int(raw.get("drafts_offered"))
    rec.drafts_accepted = _int(raw.get("drafts_accepted"))
    rec.reasoning_recoveries = _int(raw.get("reasoning_recoveries"))
    rec.ram_blobs = _int(raw.get("ram_blobs"))
    rec.file_blobs = _int(raw.get("file_blobs"))
    rec.file_mb = _num(raw.get("file_mb"))
    # B-05: an explicit server id always wins; only an id-less record with a
    # usable start clock gets the deterministic synthetic identity (None when
    # even that is impossible — it stays id-less, as before).
    if rec.id is None:
        rec.id = _synthetic_request_id(rec)
    return rec


def _parse_conversation_cache(raw: Any) -> ConversationCache:
    cc = ConversationCache()
    if not isinstance(raw, dict):
        return cc
    cc.enabled = _bool(raw.get("enabled"))
    cc.budget_mib = _int(raw.get("budget_mib"))
    cc.slots = _int(raw.get("slots"))
    cc.parked = _int(raw.get("parked"))
    cc.bytes = _int(raw.get("bytes"))
    cc.evictions = _int(raw.get("evictions"))
    cc.parks = _int(raw.get("parks"))
    cc.restores = _int(raw.get("restores"))
    cc.last_event = _str(raw.get("last_event"))
    cc.last_tokens = _int(raw.get("last_tokens"))
    cc.last_at = _num(raw.get("last_at"))
    cc.refused_total = _int(raw.get("refused_total"))
    cc.last_refused = _str(raw.get("last_refused"))
    cc.disk_on = _bool(raw.get("disk_on"))
    cc.disk_files = _int(raw.get("disk_files"))
    cc.disk_mib = _num(raw.get("disk_mib"))
    cc.disk_cap_mib = _num(raw.get("disk_cap_mib"))
    cc.disk_writes = _int(raw.get("disk_writes"))
    cc.disk_reads = _int(raw.get("disk_reads"))
    cc.requests = _int(raw.get("requests"))
    cc.requests_reused = _int(raw.get("requests_reused"))
    cc.reused_tokens = _int(raw.get("reused_tokens"))
    cc.prompt_tokens = _int(raw.get("prompt_tokens"))
    cc.last_reused = _int(raw.get("last_reused"))
    cc.last_prompt = _int(raw.get("last_prompt"))
    return cc


def _parse_hardware(raw: Any) -> Hardware:
    hw = Hardware()
    if not isinstance(raw, dict):
        return hw
    hw.gpu_util = _num(raw.get("gpu_util"))
    hw.gpu_mem_used = _int(raw.get("gpu_mem_used"))
    hw.gpu_mem_total = _int(raw.get("gpu_mem_total"))
    hw.gpu_temp = _num(raw.get("gpu_temp"))
    hw.gpu_power = _num(raw.get("gpu_power"))
    hw.gpu_power_limit = _num(raw.get("gpu_power_limit"))
    hw.gpu_pcie_gen = _int(raw.get("gpu_pcie_gen"))
    hw.gpu_pcie_gen_max = _int(raw.get("gpu_pcie_gen_max"))
    hw.gpu_pcie_width = _int(raw.get("gpu_pcie_width"))
    hw.gpu_pcie_rx_mb = _num(raw.get("gpu_pcie_rx_mb"))
    hw.gpu_pcie_tx_mb = _num(raw.get("gpu_pcie_tx_mb"))
    hw.cpu = _num(raw.get("cpu"))
    hw.ram_used = _int(raw.get("ram_used"))
    hw.ram_total = _int(raw.get("ram_total"))
    hw.disk_read_mb = _num(raw.get("disk_read_mb"))
    hw.disk_write_mb = _num(raw.get("disk_write_mb"))
    hw.tok_s = _num(raw.get("tok_s"))
    hw.tok_s_mean = _num(raw.get("tok_s_mean"))
    hw.prefill_tok_s_mean = _num(raw.get("prefill_tok_s_mean"))
    return hw


def _parse_hardware_static(raw: Any) -> HardwareStatic:
    st = HardwareStatic()
    if not isinstance(raw, dict):
        return st
    st.gpu_name = _str(raw.get("gpu_name"))
    st.cpu_name = _str(raw.get("cpu_name"))
    st.cores = _int(raw.get("cores"))
    st.threads = _int(raw.get("threads"))
    st.gpu_count = _int(raw.get("gpu_count"))
    return st


def _parse_totals(raw: Any) -> Totals:
    t = Totals()
    if not isinstance(raw, dict):
        return t
    t.since = _num(raw.get("since"))
    t.requests = _int(raw.get("requests"))
    t.prompt_tokens = _int(raw.get("prompt_tokens"))
    t.reused = _int(raw.get("reused"))
    t.output_tokens = _int(raw.get("output_tokens"))
    t.prompt_ms = _num(raw.get("prompt_ms"))
    t.decode_ms = _num(raw.get("decode_ms"))
    t.drafts_offered = _int(raw.get("drafts_offered"))
    t.drafts_accepted = _int(raw.get("drafts_accepted"))
    return t


def parse_metrics(raw: Any, server: str = "strata") -> MetricsSnapshot:
    """Normalize a decoded ``/metrics`` JSON payload.

    Accepts anything; sections with unexpected shapes simply stay empty.
    """
    snap = MetricsSnapshot(server=server)
    if not isinstance(raw, dict):
        return snap
    snap.time = _num(raw.get("time"))
    snap.engine = _parse_engine(raw.get("engine"))
    snap.live = _parse_live(raw.get("live"))
    reqs = raw.get("requests")
    if isinstance(reqs, list):
        snap.requests = [_parse_request(r) for r in reqs if isinstance(r, dict)]
    snap.conversation_cache = _parse_conversation_cache(raw.get("conversation_cache"))
    snap.hardware = _parse_hardware(raw.get("hardware"))
    snap.hardware_static = _parse_hardware_static(raw.get("hardware_static"))
    snap.totals = _parse_totals(raw.get("totals"))
    hist = raw.get("history")
    if isinstance(hist, dict):
        snap.history = {k: _num_list(v) for k, v in hist.items() if isinstance(v, list)}
    snap.requests_kept = _int(raw.get("requests_kept"))
    return snap