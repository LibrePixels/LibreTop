# LibreTop

*Open-source terminal monitor for local AI inference.*

A compact, read-only terminal UI for **Strata** and compatible **XeStrata**
local inference servers. Built with [Textual](https://textual.textualize.io/),
styled after [btop](https://github.com/aristocratos/btop) with eight dark color
themes (Catppuccin Mocha default — see [Themes](#themes)).

The monitor never changes server configuration, never restarts the server and
never issues inference requests — it only reads `GET /metrics`. It is an
independent read-only tool, not an official part of Strata or XeStrata.

<img src="docs/screenshots/01-overview.png" alt="LibreTop Overview screen — decode and prefill charts, hardware gauges, active context, conversation and expert cache panels, and the recent-requests table" width="100%">

## Features

- **Overview** (primary screen, designed for 102×50): a Decode time chart and
  a hybrid **Prefill Activity** chart (see below), hardware gauges, active
  context, conversation cache, expert cache and a recent-requests table — all
  visible at once, no scrolling.
- **Requests**: full request history — up to **500 records**, seeded from the
  server's complete history (`?requests=all`) on first connect, server switch,
  restart and recovery, then extended by each poll. **Paginated**: every page
  holds exactly the rows that fit the screen (no scrolling, no scrollbar),
  with row selection and a detail panel (prefill, decode, prefix reuse,
  expert hit rate, MTP acceptance, timing).
- **Cache**: conversation cache (slots and RAM budget shown as two
  *independent* metrics), expert cache (coverage vs. hit rate kept separate),
  prefix reuse and disk cache.
- **Hardware**: larger historical charts (GPU util, VRAM, temperature, power,
  CPU, RAM, disk, decode speed) from the server telemetry.
- **History**: two clearly separated sections — **Monitor session** (the work
  done *while this monitor ran*: server totals minus the session baseline,
  plus local speed samples; in-memory only) and **Server totals** (the
  cumulative server counters — since the server's start for Strata; XeStrata
  persists them across restarts, see [Limitations](#limitations-v1) — with
  derived MTP acceptance and speed averages). A detected restart rebases the
  baseline, so the two are never mixed.
- **Servers**: manage this monitor's *own* server list — add, edit, delete
  (with confirmation), test connection, set default. Changes save to the
  config file atomically; a failed save rolls the change back and says so.
- Multiple servers configurable in TOML; switching with `Tab` never mixes
  histories or statistics between servers.
- Restart-aware: engine generation changes and counter resets rebase the
  session so statistics from different server instances are never merged —
  restart detection depends on what the server exposes (see
  [Limitations](#limitations-v1)).
- Adaptive layout: shrinks gracefully on smaller terminals, shows a readable
  message on extremely small ones.
- Mouse support: nav tabs, the Requests pager arrows, server rows and dialog
  buttons are clickable — keyboard and mouse drive the same actions.

## Screenshots

The screenshots below capture real operation against a live server running on
an **Intel Arc Pro B70**, rendered in the default **Catppuccin Mocha** theme.
The Overview screen is shown at the top of this page; click any image in the
gallery for its full resolution.

<table>
  <tr>
    <td width="50%" align="center">
      <a href="docs/screenshots/02-requests.png"><img src="docs/screenshots/02-requests.png" alt="Requests screen — paginated request history with a per-request detail panel" width="100%"></a><br>
      <b>Requests</b> — paginated history &amp; detail panel
    </td>
    <td width="50%" align="center">
      <a href="docs/screenshots/03-cache.png"><img src="docs/screenshots/03-cache.png" alt="Cache screen — conversation cache, expert cache, prefix reuse and disk cache" width="100%"></a><br>
      <b>Cache</b> — conversation, expert &amp; prefix caches
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="docs/screenshots/04-hardware.png"><img src="docs/screenshots/04-hardware.png" alt="Hardware screen — historical GPU, VRAM, temperature, power, CPU, RAM and disk charts" width="100%"></a><br>
      <b>Hardware</b> — historical telemetry charts
    </td>
    <td width="50%" align="center">
      <a href="docs/screenshots/05-history.png"><img src="docs/screenshots/05-history.png" alt="History screen — monitor session versus server totals with derived statistics" width="100%"></a><br>
      <b>History</b> — monitor session vs. server totals
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="docs/screenshots/06-servers.png"><img src="docs/screenshots/06-servers.png" alt="Servers screen — manage this monitor's own server list" width="100%"></a><br>
      <b>Servers</b> — manage the server list
    </td>
    <td width="50%"></td>
  </tr>
</table>

## Installation

Requires Python 3.11+ and a virtual environment (no system packages are
touched):

```bash
git clone https://github.com/LibrePixels/LibreTop.git
cd LibreTop
python3 -m venv .venv
.venv/bin/pip install .
```

## Running

```bash
./start-libretop.sh
```

or equivalently:

```bash
.venv/bin/libretop
# or
.venv/bin/python -m libretop
```

The script works from any working directory.

## Configuration

Start from the bundled template — `cp config.example.toml config.toml` — or
simply run the monitor and manage servers from the **Servers** screen; the
app creates and saves the file for you. `config.toml` is searched in
`$LIBRETOP_CONFIG`, the current directory, the project directory, then
`~/.config/libretop/config.toml`:

```toml
[monitor]
refresh_interval = 1.0        # seconds between polls (min 0.2)
theme = "catppuccin-mocha"    # any of the 8 themes below
default_server = "strata"
history_samples = 300         # ring buffer capacity per server
request_timeout = 2.0         # HTTP timeout in seconds

[servers.strata]
name = "Strata"
url = "http://127.0.0.1:8081"

[servers.xestrata]
name = "XeStrata"
url = "http://127.0.0.1:8082"
```

Add as many `[servers.*]` entries as you like — no code changes needed.
Servers can equally be managed from the **Servers** screen (`6`): every change
is saved atomically to the file the configuration was loaded from (or the XDG
path when none was found), and a failed save rolls the change back — the app
state never gets ahead of the file. A server that is down simply shows
`OFFLINE` and reconnects automatically.

## Themes

`theme` in `config.toml` selects the starting theme; `t` cycles through all
eight. Every theme is a complete dark palette with the semantic colours
(metrics, headings, borders, status) mapped consistently, keeping the
success / warning / error colour meaning:

| Theme | `theme =` value |
|-------|-----------------|
| Catppuccin Mocha (default) | `"catppuccin-mocha"` |
| Catppuccin Macchiato | `"catppuccin-macchiato"` |
| Dracula | `"dracula"` |
| Tokyo Night | `"tokyo-night"` |
| Nord | `"nord"` |
| Gruvbox Dark | `"gruvbox-dark"` |
| One Dark | `"one-dark"` |
| GitHub Dark | `"github-dark"` |

Palette sources & licenses — all MIT: Catppuccin; Dracula (© Dracula Theme
authors); Tokyo Night (© Folke Lemaitre); Nord (© 2016-present Sven Greb /
Nord AS); Gruvbox (MIT/X11, © Pavel Pankratov); One Dark (© GitHub — Atom);
GitHub Dark (© GitHub — Primer color system). Only colour values are used —
no code is taken from any of these projects; the full attributions live in
`themes.py`.

Readability: every theme is validated by WCAG contrast tests — body,
secondary and heading text plus the selected row reach ≥ 4.5:1 on each
background they render on, and status/chart colours ≥ 3.0:1. (Nord's
official Aurora red is deliberately muted: 2.46:1 on the toolbar's Delete
chip, which carries a text label — in this monitor colour is never the only
signal.)

## Keys

| Key | Action |
|-----|--------|
| `1` | Overview |
| `2` | Requests |
| `3` | Cache |
| `4` | Hardware |
| `5` | History |
| `6` | Servers |
| `Tab` | Switch server |
| `Space` | Freeze / unfreeze the display (the server is unaffected) |
| `t` | Cycle color theme (8 dark themes — see [Themes](#themes)) |
| `r` | Refresh now |
| `S` | Reset the chart scales (peak-hold maxima) |
| `?` | Help |
| `Esc` | Close help |
| `q` | Quit |

### Requests screen

| Key | Action |
|-----|--------|
| `←` / `→` or `j` / `k` | Page toward the newer / older requests |
| `↑` / `↓` | Select a request within the page |
| mouse | Click a row to select it; click the pager arrows to page |

The pager line under the table shows the visible range, the page, and the
arrow buttons (dimmed and inert at the ends of the history). The detail panel
follows the highlighted row.

### Servers screen (keys active while this screen is shown)

| Key | Action |
|-----|--------|
| `a` | Add server |
| `e` | Edit server |
| `d` | Delete server (confirmation dialog) |
| `c` | Test connection |
| `s` | Set default server |
| `Enter` | Select (watch) the highlighted server |
| `↑` / `↓` or click | Move the selection |

### Dialogs (add / edit / delete)

`Esc` cancels, `←` / `→` move between the buttons, `Enter` presses the focused
button. The delete dialog focuses **Cancel** first, so a stray `Enter` cannot
delete a server.

### Stable chart scales

The decode and prefill charts use a **stable peak-hold scale** so the axis does
not jump as the data maximum moves. The maximum starts at a configured value
(`decode_scale_max = 200`, `prefill_scale_max = 3000` in `config.toml`), only
grows — to a readable value — when the data exceeds it, and is never lowered by
idle gaps or a performance drop. It resets on a server restart, a model change,
or manually with `S`. Scale state is kept per server and per metric, and the
same metric uses the same scale on every screen.

### Prefill Activity — a hybrid graph

The overview's **PREFILL** panel shows a *hybrid* graph, different from the
Decode chart. Strata's server-side prefill telemetry
(`history.prefill_tok_s_mean`) is a ~1 Hz instantaneous gauge: a prefill that
finishes between two samples — very common with high prefix reuse, where most
of the prompt is already cached — is recorded as `0.0` or `null`, so short
prefills are invisible or leave gaps in that time series.

The hybrid graph therefore shows the **sequence of real prefill measurements**
the monitor observed, from two sources:

* **Live samples** — while the server is in the *reading* phase a valid
  `prefill_tok_s_mean` gauge reading is recorded (the chart scrolls, newest
  sample at the right, like Decode). Unavailable readings are dropped, never
  zeroed, and the same server instant is never recorded twice.
* **Completed-request backfill** — when a request finishes whose prefill the
  live sampling missed, its *measured* speed (`prompt_read / prompt_ms`, the
  same quantity the Recent Requests table shows) is appended as one sample.
  A request whose prefill was already captured live is not added again, and a
  request without a usable measurement adds nothing.

Consequences worth knowing:

* The **x-axis is a sequence of measurements** — not a continuous clock, and
  not purely a sequence of completed requests either. Equal horizontal gaps
  mean equal *samples*, not equal *seconds*.
* During **Generating** and **Idle** the graph does **not** scroll and gains no
  placeholder samples; its history stays visible and stable. The value above
  it shows the last measured speed, labelled *last* (during Reading it shows
  the live gauge speed).
* The last **60** valid samples are kept per server in a local ring buffer,
  reset on a server restart or model change, and preserved across theme,
  size and screen changes and connection outages.
* The server's original time-series prefill telemetry is untouched; the Decode
  chart is unchanged and still shows the decode-speed time history.

## Compatibility

Practically verified against real servers: **Strata 0.1.84** and
**XeStrata xe0.2.23-3** (both engines' `/metrics` APIs, including the
differences documented below). The monitor follows the read-only
`GET /metrics` contract of both; other or future server versions are not
guaranteed — the defensive parser renders anything it cannot recognize as
`—` rather than breaking, but only the versions above have been tested.

## Supported metrics

Parsed defensively from the Strata / XeStrata `/metrics` JSON (verified
against both servers' source). Missing fields, `null` values or wrong types
render as `—`.

- **Engine**: model, max context, version, KV quantization, MTP/lookup
  speculation config, expert cache geometry, VRAM free.
- **Live state**: idle / reading / generating / unloaded, prompt tokens,
  prompt read progress, generated tokens, elapsed time, current and mean
  decode speed, prefill speed, prefix-cache reuse of the running request.
- **Requests**: time, finish reason, engine generation, prompt/output token
  counts, prefix reuse, TTFT, prefill/decode timings and speed, expert-cache
  hit rate, PCIe share, MTP drafts offered/accepted, blob counts.
- **Conversation cache**: RAM budget vs. parked bytes (independent of slot
  occupancy), slots, parks, restores, evictions, refused stores, last event,
  disk cache stats.
- **Hardware**: GPU utilization/memory/temperature/power (+ limit), PCIe
  generation/width (/rx/tx where available), CPU, RAM, disk I/O, decode speed
  — plus 60-sample server history per series.

### Metric semantics worth knowing

- **Prefix reuse** — prompt tokens the prefix cache already held for a
  request (`requests[].reused / prompt_total`).
- **TTFT** — normalized across engines: Strata sends
  `requests[].first_engine_token_s` (seconds), XeStrata sends
  `requests[].ttft_ms` (milliseconds); both render as seconds, and a server
  providing neither shows `—` (never a fabricated 0).
- **Request identity** — Strata's request records carry an explicit id, which
  always wins. XeStrata's records carry none; the monitor derives a
  deterministic stand-in from the record's exact start clock (`time`, full
  precision — never rounded) plus a hash of its other fields, stable across
  the standard and `?requests=all` fetches and never colliding with an
  explicit server id. Limitation: two records with an identical `time` and
  identical values for every other field are genuinely indistinguishable and
  are kept once; a record with no usable `time` stays id-less and is only
  accepted during the baseline observation.
- **Conversation cache reuse** — share of prompt tokens the conversation cache
  gave back across requests. Different from prefix reuse.
- **Expert coverage** — experts resident in VRAM (`expert_slots / experts`).
- **Expert hit rate** — experts actually served from VRAM during inference
  (`requests[].hit_rate`). Different from coverage.
- **MTP acceptance** — accepted / offered speculative draft tokens.
- Chart x-axes are **samples**, not seconds. The Decode chart uses the server's
  history (sampled ~1 s while active, backing off when idle). The **Prefill
  Activity** chart uses the monitor's hybrid buffer, so its axis is the
  *sequence of real prefill measurements* (live reading samples plus
  completed-request backfills) — neither a continuous clock nor purely a
  sequence of completed requests (see *Prefill Activity* above).
- Charts are filled areas: `0.0` draws a flat baseline (zero activity) while
  `null` samples leave a visible gap (unavailable) — the curve is never drawn
  across missing data and values are never interpolated or fabricated. The
  hybrid Prefill buffer stores only valid measurements, so it holds no gaps.
- When idle, **Active Context** shows the last completed request's context
  size, labelled *Last request* — a historical size, not a verified current
  KV-cache residency.
- The Recent Requests table adds Prefill tok/s and Expert hit-rate columns on
  wide terminals and drops optional columns automatically when narrow.

### Visual language & colour semantics

Three distinct glyphs keep the at-a-glance reading unambiguous:

- **Filled braille charts** — how a value evolved over time (history).
- **Thin centred bars (`━`)** — current capacity / performance usage. The bar
  uses the heavy horizontal (`━`, U+2501) for both the filled and the empty
  part, so they share the same thickness and sit on the mid-line of the row —
  a slim continuous bar centred against the surrounding text. The filled part
  takes the metric's colour, the empty track is Surface1; an unavailable value
  renders as a light dashed `┄` track.
- **Coloured squares (`■ □`)** — occupancy of discrete slots (conversation
  cache).

Colour is assigned per metric in one central place (`themes.py` →
`SEMANTIC_COLORS`), so the same semantic mapping holds across all eight
themes — every theme supplies its own shade for each semantic variable (the
two Catppuccin themes use their official shades):
decode **green**, prefill **blue**, GPU util **mauve**, VRAM **blue**, RAM
**teal**, power **peach**, active context **blue**, conversation cache
**mauve**, expert cache **teal**. Multi-metric panels and neutral headings use
**lavender**; borders and empty bars use **Surface1**; the background is
**Base**.

**Yellow and red are reserved for genuine caution/error states** (offline,
stale data, a request that errored or was truncated). High resource utilisation
is *not* a warning — busy GPU, near-full VRAM, parked conversations and high
expert coverage are all normal, desirable operation and keep their metric's
colour. The numeric value is always shown, so colour is never the only signal.

## Limitations (v1)

- In-memory history only; no SQLite persistence (the architecture allows
  adding it later — see `history.py`).
- No vision-encoder metrics screen (the server does not expose separate
  vision encoder statistics).
- PCIe rx/tx rates depend on what the server platform reports (often
  unavailable on Intel GPUs) and render as `—`.
- XeStrata is parsed with the same defensive Strata schema and shares the
  monitor's request history (see *Request identity* above); what XeStrata
  does not provide — expert-cache coverage (no total-expert count), disk
  cache, engine generation, an explicit drafting mechanism — renders as `—`
  rather than being guessed. A genuinely different API degrades to `—`
  values rather than breaking the monitor.
- XeStrata restart detection is limited: it exposes no engine generation and
  persists its cumulative totals across server restarts, so a full server
  restart cannot be detected as a rebase the way Strata's generation change
  can. Request records from before and after such a restart stay in the
  history (chronologically consistent, duplicate-free); Strata's restart
  detection is unaffected.
- The Cache screen's prefix-reuse request counters cover the server's
  *retained request window* while its token counters cover the cumulative
  server totals; when the two scopes differ the row labels say so
  (`… (history)` / `… (totals)`) instead of mixing them silently.
- A standard poll carries the server's newest 12 requests. When more requests
  finish between two polls than that, the monitor detects the gap (the
  server's cumulative `totals.requests` counter runs ahead of what was
  observed) and refills with a one-shot full-history fetch. Requests the
  server itself dropped (> 500 finishing between two polls) can never be
  recovered; a server that does not expose the cumulative counter simply
  never triggers a gap refill.
- The full-history parameter (`?requests=all`) is a Strata extension: a
  server that ignores it is detected and keeps the standard answer; the
  monitor never hammers a server that cannot serve it.

## Testing

```bash
.venv/bin/python -m pytest
```

The test suite covers metric parsing (including missing/invalid values and
unit conversions), derived statistics, restart/counter-reset handling,
connection loss and recovery, server switching, history bounds and merging,
freezing, XeStrata compatibility, and headless Textual layout checks at
102×50, 80×35 and 120×60. Fixtures are anonymized JSON samples captured from
real Strata and XeStrata servers — no running server is required.

## License

MIT — see [LICENSE](LICENSE). Copyright (c) 2026 Jiří Drahorád.

The monitor is an independent client: it talks to Strata / XeStrata only
through their read-only `GET /metrics` HTTP API and embeds no code from
either project. The bundled color palettes (Catppuccin, Dracula, Tokyo
Night, Nord, Gruvbox, One Dark, GitHub Dark) are MIT-licensed and only used
as colour values — their copyright notices are preserved in `themes.py`
and the [Themes](#themes) section above. No support or maintenance
obligation is attached — the software is provided as-is, with no commitment
to regular updates or active user support. Expected future maintenance is
limited mainly to Strata/XeStrata compatibility problems and genuine bugs.