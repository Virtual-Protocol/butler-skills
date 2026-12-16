# Changelog

A template takes its skill's version (`paradex-put-delivery@<paradex-trade version>`).

## paradex-trade 0.1.0

- **From derive-xyz's `derive-put-delivery@0.1.0`**, for Paradex: names like
  `ETH-USD-25DEC26-1350-P`, the settlement read by instrument. Replaces options-trading's
  `options-put-delivery` with `VENUE: paradex`.
- **Never buys twice.** Before buying the asset on assignment it reads the duty list, and
  leaves the buy to another enabled duty whose recipe is `options-put-delivery` or
  `paradex-put-delivery` naming the same option, saying so. An unreadable list buys nothing
  that run.
- **Its notes are in `duty.py`** (`WORDS`, en, ko and zh) and `LANGUAGE` picks one at filing; the
  recipe has no `notes`. The settlement's outcome is sent as a note with its own lock-screen
  line ("ETH-USD-30OCT26-2450-P assigned: approve the ETH buy"), then a short closing note: a
  finished duty's push is always Butler's own "done" line.
- **`REPORTS_POSITIONS`**, filed as `[INSTRUMENT]`, keeps the portfolio sync's expiry notices off
  the put this duty reports on.
