# AGENTS.md — LibreTop

Guidance for AI agents (and humans) working on this codebase. It reflects the
actual implementation and the rules learned during the stabilization audits
(A-01…A-14) and the XeStrata compatibility work (B-01…B-05). Keep changes
consistent with it.

## 1. What this is

**LibreTop** is a compact, read-only terminal monitor (TUI) for **Strata** and
compatible **XeStrata** local AI inference servers. It visualises one server at
a time: decode/prefill charts, hardware, conversation/expert/prefix/disk cache,
request history, monitor session vs. server totals.

- Python distribution/package/command: `libretop` (source package
  `src/libretop/`). The TUI class is still named `StrataMonitor` (historical —
  kept; renaming it is refactoring, not renaming).
- "Strata" and "XeStrata" always refer to the *inference engines being
  monitored* — never rename those, including in test server keys and fixture
  file names (`strata_metrics.json`, `xestrata_metrics*.json`).
- Version lives in `pyproject.toml` and `src/libretop/__init__.py` — keep both
  in sync.

## 2. Hard rules (non-negotiable)

1. **Read-only by design.** The only server communication is `GET /metrics`
   (optionally `GET /metrics?requests=all`). Never issue inference requests,
   never change server configuration, never restart a server. The monitor may
   only manage *its own* `config.toml`.
2. **No new runtime dependencies.** Runtime deps are exactly `textual` and
   `httpx`. Dev extras: `pytest`, `pytest-asyncio`.
3. **Missing ≠ zero.** A field the server does not provide is `None` and
   renders as `—`. A real `0.0` is a value and must be stored/rendered as
   such. Never fabricate, interpolate, or zero-fill. Every ratio goes through
   `derived.safe_div` (guards `None` and zero denominators).
4. **Bounded memory.** All histories are bounded (500 request records, ring
   buffers sized from config). Never introduce unbounded growth (no id sets
   that outlive the buffers they mirror).
5. **Privacy.** Test fixtures must remain anonymized (model/GPU/CPU names
   genericized) — they are captured from real servers and are never published.
   Presentation screenshots (the README gallery) must never expose sensitive
   data, private addresses, credentials or personal information; real model
   names, GPU types, operational metrics and localhost addresses are allowed
   there when the project owner has explicitly approved the capture (the
   v1.0.0 screenshots — Intel Arc Pro B70, Catppuccin Mocha — are approved).
   The user's `config.toml` is gitignored; never commit it, never move it, and
   never modify it as part of a task.
6. **No git operations without explicit approval** (init/commit/tag/push).
7. **Fix style.** Prefer minimal, targeted fixes. No refactoring, no new
   features, no layout/theme changes unless the task explicitly asks. Preserve
   every existing test and never weaken an expectation to make code pass.
   For each bug: first a reproduction that demonstrably fails on the original
   code, then the fix, then the regression test.

## 3. Commands

```bash
# install (dev extras for tests)
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'        # or `pip install .` for users

# run
./start-libretop.sh                      # or .venv/bin/libretop
.venv/bin/python -m libretop

# tests / static checks (all must pass; 621 tests as of v1.0.0)
.venv/bin/python -m pytest
.venv/bin/python -m pytest tests/test_app.py -k <name>   # single test
.venv/bin/python -m pyflakes src/ tests/
.venv/bin/python -m compileall src/ tests/
```

A passive `GET /metrics` against a locally running server is allowed for
compatibility checks. Never send anything else to a server.

## 4. Source layout

