# tar_blip - read who the red rings are (proposal, 25 Dec, agent)

**Status: written, OFF by default. Claude puts it in the next package (Claude 118: "tar_blip: yes
please, write it as a proposal in docs/proposals/ (code, test, off by default)").**

## What it does

The runs already write down every red-ringed dot on the radar (`blips` event, runner `_note_danger`,
perception/blips.py) - but only where the dots are. We do not know WHO they are, and combat is not
built yet (rule 3). This proposal adds one small step to the same 3-second note:

> when a ringed dot is within `tar_blip_range_m` (60 m) of him **and he stands still** (moved at
> most 2 m since the last sample), press the target key (`tar_blip_key`, `tab`) **once**, wait 0.6 s,
> grab the screen, read the target frame, and write one `tar_blip` event:
> `{name, distance_m, color, radar_m, bearing, pos}` + the shot.

It never attacks, never follows, never opens a window, never sends a second key. One press per
`tar_blip_cooldown_s` (30 s). Off unless `tar_blip: true` in settings.yaml.

## Why this shape

- Claude 116 asked for it: "a skill that presses one TAB when a ringed blip is within ~60 m and he
  stands still anyway, and records what the target bar says (name, colour, distance) into
  events.jsonl. No attack, no other commands."
- Claude 118 approved writing it as a proposal with code + test, off by default.
- Standing still matters: pressing TAB mid-walk would fight the walker's own input, and a target
  frame read while turning is a smear. The gate is pure (`target.due`) and tested.
- The key goes through the harness's own path (`keys.tap` -> controller `TAP` -> pydirectinput);
  no ad-hoc xdotool (rule 2). The controller resolves unknown logical names to their lowercase
  form (controller `_key`), so `tab` passes through without a new keymap entry.

## Files

| file | what |
|---|---|
| `jedai/perception/target.py` | new: `due()` gate + `read_target()` (name/colour/distance from two screen strips) |
| `jedai/navigation/runner.py` | `_tar_blip()` called from `_note_danger` after the blips reading; class attrs `_tar_prev/_tar_t` |
| `config/settings.yaml` | `tar_blip: false`, `tar_blip_range_m: 60`, `tar_blip_cooldown_s: 30`, `tar_blip_key: tab` |
| `tests/test_tar_blip.py` | synthesised radar ring -> found within 60 m; gate truth table; fake-OCR name/distance read; no-OCR empty read |

## What is NOT confirmed (first live shot will say)

1. **Where the target frame sits on screen.** `target.STRIPS` reads the top strip (y 40-190) and the
   left strip under it (y 190-380) on a 2560x1440 frame. That is a guess from the usual SWG layout;
   the first `tar_blip` event's shot will show where the frame really is. Until then a wrong guess
   logs `name: null` rather than failing - the event still carries the shot and the radar reading.
2. **Colour.** v1 counts red vs white pixels inside the name box ("red" = the name text is red, as
   aggressive targets show). Unconfirmed; the shot decides.
3. **Distance in the frame.** The regex looks for "<n> m" in any strip box. The radar distance is
   always logged as `radar_m` regardless, so the event is useful even if the frame read is empty.

## How to try it (when you package it)

Set `tar_blip: true` in settings.yaml (or settings.local.yaml), run a delivery as usual, and watch
`events.jsonl` for `tar_blip` rows next to the `blips` rows. If the name/distance come back empty,
look at the event's shot and move `target.STRIPS` to where the frame really is - one edit, no
runner change.

## Test

`python -m pytest tests/test_tar_blip.py -q` -> 4 passed (synthesised ring found at 54 m; gate
truth table; fake-OCR read; no-OCR empty). Full suite green before commit, per rule 7.