"""AUTO MINING TAB: show the MINING tab while the ship is in mining or scan mode.

Display only. Nothing here sends a key, an action, or a bridge command.

Signal: 5.0 telemetry actor.state.operator_mode (ACTOR_OPERATOR_MODE_SCANNING = 6,
ACTOR_OPERATOR_MODE_MINING = 7). MINING only counts when dashmodel.mining_is_real()
accepts it (real mining ship, not NAV master mode, seated), because seat enter/exit
can briefly report MINING. SCANNING counts on any seated ship.
"""
from __future__ import annotations

import dashmodel as dm

HOLD_S = 1.5          # a mode must hold this long before the tab follows it
ACTIVE = ("MINING", "SCANNING")


def ship_mode_kind(operator, master="", ship="", locomotion=None) -> str:
    """'MINING', 'SCANNING', or '' when the ship is in neither."""
    op = dm._op_name(operator)
    loco = dm._loco_name(locomotion)
    on_foot = bool(loco) and "SEATED" not in loco and ("ON_FOOT" in loco or "EVA" in loco)
    if op == "SCANNING":
        return "" if on_foot else "SCANNING"
    if dm.mining_is_real(operator, master, ship, locomotion):
        return "MINING"
    return ""


class AutoMiningTab:
    """Debounced mining/scan -> MINING tab, then back to the tab that was showing.

    update() returns the view to show, or None to leave the normal view choice alone.
    manual() is called when the user picks a tab.
    """

    def __init__(self, hold_s: float = HOLD_S):
        self.hold_s = float(hold_s)
        self.stable = ""
        self.cand = None
        self.cand_since = 0.0
        self.manual_hold = False
        self.previous = None
        self.hold_view = None      # restored tab, kept until the user or locomotion changes it
        self.enabled_seen = None

    def manual(self):
        self.hold_view = None
        if self.stable in ACTIVE:
            self.manual_hold = True

    def locomotion_changed(self):
        self.hold_view = None

    def _commit(self, new: str, current: str, enabled: bool):
        old = self.stable
        self.stable = new
        was, now_on = old in ACTIVE, new in ACTIVE
        if now_on and (not was or old != new):
            # Entered mining/scan, or moved between mining and scan: a mode change.
            self.manual_hold = False
            if enabled:
                if current != "MINING":
                    self.previous = current
                elif not was:
                    self.previous = self.hold_view or "FLIGHT"
                self.hold_view = None
        elif was and not now_on:
            if enabled and not self.manual_hold and self.previous:
                self.hold_view = self.previous
            self.manual_hold = False
            self.previous = None

    def update(self, now: float, enabled: bool, kind: str, current: str):
        kind = kind if kind in ACTIVE else ""
        if self.enabled_seen is None:
            self.enabled_seen = enabled
        elif not self.enabled_seen and enabled:
            # Turned on while already in mining/scan: take the tab now.
            if self.stable in ACTIVE and not self.manual_hold:
                if current != "MINING":
                    self.previous = current
                elif self.previous is None:
                    self.previous = self.hold_view or "FLIGHT"
                self.hold_view = None
        elif self.enabled_seen and not enabled:
            # Turned off: give back the tab we took, unless the user chose one.
            if self.stable in ACTIVE and not self.manual_hold and self.previous and current == "MINING":
                self.hold_view = self.previous
            self.manual_hold = False
        self.enabled_seen = enabled

        if self.cand is None:
            self.cand, self.cand_since = kind, now
            if kind:
                # Started already in the mode: still require the hold.
                pass
            else:
                self.stable = ""
        if kind != self.cand:
            self.cand, self.cand_since = kind, now
        if self.cand != self.stable and now - self.cand_since >= self.hold_s:
            self._commit(self.cand, current, enabled)

        if not enabled:
            return self.hold_view
        if self.stable in ACTIVE and not self.manual_hold:
            return "MINING"
        return self.hold_view