```
src/libretop/
  app.py        StrataMonitor App: poll loop, server/session bookkeeping,
                full-fetch scheduling, stale-result guard, atomic config
                commits, theme registration, app CSS
  client.py     HttpxMetricsFetcher, FetchResult; payload compatibility gate
                (is_metrics_payload / METRICS_ROOT_TYPES); 10 MiB response cap
  config.py     TOML config: search order ($LIBRETOP_CONFIG → cwd → project
                root → XDG ~/.config/libretop/), URL validation, atomic save
  models.py     defensive normalization of /metrics JSON; RequestRecord with
                synthetic identity; ttft_ms parsing
  derived.py    pure derived statistics + formatters (no I/O, no Textual)
  history.py    ServerSession/SessionStore: bounded histories, merge/dedup,
                gap detection, restart/rebase, cache rings, session totals,
                prefill backfill
  state.py      MonitorState — the single object screens read
  themes.py     8 palettes + SEMANTIC_COLORS (single source of UI colours)
                + palette attributions
  widgets.py    BrailleChart, GaugeBar, KvRow, SlotStrip, Panel
  screens/      base.py (MonitorScreen, nav, header, ViewBase) + one module
                per screen: overview, requests, cache, hardware, history,
                servers, help
tests/          621 tests; tests/fixtures/ holds anonymized real captures
```

## 5. Engine differences (Strata vs. XeStrata)

Verified against both servers' source. The monitor never guesses what an
engine does not provide — it renders `—`.

- **Request ids**: Strata records carry an explicit `id`; XeStrata records
  carry **none** (they are keyed by their exact start clock `time`).
- **TTFT**: Strata `first_engine_token_s` (seconds); XeStrata `ttft_ms`
  (milliseconds). Normalize via `derived.request_ttft_s`.
- **Engine generation**: Strata exposes `engine.gen` / `requests[].gen`;
  XeStrata exposes neither.
- **XeStrata lacks**: total expert count (→ expert coverage `—`), disk-cache
  fields, a declared `drafting` mechanism, `live.reused`. It additionally
  persists its cumulative totals across server restarts, so a full server
  restart is not detectable as a rebase (documented limitation).
- **Conversation cache scopes**: `conversation_cache.requests` /
  `requests_reused` count the *retained request window* (`len(hist)`), while
  `reused_tokens` / `prompt_tokens` mirror the *cumulative totals* (same
  `conversation_cache_view` in both engines). The Cache screen labels the
  scopes (`… (history)` / `… (totals)`) whenever they differ.
- **Full history**: `?requests=all` is supported by both; a server that
  ignores it is detected (it keeps more than it sent) and never asked again
  until its endpoint changes.

## 6. Request identity & normalization (models.py)

- Explicit server id always wins.
- An id-less record with a usable `time` gets a **synthetic id**:
  `t:<repr(time)>:<sha1-16 of all other fields>` — the exact full-precision
  start clock (never rounded) plus an attribute hash. Deterministic and
  stable across standard/full fetches (records are immutable), no randomness,
  no response index, own namespace that explicit ids cannot collide with.
- **Limitation (documented, do not "fix")**: two records with identical `time`
  *and* identical values for every other field are indistinguishable — they
  share one id and the merge keeps a single occurrence.
- No usable `time` → the record stays id-less: accepted only during the
  baseline observation, never re-added.

## 7. History rules (history.py)

- `request_records` (requests screen) and `request_history` (aligned
  `RequestSample` sequence for the four History charts) mirror each other
  exactly: same order, same 500-record bound. Per-request cache rings
  (expert hit rate, prefix reuse) are **rebuilt from the record buffer**, so
  late-landing records keep their true position everywhere.
- **Merge, don't append**: a response window is newest-first; records absent
  from the response are older than its oldest record and form the merge
  prefix; the response then follows in server order. Dedup is by id over the
  whole buffer — the bounded buffers are the only state (no growing id sets).
- Re-sent windows (full fetch after a standard poll, switch-back, outage
  recovery) can never duplicate or reorder records.
