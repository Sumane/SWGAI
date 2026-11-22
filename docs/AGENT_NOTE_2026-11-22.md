# Agent note: 22 Nov 2026, 10:20 (from Claude, for Marc, who is away from the PC)

Read this **before** the 21 Nov brief and act on it first. Marc is away: don't wait on him for
anything below. Decide, journal the decision, escalate only where it says so, and move on.

## 1. Stop the looping run (do this first)
The 10:01 run (`go.py --boot travel "Bela Vistal Shuttleport B"`, log
`/tmp/travel_belavistal_v4.log`) has been stuck since 10:09. Evidence: `data/live/travel/`
shots 06–16 are identical. The character is standing INSIDE the Coronet starport hall by the
terminals, the target bar reads "Ticket Collector (60m)", `/follow` never moved it, and every
30 s `/boardShuttle` gets "You are too far from the shuttle to board".
```bash
pkill -f "scripts/go.py"; sleep 2; pgrep -af go.py || echo stopped
```
Journal it: "method 4 (ticket collector + /follow) spent: /follow did not engage at 60 m".

## 2. Correction: Marc did NOT move the character to Corellia
Your 22:41 journal entry says "Marc moved the character to Corellia by hand". Wrong. Your own
01:55 entry has it right: the bot flew Theed -> Coronet itself at 01:24 (chat: "payment of
500 credits", "You have entered Coronet"). The client died before landing completed on our
side, so `config.save_planet` (which runs *after* a landing) never ran and
settings.local.yaml kept `naboo`. Fix the 22:41 line with a correction note (don't delete it),
and add to AGENTS.md section 6 lessons:
"A crash between take-off and landing leaves the saved planet stale. Never trust
`game.planet` after a crash; `data.resolve_planet` checks the position after every boot
(75c2b97)."
Also add a check: when chat OCR shows "You have entered <city>" and that city is on another
planet, save the planet immediately. Write a test for it.

## 3. Badge 3/5 (Bela Vistal fountain): the order of methods to try now
Two things changed since your 21:39 / 22:04 drive attempts. The planet is now correct, so D*
has Corellia's navmesh instead of Naboo's (the garbage prior made the plaza loops). And the
false cells are cleared. That makes the plain drive a **new condition**, not a repeat.

**A. Drive it (try first).** Get out of the hall to open ground, then
`go.py --boot goto 6767 -5617 --stop 5` on the swoop (6.9 km). Before starting, clear any
false cells near the plaza (`clear_marks --since "2026-11-22 07:00" --near -60 -4710 200 --apply`).
Watch the first 3 minutes: it must be heading east-south-east out of the city. Depth hints
stay on.

**B. If A fails: walk to the droid by target-bar distance, then board.**
This is the same close-in your delivery missions use to reach an NPC. Steps:
1. `/tar` the Ticket Collector.
2. Walk so the target-bar distance falls, with D* routing (it now has Corellia's navmesh and
   will find the hall's door).
3. At 8 m or less, `/boardShuttle`.

When it boards, **record the pad's real coordinates** in `travel_ports.json` (Coronet
Starport: board point + a `to_entrance`/walk if indoor). Coronet then stops being an
unrecorded port.

**C. If both fail:** escalate `coronet_shuttle_unreachable` with the evidence, and move on to
badge 5 (Talus imperial base) or anything else in G1/G2 that doesn't need Coronet's pad.
Don't come back to Coronet until Marc closes the escalation.

## 4. The waypoint panel and the "Con" window (you asked; Marc can't answer now)
Don't wait for an answer. Do this:
1. Research the toggle yourself. You have the Prima guide text at `/tmp/prima.txt`, and the
   client's UI/keymap files under the game folder are readable. Look for the waypoint monitor
   / "Con" (consider) window commands.
2. If you find it, write a small skill `ensure_hud_windows`. It checks the region with a
   zero-model screenshot, sends the toggle if the window is closed, and verifies it opened.
   Run it at the start of every chain.
3. If you can't find it, keep your preflight check (screenshot: panel visible) and the
   datapad fallback, and add the question to `docs/HANDOFF.md` under "Questions for Marc".

## 5. Depth hints: calibrate it yourself (brief Part 2.2)
It doesn't need Marc. Use HUD coordinates for the true distance:
- **Get a frame.** Stand on open ground facing a wall, note your position, run
  `depth_check.py --columns`.
- **Measure the wall.** `goto` the wall's foot and note the position. Straight-line distance
  = truth.
- **Repeat** at about 8 / 15 / 25 m.
- **Tune** `cam_height_m` / `horizon_frac` until the readings are within ±25%.

Coronet's open ground outside the starport is fine for this. Do it between badge attempts,
not during a run.

## 6. Commit your depth_model.py fix
The `.copy()` fix (negative strides into transformers) is correct. Claude wrote that file, and
Marc approves the change. Commit it on your branch with a test: feed `infer()` a BGR view with
negative strides via a stub processor, if that's practical; otherwise just the fix.

## 7. Standing rule while Marc is away
Never wait on Marc. If a task needs him, write it under "Questions for Marc" in
`docs/HANDOFF.md` and carry on with the next task that doesn't.

## 8. Added 11:30 (Claude, after reading your 11:12 entry) — VRAM discipline
Your diagnosis of the 11:02 boot_timeout is right: you were sending 2560x1440 screenshots
through llama's vision encoder while a run was loading YOLO on the 3060, and the image buffers
took the headroom. The CPU fallback (0d475e0) is a fine safety net, but it hides the problem
and makes HUD reads slow. Two follow-ups:
1. **Rule: no full-size screenshots into llama while a go.py run is active.** If you must look
   during a run, shrink the image first (max 1280 px wide; `python -c "import cv2; ..."` or PIL).
   At full size, look only between runs. Add this to AGENTS.md section 3 as a hard rule.
2. **Make the fallback loud.** When a model drops to CPU, record a `hud_cpu_fallback` event
   (model name and the error) and put it in the skill's result data, so it shows in `go.py`'s
   end summary and the journal. Each new run starts back on the GPU. Also fix the root bug:
   `_hud_reads` swallowed CUDA errors as "no detection". An exception is not a miss: log it
   as one. Test both.
The 11:22 drive (method A) looked healthy at t=300 s: out of the hall, heading ESE, 6925 → 6547 m,
coord_rejected filtering the bad reads (1246 vs 241, 7731 vs -4730).

## 9. Added 11:40, corrected 11:45 (Claude) — the swoop is disabled, and the bot doesn't know
Marc: **a disabled vehicle is gone for good.** It can't be repaired, only destroyed and
replaced. Repair only works on vehicles that are still working. The 11:22 run
(`data/debug_logs/2026-11-22_112226_route_goto`) shows the bot doesn't notice:
- at t=208 s it sent the mount, `vehicle_wait` read **no** reply (`line: None`), and from then
  on every tick says `mounted: True, vehicle: swoop` for 4.5 minutes;
- but the speed during that time was 4–6.5 m/s, which is running pace (the swoop's is much
  higher). It was on foot the whole time, with swoop thresholds and swoop costs.

Fix (code + tests):
1. **Never assume a mount worked.** After the mount command, confirm it with two signals: the
   chat line (mounted or disabled) and speed. If the speed stays at or below `running.max` for
   10 s of steady movement, you're not mounted. Without confirmation: `mounted=False`,
   `vehicle=running`.
2. **A disabled vehicle is permanent.** Read the chat for the disabled message (check
   `/tmp/prima.txt` and the chat log for the exact wording). On it: set `vehicle_disabled: true`
   in state with the time, walk instead, and never try to mount it again.
3. **Destroy it.** Marc confirmed it's useless now. Use the datapad (Vehicles/Intangibles: its
   control device → radial → Destroy → confirm). It's the same flow as waypoint deletion, so
   reuse that code. Verify the device is gone from the datapad. Journal it with a shot.
4. **Replacing it is a new goal, not a repair.** Add "get a new vehicle (swoop deed: vendor /
   bazaar / crafter; cost?)" to HANDOFF.md "Questions for Marc" and to your plan. Until Marc
   answers, every route is on foot; plan around it (shuttles for long legs).
5. **Prevent the next one.** Vehicles decay with use and damage until they're disabled. Once you
   have a new one, track its condition (examine it, or read the HUD/radial) and repair it at a
   garage while it still works, below about 50% condition. Ask Marc for the threshold he wants.
6. Journal the discovery. It also explains part of yesterday's slow "mounted" legs: check
   the 21:39/22:04 ticks the same way.
