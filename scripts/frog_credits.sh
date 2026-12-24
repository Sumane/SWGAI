#!/bin/bash
# frog_credits.sh - the ui_step recipe for the Character Builder frog terminal
# (Coronet, outside the west door; terminal at (-136.4,-4730.2), blue frog shape).
# Recorded 2026-12-24 16:42-16:44 (Claude 026 order: Credits ONCE, nothing else).
#
# PREREQS (the recipe is view-dependent, check before running):
#   - stand at (-139,-4729), facing ESE; the frog terminal must be in frame.
#     Re-aim with tools/ui_step.py shot + hold:num4/num6 until it is, then fix
#     the double: coordinates below to what the shot shows.
#   - nothing else running (go.py / find_entrance) - ui_step refuses during them.
#   - NEVER run this twice in one session without reading the inventory: the
#     receipt is +50000 credits and a second run is a second receipt.
#
# VERIFIED PIXELS (1280x720 pictures, Coronet west-door plaza, 2026-12-24):
#   frog terminal centre           ~772,420   (double-click = Use)
#   Character Builder window:
#     "Character Options" row     ~63,402     (top level: Jump to Lightspeed /
#     OK button                   ~232,658      Character Options / Items)
#     "Credits" row               ~60,482     (between "Learn Languages" and
#     Cancel button               ~80,658      "Apply ALL DoTs"; the rows BELOW
#                                              Credits are poison/blend/disease/
#                                              fire DoTs - never select them)
#   inventory HUD icon (3rd)      ~1160,709   (toggle: opens / closes)
#
# READ THE SELECTION BEFORE EVERY OK (Claude 026): zoom the list and confirm the
# highlight bar sits on the row you mean. On 24 Dec the first click at y=490
# landed on "Apply ALL DoTs"; Credits is one row up at y=482.
#
# After the last OK the window does NOT close by itself: close it with Cancel.
# Never click OK again while Credits is still selected.
set -eu
PY=~/venvs/jedai/bin/python
U="$HOME/dev/SWGAI/tools/ui_step.py"

$PY "$U" run "double:772,420" "wait:1.5"          # frog -> Character Builder
$PY "$U" run "click:63,402"  "wait:0.8"           # Character Options
$PY "$U" run "click:232,658" "wait:1.0"           # OK  (verify row first!)
$PY "$U" run "click:60,482"  "wait:0.8"           # Credits (verify row first!)
$PY "$U" run "click:232,658" "wait:1.5"           # OK  (verify row first!)
# expect chat: "You have received 50.000 Credits" and cash +50000
$PY "$U" run "click:80,658"  "wait:0.8"           # Cancel (window stays open)
# money picture (optional): $PY "$U" run "click:1160,709" "wait:1.2"
#   inventory shows Cash; toggle the same icon to close.
echo "recipe done - read the screenshots in data/live/ui_step/ before believing it"