- **Gap detection (A-04)**: when `totals.requests` advanced by more than the
  records a standard poll newly recorded, `gap_detected` is set and the app
  schedules a one-shot full fetch. Never triggered by restart/rebase/model
  change, missing counters, or genuinely id-less records; never after a full
  response (that answer is the server's complete truth).
- **Restart / rebase**: engine generation change or server clock jumping
  backwards → `restart`; a cumulative counter dropping against the *last
  valid* observation → `rebase` (per-counter unless it is `requests`). Both
  clear session histories and rebase the totals baseline onto the new
  snapshot. A model change resets the stable chart scales and the per-request
  histories.
- **Baseline (A-06)**: each cumulative counter is baselined at its first
  *valid* sight; work before that sighting is never counted as Monitor
  Session work. `session_totals()` = current − baseline, clamped at 0.
- **Stale async results (A-10/B-03)**: `app._server_current(key, url,
  session)` compares the live session object identity plus the endpoint —
  a fetch that lands after a server delete/endpoint change is dropped and
  never mutates state (including the full-fetch retry budget).

## 8. Configuration (config.py)

- Search order: `$LIBRETOP_CONFIG` → `./config.toml` → project root →
  `$XDG_CONFIG_HOME/libretop/config.toml` (default `~/.config/libretop/`).
  A missing file is a clean install (empty server list), never an error; a
  file that exists but cannot be parsed raises `ConfigError` with the
  offending piece named, and the app exits with one readable stderr line.
- **Atomic saves**: write to a temp file + `os.replace`; refuse to overwrite
  an existing file that cannot be parsed. UI mutations are transactional —
  persist first, commit to live state only on success (a failed save rolls
  back and says so). Renaming a server keeps its key (history survives);
  changing its endpoint drops the session.
- `config.example.toml` is the public template; the user's `config.toml` is
  gitignored and must stay untouched by development work.

## 9. Themes & visual language

- Eight dark palettes in `themes.py`; `SEMANTIC_COLORS` is the single source
  mapping each metric/UI role to a *palette variable name* — every theme
  supplies its own shade. Screens/widgets never hard-code hex values; panel
  title colours are generated from `SEMANTIC_COLORS` (`.pt-<key>` CSS rules).
- Yellow/red are reserved for genuine caution/error (offline, stale, errored
  requests). High utilisation is never a warning colour. Colour is never the
  only signal (the numeric value is always shown).
- All themes are WCAG-contrast-tested; the one documented exception is Nord's
  Aurora red (2.46:1 on the Delete chip, which carries a text label). Keep
  that exception documented; never claim blanket WCAG compliance.
- No layout, theme or control changes as a side effect of other work.

## 10. Layout & input

- Priority size 102×50; responsive breakpoint classes (`-w-*`, `-h-*`) are
  applied by the app. Overview fits without scrolling; the Requests table is
  **paged** (a page holds exactly the rows that fit — never scrolls). Column
  tiers adapt to terminal width.
- Keyboard and mouse share one declarative source (`NAV_ITEMS` in
  `screens/base.py`): keys, footer hints and click targets cannot drift
  apart. Requests pager keys are priority bindings; selection is read from
  the rendered slice, never from table internals.
- The display can be frozen (`Space`) without affecting polling/session
  bookkeeping.

## 11. Tests & fixtures

- 621 tests, headless Textual (`run_test`) at 102×50 / 80×35 / 120×60; HTTP
  is always mocked — no test contacts a server.
- `tests/fixtures/` holds **anonymized real captures** (Strata standard,
  XeStrata standard + full). Fixtures must keep real metric structure and
  values (including the full-precision request `time` floats and the absence
  of request ids — those properties *are* the compatibility surface); only
  identifying names are genericized. Never regenerate fixtures from
  synthetic Strata data when an engine-specific one is meant.
- When adding a regression test, verify it fails on the unfixed code.

## 12. Known documentation commitments

- README states practical compatibility with **Strata 0.1.84** and
  **XeStrata xe0.2.23-3** only — never promise support for future versions.
- Restart detection depends on what the server exposes (see §5/§7) — never
  describe the monitor as unconditionally "restart-safe".
- The project is an independent read-only tool, not an official part of
  Strata or XeStrata; MIT; no obligation of regular updates or active user
  support (maintenance is limited mainly to compatibility problems and
  genuine bugs). Keep that in the README and release notes.
