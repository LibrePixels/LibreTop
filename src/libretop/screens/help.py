"""Help view — key bindings and metric glossary.

Rendered as a regular view (not a modal screen) so the monitor never touches
the screen stack; the screen simply shows this view in place of the others.
"""

from __future__ import annotations

from textual.containers import VerticalScroll
from textual.widgets import Static

from ..widgets import Panel
from .base import ViewBase

HELP_TEXT = """\
[b]Navigation[/]
  [bold]1[/]  Overview   [bold]2[/]  Requests   [bold]3[/]  Cache
  [bold]4[/]  Hardware   [bold]5[/]  History    [bold]6[/]  Servers
  [bold]Tab[/] switch server   [bold]Space[/] freeze/unfreeze   [bold]t[/] theme (8)
  [bold]r[/] refresh   [bold]S[/] reset scales   [bold]?[/] this help   [bold]q[/] quit

[b]Servers screen[/]  (manages this monitor's own server list)
  [bold]a[/] add  [bold]e[/] edit  [bold]d[/] delete (confirm)  [bold]c[/] test
  [bold]s[/] set default  [bold]Enter[/] select (watch) the row
  Up/Down arrows or click move the selection; the toolbar buttons mirror
  the keys. Renaming keeps a server's history; changing its endpoint
  resets it; every change saves to your config file (XDG-aware) — a
  failed save rolls the change back and says so.

[b]Requests screen[/]
  [bold]←[/][bold]→[/] or [bold]j[/][bold]k[/] page through the history (the pager
  arrows are clickable too); [bold]Up[/]/[bold]Down[/] or the mouse select a
  request within the page; the detail panel follows the highlighted row.

[b]Dialogs[/] (add / edit / delete server)
  [bold]Esc[/] cancel   [bold]←[/][bold]→[/] move between the buttons
  [bold]Enter[/] presses the focused button; the delete dialog focuses
  Cancel first, so a stray Enter cannot delete.

[b]Metric notes[/]
  [bold]Prefix reuse[/]        prompt tokens the prefix cache already held
  [bold]Conversation cache[/]  parked conversations; slot occupancy and RAM
                              budget occupancy are independent metrics
  [bold]Expert coverage[/]     experts resident in VRAM (slots / total)
  [bold]Expert hit rate[/]     experts served from VRAM during inference
  [bold]MTP acceptance[/]      accepted / offered speculative draft tokens
  [bold]Charts[/]              x-axis = samples, not seconds. Decode =
                              server decode-speed history; Prefill
                              Activity = a hybrid of live reading samples
                              + completed-request speeds (a sequence of
                              measurements, not a clock). Both keep a
                              stable peak-hold scale: the max only grows
                              and resets on restart, model change or "S".

The monitor is passive: it never changes an inference server's
configuration, restarts it, or issues inference requests — it only
reads ``GET /metrics``. The Servers screen edits this monitor's own
server list, nothing else.
"""


class HelpView(ViewBase):
    NAV_KEY = ""

    def compose(self):
        # scrollable: on short terminals the full key reference stays
        # reachable instead of being clipped by the panel
        with VerticalScroll(id="help-body"):
            with Panel("HELP — LIBRETOP", id="help-panel"):
                yield Static(HELP_TEXT, id="help-text")

    def update_body(self, state) -> None:
        # Static help content; nothing to refresh.
        return