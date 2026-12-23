"""Per-server monitor session state and bounded history.

Each configured server gets its own :class:`ServerSession`. Nothing is ever
shared between servers, so switching servers can never mix histories or
statistics.

Restart / counter-reset handling
--------------------------------
The Strata engine exposes ``engine.gen`` (engine process generation) and
``requests[].gen``. When the generation changes, statistics from the previous
instance must not be merged with the new one. We additionally watch the
server clock (``time``) and the monotonic ``totals.requests`` counter: a
clock that jumps backwards or a counter that decreases means the server was
restarted (or its state was reset) and the session is rebased.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

from .derived import nice_ceil, safe_div, mtp_acceptance
from .models import ConversationCache, MetricsSnapshot, RequestRecord

#: Capacity of the backfilled short-prefill store. A backfill leaves the
#: visible 60-slot timeline ~60 s after it happened, so a little headroom keeps
#: recent entries available for placement without unbounded growth.
PREFILL_BACKFILL_CAPACITY = 90

#: Per-request history capacity: the Requests-screen record buffer, the
#: aligned :class:`RequestSample` sequence and the per-request cache rings
#: (expert hit rate, prefix reuse — x-axis is request order). Raised to 500 to
#: match the Strata server's own bounded deque (it keeps the last 500 finished
#: requests), so a full-history fetch seeds the charts and table completely.
#: The *time*-based rings (live decode/prefill samples, CC usage, cache-event
#: deltas — x-axis is time, one sample per poll) keep ``history_samples``;
#: they are not per-request and grow with the poll rate, not the server's
#: deque.
REQUEST_HISTORY_CAPACITY = 500

#: Age (server-clock seconds) after which a backfilled short prefill is pruned.
#: Generous: the exact visible window is enforced at placement time by slot
#: index, so this only bounds memory and must not drop a still-placeable entry.
_PREFILL_PLACE_WINDOW_S = 600.0

# History series rendered as charts; each gets a stable peak-hold scale that is
# tracked per server and per metric (see ServerSession.update_scales).
CHART_SCALE_METRICS = (
    "tok_s",
    "prefill_tok_s_mean",
    "gpu_util",
    "gpu_mem_used",
    "gpu_temp",
    "gpu_power",
    "cpu",
    "ram_used",
    "disk_read_mb",
)

#: The cumulative totals counters behind the Monitor Session statistics —
#: the ``Totals`` dataclass field names. A-05 watches them against the last
#: valid observation; A-06 baselines each at its first valid sight.
TOTAL_COUNTERS = (
    "requests",
    "prompt_tokens",
    "reused",
    "output_tokens",
    "prompt_ms",
    "decode_ms",
    "drafts_offered",
    "drafts_accepted",
)


class RingBuffer:
    """Fixed-capacity ring of ``(timestamp, value)`` samples, oldest first."""

    __slots__ = ("_items", "capacity")

    def __init__(self, capacity: int) -> None:
        self.capacity = max(1, int(capacity))
        self._items: deque[tuple[float, float | None]] = deque(maxlen=self.capacity)

    def append(self, timestamp: float, value: float | None) -> None:
        self._items.append((timestamp, value))

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self):
        return iter(self._items)

    @property
    def items(self) -> list[tuple[float, float | None]]:
        return list(self._items)

    @property
    def values(self) -> list[float | None]:
        return [v for _, v in self._items]

    @property
    def last_value(self) -> float | None:
        """Most recent non-None value, or None."""
        for _, v in reversed(self._items):
            if v is not None:
                return v
        return None

    def clear(self) -> None:
        self._items.clear()

    def mean(self) -> float | None:
        vals = [v for _, v in self._items if v is not None]
        if not vals:
            return None
        return sum(vals) / len(vals)


@dataclass
class FetchError:
    kind: str  # "offline" | "timeout" | "http_error" | "bad_json" | "bad_payload"
    message: str = ""
    at: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class RequestSample:
    """One completed request's chart metrics for the History screen.

    All four History charts read the *same* sample sequence, so a request
    keeps the same horizontal position in every chart. A metric that is
    missing for a request is ``None`` — a gap in that chart only, never a
    fabricated value and never a removed sample (which would shift the
    charts apart).
    """

    id: str | None = None
    decode: float | None = None   # decode_tok_s — the Requests-table metric
    prefill: float | None = None  # prompt_read / (prompt_ms / 1000) — processed tokens only
    mtp: float | None = None      # acceptance 0..1; None = no speculation / unavailable
    context: int | None = None    # total input tokens, *including* cache-served

    @classmethod
    def from_record(cls, rec: RequestRecord) -> RequestSample:
        return cls(
            id=rec.id,
            decode=rec.decode_tok_s,
            # the verified prefill metric: actually processed tokens over the
            # prefill time — cache-served tokens never enter the numerator
            prefill=ServerSession._measured_prefill(rec),
            # None when the request did not use speculation (offered == 0/None);
            # a real 0 % acceptance stays 0.0
            mtp=mtp_acceptance(rec.drafts_accepted, rec.drafts_offered),
            # context size = total input tokens incl. the cache-served part
            context=rec.prompt_total or rec.prompt_tokens,
        )


@dataclass
class ServerSession:
    """All monitor-side state for one server."""

    server: str
    history_capacity: int = 300
    #: capacity of the *per-request* series (see REQUEST_HISTORY_CAPACITY);
    #: the time-based rings above use ``history_capacity``
    request_capacity: int = REQUEST_HISTORY_CAPACITY

    last_snapshot: MetricsSnapshot | None = None
    last_success_mono: float | None = None
    last_error: FetchError | None = None
    consecutive_errors: int = 0

    decode_ring: RingBuffer = field(init=False)
    prefill_ring: RingBuffer = field(init=False)

    #: Backfilled *short-prefill* measurements. The overview PREFILL chart is a
    #: continuous timeline based on the server's ``history.prefill_tok_s_mean``
    #: (synchronised with Decode, scrolling, zero baseline while idle). That
    #: ~1 Hz gauge misses a prefill that finishes between two samples — common
    #: with high prefix reuse. Each such completed request contributes one
    #: ``(prefill_server_time, speed)`` entry here, where ``prefill_server_time``
    #: is the request's *start* clock (the prefill moment, never the completion
    #: time). :meth:`prefill_series` folds recent entries into the timeline at
    #: their estimated position. Bounded ring; never fabricated, never
    #: interpolated; a request whose prefill was captured live is not stored.
    _backfilled_prefills: deque = field(init=False)

    # -- prefill attribution / dedup state (see _update_prefill_backfill)
    #: ids of completed requests already processed (dedup)
    _prefill_seen_ids: set[str] = field(init=False, default_factory=set)
    #: the current request list has been baselined (first observation)
    _prefill_baselined: bool = field(init=False, default=False)
    #: a valid live sample was observed during the in-flight reading episode
    _live_prefill_captured: bool = field(init=False, default=False)
    #: server clock of the last observed live sample (de-dup guard)
    _last_prefill_sample_time: float | None = field(init=False, default=None)

    # -- cache-screen histories (bounded rings, this server only) ------------
    #: conversation cache usage in *bytes*, one sample per poll (the x-axis is
    #: time). Rendered against a fixed 0..capacity scale.
    cc_usage_ring: RingBuffer = field(init=False)
    #: expert cache hit rate in *percent* of each completed request — a
    #: per-request metric, so the x-axis is request order, not time. No
    #: samples are invented while the server is idle.
    expert_hit_ring: RingBuffer = field(init=False)
    #: prefix cache reuse in *percent* of each completed request (x-axis:
    #: request order). A real 0 % is stored; missing data is skipped.
    prefix_reuse_ring: RingBuffer = field(init=False)
    #: conversation-cache event *deltas* between polls — the server exposes
    #: only cumulative counters (parks / restores / evictions), so the charts
    #: show the increment per poll, never the cumulative value.
    cc_parks_ring: RingBuffer = field(init=False)
    cc_restores_ring: RingBuffer = field(init=False)
    cc_evictions_ring: RingBuffer = field(init=False)
    #: previous {parks, restores, evictions} counters for the delta computation
    _event_prev: dict[str, int] | None = field(init=False, default=None)

    #: Shared per-request history for the History-screen charts: ONE bounded
    #: sequence of structured :class:`RequestSample`s — all four charts index
    #: the same sequence, so a request keeps the same horizontal position
    #: everywhere and a missing metric is a gap, never a shift. Bounded by
    #: ``request_capacity``; per server; deduplicated by request id; no
    #: samples while the server is idle.
    request_history: deque = field(init=False)
    #: The full :class:`~libretop.models.RequestRecord`s behind
    #: ``request_history`` — same order, same bound, fed in the same dedup
    #: pass. The Requests screen renders *this* buffer (every field, detail
    #: included), so it shows all requests the session accumulated (seeded
    #: from the server's full history, then extended by each poll) instead
    #: of only the newest 12 a standard poll carries.
    request_records: deque = field(init=False)
    #: the request buffer has been seeded (first observation). One flag drives
    #: both the record/request-sample buffers and the per-request cache rings —
    #: they share the same dedup truth (see :meth:`_update_request_history`).
    _request_baselined: bool = field(init=False, default=False)
    #: A-04: the cumulative completed-request counter of the last successful
    #: observation — the ruler for gap detection between standard polls.
    _gap_prev_requests: float | None = field(init=False, default=None)
    #: A-04: set by :meth:`observe` when the server's cumulative counter
    #: advanced by more than the records the poll newly recorded — requests
    #: finished between polls that the standard window did not carry. The app
    #: turns this into a one-shot full fetch, and never acts on it after a
    #: full response (that answer is the server's complete truth).
    gap_detected: bool = False

    engine_gen: int | None = None
    #: A-03: at least one snapshot has been observed. This — never the mere
    #: existence of the session object — is the "history initialised" signal
    #: for the full-fetch trigger: ``SessionStore.get`` may create a session
    #: at any time (state refresh, screens) without any history being loaded.
    seen_snapshot: bool = False
    last_server_time: float | None = None
    baseline_totals: dict[str, float] = field(default_factory=dict)
    #: A-05: the last *valid* value of every cumulative counter — the ruler
    #: for reset detection (a drop against this, not against the session
    #: baseline, is a reset). A missing value (None) never overwrites it.
    _last_totals: dict[str, float] = field(init=False, default_factory=dict)
    session_started_mono: float | None = None
    restarts: int = 0
    poll_count: int = 0
    ok_count: int = 0

    #: configured chart-scale maxima per metric (e.g. ``{"tok_s": 200}``),
    #: injected from config. Peaks start here and only ever grow.
    scale_defaults: dict[str, float] = field(default_factory=dict)
    #: last seen engine model — a change resets the stable scales.
    engine_model: str | None = None
    #: peak-hold chart-scale maxima per metric (never lowered in normal run).
    _scale_peaks: dict[str, float] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        # time-based rings: one sample per poll, bounded by history_samples
        self.decode_ring = RingBuffer(self.history_capacity)
        self.prefill_ring = RingBuffer(self.history_capacity)
        self._backfilled_prefills: deque = deque(maxlen=PREFILL_BACKFILL_CAPACITY)
        self.cc_usage_ring = RingBuffer(self.history_capacity)
        self.cc_parks_ring = RingBuffer(self.history_capacity)
        self.cc_restores_ring = RingBuffer(self.history_capacity)
        self.cc_evictions_ring = RingBuffer(self.history_capacity)
        # per-request series: request order, seeded from the server's history
        self.expert_hit_ring = RingBuffer(self.request_capacity)
        self.prefix_reuse_ring = RingBuffer(self.request_capacity)
        self.request_history: deque = deque(maxlen=self.request_capacity)
        self.request_records: deque = deque(maxlen=self.request_capacity)

    # -- observation ---------------------------------------------------------

    def observe(self, snap: MetricsSnapshot, *, mono: float | None = None) -> str:
        """Record a successful snapshot. Returns an event tag:

        ``"restart"``  — a new engine generation / reset was detected
        ``"rebase"``   — counters went backwards without a gen change
        ``"ok"``       — normal update
        """
        mono = time.monotonic() if mono is None else mono
        event = "ok"

        gen = snap.engine.gen
        if self.engine_gen is not None and gen is not None and gen != self.engine_gen:
            event = "restart"
        elif (
            snap.time is not None
            and self.last_server_time is not None
            and snap.time < self.last_server_time - 5.0
        ):
            # server clock jumped backwards -> new instance
            event = "restart"
        elif event == "ok":
            # A-05: cumulative counters are compared against the LAST VALID
            # observation, not the session baseline — a drop the baseline
            # cannot see (100 -> 150 -> 120 with an unchanged gen) is still a
            # reset. The requests counter resetting means a fresh workload
            # generation (full rebase, as before); any *other* counter
            # dropping on its own is rebased per counter — without engine-
            # restart evidence the histories stay.
            dropped = self._dropped_counters(snap)
            if "requests" in dropped:
                event = "rebase"
            elif dropped:
                for name in dropped:
                    self.baseline_totals[name] = float(getattr(snap.totals, name))

        if event in ("restart", "rebase"):
            # Drop session-local speed history and rebase the totals baseline
            # onto the *new* snapshot, so statistics from the previous server
            # instance are never mixed with the new one.
            self.decode_ring.clear()
            self.prefill_ring.clear()
            self._reset_cache_history()
            self.session_started_mono = mono
            self.baseline_totals = self._totals_dict(snap)
            # Minor (A-05 follow-up): the A-05 reset ruler must not keep the
            # previous instance's values either — the per-counter loop below
            # rebuilds it from the new snapshot's valid counters. A counter
            # missing in the restart snapshot and reappearing later is then
            # a first valid sight (A-06), never a "drop" of the old instance.
            self._last_totals = {}
            if event == "restart":
                self.restarts += 1

        # A model change is a fresh workload profile — reset the stable chart
        # scales too. Scales never reset on quiet periods, idle gaps, screen /
        # theme / size changes (those do not touch the session at all).
        model_changed = (
            self.engine_model is not None
            and snap.engine.model is not None
            and snap.engine.model != self.engine_model
        )
        if event in ("restart", "rebase") or model_changed:
            self.reset_scales()
            # A restart / rebase / model change is a fresh workload: drop the
            # backfilled short-prefill store and re-baseline request attribution
            # so old and new instances are never mixed.
            self._reset_prefill_backfill()
            if model_changed and event == "ok":
                # A new model profile restarts the *per-request* cache series;
                # usage and event histories describe the cache itself and stay.
                self._reset_cache_request_history()

        self.engine_gen = gen
        self.engine_model = snap.engine.model
        self.last_server_time = snap.time
        self.last_snapshot = snap
        self.seen_snapshot = True  # A-03: history initialisation is explicit
        self.last_success_mono = mono
        self.last_error = None
        self.consecutive_errors = 0
        self.poll_count += 1
        self.ok_count += 1
        if self.session_started_mono is None:
            self.session_started_mono = mono

        # A-06: per-counter baseline at the first *valid* sight of each
        # counter. A counter missing at session start and appearing later is
        # baselined onto its first observed value — the work before that
        # sighting is unknown and is never counted as Monitor Session work
        # (the old behaviour counted the whole cumulative value). The same
        # loop maintains ``_last_totals`` (the A-05 reset ruler); a missing
        # value (None) never overwrites either.
        for name in TOTAL_COUNTERS:
            value = getattr(snap.totals, name)
            if value is not None:
                if name not in self.baseline_totals:
                    self.baseline_totals[name] = float(value)
                self._last_totals[name] = float(value)

        # Local speed history: only sample while the server reports activity,
        # so idle time is not recorded as a stream of zeros.
        if snap.live.state == "generating" and snap.live.tok_s is not None:
            self.decode_ring.append(mono, snap.live.tok_s)

        # Track backfilled short prefills + live-capture state for the PREFILL
        # timeline chart (server history base). The chart itself is assembled at
        # render time by prefill_series().
        self._update_prefill_backfill(snap)

        # Shared per-request history for the History-screen charts (one
        # aligned sequence, dedup by id, no idle samples). Merged FIRST:
        # the per-request cache rings are derived from this buffer (B-01),
        # so a late-landing record keeps its true position everywhere.
        new_count = self._update_request_history(snap, mono=mono)

        # Cache-screen histories (bounded rings, this server only): usage,
        # event deltas and the per-request cache metrics.
        self._update_cache_histories(snap, mono=mono)

        # A-04 gap detection: the server's cumulative completed-request
        # counter advanced by more than this poll newly recorded — requests
        # finished between polls that the standard 12-record window did not
        # carry. Only on plain ok polls with a complete, id-carrying window:
        # restart / rebase / model change / missing counters / idless records
        # never trigger it (a reset or a deliberately dropped buffer is not a
        # gap). No assumption of sequential ids — the ruler is the counter.
        cur_req = snap.totals.requests
        self.gap_detected = False
        if (
            event == "ok"
            and not model_changed
            and cur_req is not None
            and self._gap_prev_requests is not None
            and snap.requests
            and all(r.id for r in snap.requests)
            and float(cur_req) - self._gap_prev_requests > new_count
        ):
            self.gap_detected = True
        if cur_req is not None:
            self._gap_prev_requests = float(cur_req)

        # Legacy live-only prefill ring (History-screen session stats; unchanged
        # semantics — live reading samples only, no completed-request backfill).
        if snap.live.state == "reading" and snap.live.prefill_tok_s_mean is not None:
            self.prefill_ring.append(mono, snap.live.prefill_tok_s_mean)

        # Peak-hold the stable chart scales from this snapshot's history.
        self.update_scales(snap)
        return event

    def observe_error(self, error: FetchError, *, mono: float | None = None) -> None:
        mono = time.monotonic() if mono is None else mono
        self.last_error = error
        self.consecutive_errors += 1
        self.poll_count += 1

    # -- PREFILL timeline: backfilled short prefills ------------------------

    @staticmethod
    def _measured_prefill(rec: RequestRecord) -> float | None:
        """Measured prefill speed of a *completed* request: tokens actually read
        during prefill over the prefill time — the same quantity the Recent
        Requests table shows (``prompt_read / (prompt_ms / 1000)``). ``None``
        when the request carries no usable measurement (never a fabricated 0)."""
        if not rec.prompt_ms:
            return None
        return safe_div(rec.prompt_read, rec.prompt_ms / 1000.0)

    def _reset_prefill_backfill(self) -> None:
        """Drop the backfilled short-prefill store and its attribution state
        (server restart / rebase / model change). The next observation
        re-baselines the request list, so no stale request is ever folded in."""
        self._backfilled_prefills.clear()
        self._prefill_seen_ids.clear()
        self._prefill_baselined = False
        self._live_prefill_captured = False
        self._last_prefill_sample_time = None

    def _update_prefill_backfill(self, snap: MetricsSnapshot) -> None:
        """Record backfilled *short* prefills for the PREFILL timeline chart.

        The chart's base timeline is the server's ``history.prefill_tok_s_mean``
        (already contains the live reading samples and scrolls like Decode). Its
        ~1 Hz gauge misses a prefill that finishes between two samples, so a
        *newly completed* request whose prefill the live sampling did not capture
        contributes its measured speed here, stamped with the request's **start**
        clock (the prefill moment, never the completion time) so
        :meth:`prefill_series` can place it on the timeline.

        Deduplicated by request id; a request whose prefill was captured live is
        not stored; a request without a usable measurement or a start clock adds
        nothing. The first observation only baselines the request list (those
        requests predate this monitor run).

        *Limitation (Strata API):* ``live`` exposes no request id, so capture is
        decided per reading *episode* (sequential requests are exact; several
        completing between two polls share one decision — conservatively, only
        backfill when nothing was captured live). The timeline placement uses the
        request start clock against the ~1 Hz active sampling rate, so it is an
        estimate (documented), not an exact slot.
        """
        if not self._prefill_baselined:
            self._prefill_seen_ids = {r.id for r in snap.requests if r.id}
            self._prefill_baselined = True
        else:
            new_reqs = [
                r for r in snap.requests if r.id and r.id not in self._prefill_seen_ids
            ]
            for rec in new_reqs:
                speed = self._measured_prefill(rec)
                if (
                    speed is not None
                    and speed > 0
                    and rec.time is not None
                    and not self._live_prefill_captured
                ):
                    self._backfilled_prefills.append((rec.time, speed))
            # Re-baseline onto the current window: ids that left the server's
            # request list can never reappear, bounding memory without ever
            # re-processing a request.
            self._prefill_seen_ids = {r.id for r in snap.requests if r.id}
            if new_reqs:
                # The reading episode the backfilled requests belonged to is over.
                self._live_prefill_captured = False

        # Live-capture observation — the request reading *now*. Processed after
        # the backfill so it cannot mask the requests that just finished.
        if snap.live.state == "reading" and snap.live.prefill_tok_s_mean is not None:
            if snap.time is None or snap.time != self._last_prefill_sample_time:
                self._live_prefill_captured = True
                self._last_prefill_sample_time = snap.time

        # Prune backfills that have long since flowed out of the visible window.
        if snap.time is not None:
            cutoff = snap.time - _PREFILL_PLACE_WINDOW_S
            bf = self._backfilled_prefills
            while bf and bf[0][0] is not None and bf[0][0] < cutoff:
                bf.popleft()

    def prefill_series(self, snap: MetricsSnapshot) -> list:
        """The overview PREFILL chart series: the server's ``prefill_tok_s_mean``
        timeline with recent backfilled short prefills folded in at their
        estimated position.

        A backfill is placed ``round(snap.time - prefill_time)`` slots from the
        newest sample (the server samples ~1 Hz while active). It is skipped
        when that position is outside the visible window or already holds a real
        measurement, so a backfill never overwrites live data and never invents
        a value where the server already recorded one. The returned list is a
        fresh copy — the server's history is never mutated.
        """
        base = list((snap.history or {}).get("prefill_tok_s_mean") or [])
        if not base or snap.time is None or not self._backfilled_prefills:
            return base
        n = len(base)
        for prefill_time, value in self._backfilled_prefills:
            if prefill_time is None:
                continue
            slots_ago = round(snap.time - prefill_time)
            if slots_ago < 0 or slots_ago >= n:
                continue  # flowed out of the visible window (or in the future)
            idx = n - 1 - slots_ago
            current = base[idx]
            if current is None or current == 0.0:
                base[idx] = value  # fill the missed prefill; never overwrite real data
        return base

    # -- cache-screen histories ----------------------------------------------

    def _reset_cache_history(self) -> None:
        """Drop every session history (server restart / counter rebase):
        old-instance data must never mix with the new one. Covers the cache
        rings and the shared per-request history."""
        self.cc_usage_ring.clear()
        self.expert_hit_ring.clear()
        self.prefix_reuse_ring.clear()
        self.cc_parks_ring.clear()
        self.cc_restores_ring.clear()
        self.cc_evictions_ring.clear()
        self._event_prev = None
        self._reset_request_history()

    def _reset_cache_request_history(self) -> None:
        """Drop the *per-request* histories on a model change: a new workload
        profile restarts those series (cache rings + shared request history).
        Usage and event histories describe the cache itself and survive."""
        self.expert_hit_ring.clear()
        self.prefix_reuse_ring.clear()
        self._reset_request_history()

    def _reset_request_history(self) -> None:
        """Clear the shared per-request chart history and the record buffer.
        The next observation re-seeds them (the buffers themselves are the
        dedup state — there is no separate id set to reset)."""
        self.request_history.clear()
        self.request_records.clear()
        self._request_baselined = False

    @staticmethod
    def _ordered_response(reqs, *, include_idless: bool):
        """One response window (newest first) -> ``(oldest-first records, id
        set)``, de-duplicated *within the window* (a repeated id keeps its
        newest occurrence). Records without a usable id cannot be matched
        across polls; ``include_idless`` keeps them only for the first
        (baseline) observation so they can never be re-added and duplicated.
        """
        seen: set = set()
        out: list = []
        for r in reqs:  # newest first
            rid = r.id
            if rid:
                if rid in seen:
                    continue
                seen.add(rid)
            elif not include_idless:
                continue
            out.append(r)
        out.reverse()  # oldest first — the server's own chronological order
        return out, seen

    def _update_request_history(self, snap: MetricsSnapshot, *, mono: float) -> int:
        """Record *newly completed* requests in the shared History-screen
        sequence and the Requests-screen record buffer. Returns the number of
        requests newly recorded by this observation (gap detection, A-04).

        The buffer is **merged** with each response window, not appended with
        a seen-id set that only tracks the last window: a re-sent window
        (full fetch after a standard poll, switch-back, outage recovery) can
        never re-append or reorder records already buffered, and records the
        server still holds but the buffer never saw (a window skip filled by
        a full fetch) land in their true chronological position. The rule is
        exact because the server's deque only evicts at its old end: buffer
        records absent from the response are older than the response's
        oldest record and form the merge prefix; the response then follows
        in server order. Dedup is by request id over the whole buffer — the
        buffers themselves (bounded by ``request_capacity``) are the only
        state, so no id set grows without bound. An empty response merges to
        a no-op (it never wipes the seen state).

        XeStrata records carry no explicit id; the parser gives each one a
        deterministic synthetic identity (exact start clock + attribute
        hash — see :func:`libretop.models._synthetic_request_id`), so
        this one merge/dedup machinery covers both engines and repeated
        deliveries of the same request never duplicate it. A record with
        neither an explicit id nor a usable ``time`` stays genuinely id-less:
        it is accepted only during the baseline observation and can never
        re-enter — the honest behaviour for data that cannot be identified."""
        reqs = snap.requests  # newest first
        ordered, resp_ids = self._ordered_response(
            reqs, include_idless=not self._request_baselined
        )
        if not self._request_baselined:
            # first observation: the response seeds both buffers
            self._request_baselined = True
            for rec in ordered:
                self.request_history.append(RequestSample.from_record(rec))
                self.request_records.append(rec)
            return len(ordered)
        buffered_ids = {rec.id for rec in self.request_records if rec.id}
        new_count = sum(1 for rec in ordered if rec.id not in buffered_ids)
        merged = [rec for rec in self.request_records if rec.id not in resp_ids]
        merged.extend(ordered)
        self.request_records = deque(
            merged[-self.request_capacity:], maxlen=self.request_capacity
        )
        # the aligned sample sequence mirrors the record buffer exactly (same
        # order, same bound) — the four History charts stay index-aligned
        self.request_history = deque(
            (RequestSample.from_record(rec) for rec in self.request_records),
            maxlen=self.request_capacity,
        )
        return new_count

    def _update_cache_histories(self, snap: MetricsSnapshot, *, mono: float) -> None:
        """Sample the cache-screen rings from one snapshot — the same poll
        loop, no extra API calls. Missing values are never fabricated: a
        ``None`` skips the sample, a real ``0.0`` is stored."""
        cc = snap.conversation_cache
        # conversation cache usage in bytes — rendered on a fixed 0..capacity
        # scale; the real drops on release/eviction are kept as-is.
        if cc.bytes is not None:
            self.cc_usage_ring.append(mono, float(cc.bytes))
        self._update_event_deltas(cc, mono=mono)
        self._update_cache_request_histories(mono=mono)

    def _update_event_deltas(self, cc: ConversationCache, *, mono: float) -> None:
        """Store the *increment* of each cumulative event counter between two
        polls, tracked per counter: a counter that goes backwards without a
        detected restart is a reset — only *that* counter's delta is skipped
        (a gap, never a fabricated value) and it re-baselines; the other
        counters keep their real increments. Incomplete counters re-baseline
        everything without a sample."""
        cur = {"parks": cc.parks, "restores": cc.restores, "evictions": cc.evictions}
        if any(v is None for v in cur.values()):
            self._event_prev = None
            return
        prev = self._event_prev
        if prev is None:
            self._event_prev = cur  # first sight: baseline, no delta yet
            return
        for name, ring in (
            ("parks", self.cc_parks_ring),
            ("restores", self.cc_restores_ring),
            ("evictions", self.cc_evictions_ring),
        ):
            c, p = cur[name], prev[name]
            if c >= p:
                ring.append(mono, float(c - p))
            # else: this counter reset underneath us — skip its delta only
        self._event_prev = cur

    def _update_cache_request_histories(self, *, mono: float) -> None:
        """B-01: rebuild the per-request cache rings from the merged record
        buffer — the same chronological source the History charts use —
        instead of appending as records happen to arrive. A record that
        lands late (a gap filled by a later full fetch, an older window
        merged after newer ones) therefore keeps its true position in BOTH
        cache graphs, exactly like in the History charts. Missing metrics
        are skipped (a gap, never fabricated), a real ``0.0`` is stored, and
        the ring capacity matches the buffer bound. The time-based cache
        charts (usage, event deltas) are untouched."""
        self.expert_hit_ring.clear()
        self.prefix_reuse_ring.clear()
        for rec in self.request_records:  # oldest first — buffer order
            self._append_request_cache_metrics(rec, mono=mono)

    def _append_request_cache_metrics(
        self, rec: RequestRecord, *, mono: float
    ) -> None:
        hit = rec.hit_rate
        if hit is not None:
            # expert cache hit rate for *this* request, in percent — a true
            # 0 % is stored; a missing rate skips the sample
            self.expert_hit_ring.append(mono, hit * 100.0)
        reused = rec.reused
        total = rec.prompt_total or rec.prompt_tokens
        if reused is not None and total:
            # prefix cache: share of this request's prompt already held
            self.prefix_reuse_ring.append(mono, reused / total * 100.0)

    # -- stable chart scales (peak hold) ------------------------------------

    def update_scales(self, snap: MetricsSnapshot) -> None:
        """Peak-hold the chart scale maxima from a snapshot's server history.

        A metric's maximum only ever grows, and always to a *readable* value
        (:func:`~libretop.derived.nice_ceil`). Quiet periods, idle gaps,
        a performance drop or an old maximum leaving the 60-sample history
        window therefore never shrink the scale — only a restart, a model
        change or an explicit :meth:`reset_scales` do.
        """
        history = snap.history or {}
        for metric in CHART_SCALE_METRICS:
            series = list(history.get(metric) or [])
            if metric == "prefill_tok_s_mean":
                # The overview PREFILL chart plots the server timeline augmented
                # with backfilled short prefills, so its stable scale peak-holds
                # from those measured speeds too.
                series.extend(value for _t, value in self._backfilled_prefills)
            numeric = [v for v in series if v is not None]
            if not numeric:
                continue
            candidate = nice_ceil(max(numeric))
            current = self._scale_peaks.get(metric, self.scale_defaults.get(metric, 0.0))
            self._scale_peaks[metric] = max(current, candidate)

    def scale_max(self, metric: str) -> float | None:
        """The current peak-hold scale maximum for *metric* (None if unknown).

        Falls back to the configured default so a metric with a configured max
        (decode / prefill) shows a stable scale even before any data arrives.
        """
        if metric in self._scale_peaks:
            return self._scale_peaks[metric]
        return self.scale_defaults.get(metric)

    def reset_scales(self) -> None:
        """Forget all peak-hold maxima (they revert to the configured defaults)."""
        self._scale_peaks.clear()

    def _dropped_counters(self, snap: MetricsSnapshot) -> list[str]:
        """A-05: the cumulative counters that *decreased* against the last
        valid observation. A missing value (None) on either side is never a
        drop — unknown is not a reset."""
        dropped: list[str] = []
        for name in TOTAL_COUNTERS:
            cur = getattr(snap.totals, name)
            last = self._last_totals.get(name)
            if cur is not None and last is not None and float(cur) < last:
                dropped.append(name)
        return dropped

    @staticmethod
    def _totals_dict(snap: MetricsSnapshot) -> dict[str, float]:
        t = snap.totals
        out: dict[str, float] = {}
        for name in TOTAL_COUNTERS:
            value = getattr(t, name)
            if value is not None:
                out[name] = float(value)
        return out

    # -- session aggregates ---------------------------------------------------

    def session_totals(self) -> dict[str, float | None]:
        """Server totals minus the session baseline (work done while this
        monitor ran). Negative results are clamped to None (counter reset)."""
        if self.last_snapshot is None:
            return {}
        t = self.last_snapshot.totals
        out: dict[str, float | None] = {}
        for name in TOTAL_COUNTERS:
            current = getattr(t, name)
            base = self.baseline_totals.get(name)
            if current is None:
                out[name] = None
            elif base is None:
                # unreachable in practice (A-06 baselines every counter at its
                # first valid sight); defensive: unknown, never the whole value
                out[name] = None
            else:
                delta = float(current) - base
                out[name] = delta if delta >= 0 else None
        return out

    def uptime_s(self, *, mono: float | None = None) -> float | None:
        if self.session_started_mono is None:
            return None
        mono = time.monotonic() if mono is None else mono
        return mono - self.session_started_mono

    def stale_seconds(self, *, mono: float | None = None) -> float | None:
        """Seconds since the last successful fetch (None: never succeeded)."""
        if self.last_success_mono is None:
            return None
        mono = time.monotonic() if mono is None else mono
        return mono - self.last_success_mono


class SessionStore:
    """One :class:`ServerSession` per configured server, created on demand."""

    def __init__(
        self,
        history_capacity: int = 300,
        scale_defaults: dict[str, float] | None = None,
        request_capacity: int = REQUEST_HISTORY_CAPACITY,
    ):
        self.history_capacity = history_capacity
        self.request_capacity = request_capacity
        self.scale_defaults: dict[str, float] = dict(scale_defaults or {})
        self._sessions: dict[str, ServerSession] = {}

    def get(self, server: str) -> ServerSession:
        session = self._sessions.get(server)
        if session is None:
            session = ServerSession(
                server,
                history_capacity=self.history_capacity,
                scale_defaults=dict(self.scale_defaults),
                request_capacity=self.request_capacity,
            )
            self._sessions[server] = session
        return session

    def remove(self, server: str) -> ServerSession | None:
        """Drop a server's session (server deleted, or its endpoint changed).

        Returns the removed session, or None when it was not tracked. Other
        servers' sessions — and therefore their histories — are untouched.
        """
        return self._sessions.pop(server, None)

    def __contains__(self, server: str) -> bool:
        return server in self._sessions