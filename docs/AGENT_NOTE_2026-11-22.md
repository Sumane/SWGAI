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

## 10. Added 11:50 (Claude, for Marc) — death, and what these sessions are for
The character died on the 11:22 walk (on foot, no combat skills, open country). Marc expects
things to break: **these sessions exist to find out what needs building.** So:
1. **Recover:** `python scripts/go.py recover` (clone, then walk out of the cloning facility). If it
   fails, that's a finding: escalate with the shots and move on.
2. **Work out the death from the evidence:** the last 60 s of shots and ticks, any health drop,
   combat text and a creature in frame. What attacked it, where it was, and whether the bot
   reacted at all. Journal it.
3. **Keep a needs list:** start `docs/NEEDS.md`, one line per missing capability you hit, with
   the date, what blocked you, the evidence path and how often it has happened. Starting
   entries: threat awareness (notice attacks, flee or avoid), route risk (a danger cost in D*
   from death spots and creature areas), confirming mounts, the vehicle life cycle, Coronet's
   unrecorded shuttle pad. Add a line or bump the count every time something blocks you. Marc
   will build from this list.
4. Then carry on with the next thing that doesn't need the missing capability.

## 11. Added 14:55 (Claude) — why the 14:07 run never moved: stale chat lines
Run `data/debug_logs/2026-11-22_140814_route_goto` (hospital → Coronet starport, 457 m):
the character never moved: (-509,-4516) for all 903 s, ending in `no_progress_in_building`.
It wasn't navigation. Events: 111× `unseal` + 59× `down`, one every ~8 s. The chat window
still showed the **11:30 death lines** ("You have been incapacitated by a violent krahbu",
"...Requesting clone activation"), so every chat read re-detected "down", and the
down handler unsealed and paused the drive, again and again. Shot 00060: alive, standing
at the hospital wall, old death lines in the chat.

Fix (code + test), same family as the split-line OCR bug:
1. **Chat events react only to NEW lines.** Snapshot the chat at run start and treat those lines
   as already seen; after that, diff each read against the previous one and act only on lines
   that weren't there before (fuzzy match: the OCR differs a little between reads). Apply this to
   every chat-triggered handler: down/dead, too-far, entered-city, mount replies.
2. A `down` must be confirmed by a second signal (the HUD health bar empty, or no movement
   possible) before it pauses the drive. A chat line alone is not enough.
3. Regression test: the chat holds old death lines at start → the drive proceeds; a new death line
   mid-run → the down handler fires once.
Then re-run the hospital → starport leg. If it reaches open ground, carry on with method B.

Also seen in that chat: "You can only unpack vehicles while Outside and not in Combat" from the
11:2x mount attempts (it was in combat with the krahb). Keep that wording in the mount-reply
classifier as its own case (`not_here`, **not** `disabled`). And `destroy_vehicle` found no
'swoop'/'speeder' device in the datapad at 14:07. Before destroying anything, check what the
Vehicles list actually shows (a screenshot of the tab, in the journal), and don't retry blind.

## 12. Added 15:15 (Claude) — correction to 11: the freeze was D*'s iteration cap, not stale chat
The stale-chat story in 11 is wrong as the cause of the freeze (the krahb downs were real,
but the chat alone did not stop the bot). `console.log` of the same run: **"hit iteration
cap (200000)" 112 times** — every replan. D* Lite starts from the goal; here the start
(hospital) AND the goal (hall) sat in navmesh holes, so the whole search region was
blocked-cost (30/cell) and the search churned to the 200k cap on every tick (1-6 s each),
so the planner never returned a path and the bot had no steering for the whole 900 s.
Reproduced exactly in test_planner (same start/goal cells as the run: (-255,-2258)/(-119,-2322)).

Fix (committed with this section): `DStarLite(hole_relax_m=30)` — when the START's own
cell is a hole in the prior (fraction < 0.5), cells within 30 m of the start are treated
as walkable: the bot stands on that ground, so the prior is wrong there. Start-side only,
on purpose: a wall within 30 m of a goal in a hole stays a wall (the bot is steered to the
hole's edge and the approach mode walks the last metres — the 20 Nov starport pattern;
test_navmesh + test_depth_hints guard it). Without the fix: cap, inf, 6.5 s per replan.
With it: path cost 510, 0.6 s.

Then: re-run the hospital -> starport leg (on foot). If it reaches open ground, method B
boards; the pad goes in travel_ports.json.

## 13. Added 16:15 (Claude) — the 15:44 run (v10): out of the hospital, then trapped in the streets
Good news first: the hole-relax fix worked. `escape_done` came at 49 s and the character left
the hospital. Then 18.7 min of wandering in a ~100 × 90 m block of Coronet's streets
(x -516..-414, z -4566..-4475), with 103 stucks, 101 unsticks and 126 pivots, ending `trapped` at
(-458,-4484), 427 m out. Closest was 383 m at t≈636 s. Shots: night-time streets; at the end the
character is pressed against a building with an NPC right in front of it.

Three things, in order:
1. **One-line crash in `destroy_vehicle`** (datapad.py ~line 813):
   `write_text(json([[t, b] for t, b in zoom]))` calls the `json` module. Should be `json.dumps(...)`
   (and check that `json` is imported in that file). The skill has never got past the radial
   because of this. Add a test that runs that branch with a stub frame.
2. **The stale-chat fix (section 11) is now urgent, for speed.** This run logged 109
   `dead_false_alarm`, and each one runs `_clone_window_up` = a full-frame EasyOCR pass. That's
   ~109 multi-second stalls in the middle of steering, which makes pivots and stucks far more
   likely in tight streets. Fix the "new lines only" diff first; until then, rate-limit
   `_clone_window_up` (at most once per 60 s, cache the answer).
3. **City streets.** Claude re-planned offline from the end point (-458,-4484) to the terminal
   (-243,-4640) with the real Coronet prior: D* finds a route (cost 1587, 133 steps), first
   heading **east along z ≈ -4485**, which is exactly where it bumped 25 times. So the navmesh
   says open and contact says blocked. Look at shots 01090–01124: if it's an **NPC** (the
   final shot has one right in the face), NPC bumps must not make permanent BLOCKED cells.
   Mark them SUSPECT (they fade or get re-tried), or side-step 2–3 m and continue. If it's a
   real wall, the prior is off there. Journal which.
   Add to NEEDS.md: "dense-city navigation (NPC bumps vs walls; night visibility)".
Then: re-run the street leg once (from wherever the character is now) with 1–2 fixed. If it's
trapped again in the same block, escalate `coronet_streets_trapped` with both runs, and switch
to s4/s5 work.

## 14. Added 17:55 (Claude, from Marc's 17:2x message) — (-243,-4640) was never the starport
(-243,-4640) is a D* intermediate goal, not the starport. The real terminal is (-95,-4710), and
the 07:50/10:03 tracks show the hall door at about (-51,-4674). Verified against those tracks:
- **075050** (23.6 min, route_port, started at the east street (-33,-4699)): at the door
  (-54,-4674) at t=359; entered the hall through the south opening (~(-47,-4718)) around
  t=240; walked the hall floor for ~20 min across x -100..-2, z -4680..-4785 — real, open,
  walkable ground (it stood at (-96,-4725), 15 m from the terminal, t=912); came back out
  through the same side around t=1310.
- **100336**: walked the east street (z ~ -4685, x -28 -> -60) and stuck against the facade
  at (-67,-4687). 100517 continued and ended inside at (-100,-4725).
So the hall is enterable (door ~(-51,-4674), second opening ~(-47,-4718)), the floor is open,
and the terminal (-95,-4710) sits ~15 m inside the navmesh hole — the closest prior-walkable
cell is (-125,-4700) at 31.6 m, so the travel skill must close the last ~30 m with a
straight-line walk (its 40 m blind-walk fallback / a recorded walk), not D*.
Plan: leg A `goto -125 -4700` (walkable, z -4720 band), record the terminal in
travel_ports.json ("Coronet Starport"), then `travel "Bela Vistal Shuttleport B"`
(purchase + the unrecorded-pad fallback), then the badge at (6767,-5617).

## 15. Added 20:10 (Claude, for Marc) — STOP destroy_vehicle; you destroyed the WORKING bike
The chat in the 19:57 `terminal_timeout` shot reads: **"You have destroyed Speederbike Swoop
(Vehicle Control Device)."** That's the working spare (the col-2 row you flagged as ambiguous
at 18:0x), not the disabled SWOOP B2. Your own note said "which spare was disposed is
ambiguous"; it's now settled, and it's the wrong one.
1. **Disable DestroyVehicle in the chain now** (start() must not call it) until a fix is
   verified on screen. A destroy is irreversible, so per AGENTS.md: preparatory work, then stop
   and ask. Journal it, and add to HANDOFF "Questions for Marc": "bot destroyed the working
   Speederbike Swoop at 19:55 (shot: anomalies/20261122_195733_travel_terminal_timeout)".
2. A fix must select the row **by its name read in the zoom** ("SWOOP B2"/OCR variants) and
   confirm that the item named in the radial/dialog matches it before clicking Destroy. Never
   act on a row picked by position. Add a test with the recorded 3-row geometry where the
   disabled vehicle is col 1. Don't re-enable it until Marc says so.

## 16. Added 20:10 (Claude) — the hall: same wall twice, and "no waypoints" is expected
Marc saw no waypoints being set. That's by design for `travel_to`: the walk to the terminal
follows HUD coordinates and sets no waypoint. The real problem is that both travel attempts
(18:02, 19:55) ended at the **same spot (-118..-125, -4695..-4701)**, against the partition
wall. The new `to_terminal` [[-100,-4700],[-95,-4710]] starts by walking straight east into
that wall, so the change did nothing; this is attempt 2 of rule 4, failed the same way.
Different method (attempt 3), using ground you have actually walked:
- Your 07:50 run (`2026-11-22_075050_route_port`) **entered the hall through the south
  opening ~(-47,-4718)** and then walked the hall floor to 15 m from the terminal
  ((-96,-4725) at t=912). Build Coronet's walk from that track: downsample its positions
  from the south opening to its closest point to the terminal (every ~3 m), and store them as
  `entrance: [-47,-4718]` (just outside) + `to_terminal: [...]`. The bot goes outside → south
  opening → recorded floor walk.
- From where the bot is now (inside, west of the wall), the way there is back out the way it
  came, along the outdoor z ≈ -4720 band to the south opening. Don't try east through the wall
  a third time.
If attempt 3 fails too: escalate `coronet_terminal_unreachable` with all three runs, and move
on to s4/s5 (no game travel needed).

## 17. Added 21:55 (Claude, for Marc) — STOP. Two things, then a debug run
### 17.1 The 21:37 run destroyed the LANDSPEEDER
`skills.jsonl` 21:37:57: `destroy_vehicle ok {'destroyed': 'landspeeder', 'confirmed_by': 'chat'}`.
The swoop was already gone at 19:55. The "self-heal" design ran the destroy step again, and
it destroyed the next vehicle in the list. Do this before anything else:
- **Remove DestroyVehicle from the chain entirely** (start() must never call it). Leave the skill
  code in place, unused. It needs Marc's explicit OK to be wired in again.
- **New hard rule in AGENTS.md section 3:** an irreversible game action (destroy, delete an
  item, trade, spend more than 1000 credits) runs only when the journal holds a matching
  instruction from Marc for that *specific* item, and only once. A "self-heal" retry of an
  irreversible action is never allowed.
- Escalate `vehicle_destroyed_in_error` with the 21:37 log and the `05_after_yes.jpg` shot, so
  Marc sees it.

### 17.2 Stop the 520 m "recorded walk"
`travel_to` failed `terminal_stuck` at (-105,-4685) after 8 min. The attempt-3 to_terminal is
a 101-point, ~520 m walk stitched together from pieces (reverse approach + outdoor band + the
07:50 floor). RouteFollower follows HUD coordinates point to point, with no waypoint, no D*
and no wall handling. On a stitched 520 m path that means running into walls, which is what
Marc is watching. Recorded walks are for **short indoor** stretches (under ~60 m), recorded in
one piece. Long or outdoor legs use goto (waypoint + D*).

### 17.3 Debug run: Marc's request. Do it now, before any more travel attempts
Kill any go.py. Then run these checks in order, from the character's current spot. After
each, write PASS/FAIL with evidence (a shot path and the numbers) into
`data/live/agent/debug_run_2026-11-22.md`. **No code changes during the run.** Collect
first, fix afterwards.
1. **Boot and HUD:** `go.py boot`. Read the coordinates 10× over 10 s, standing still: the
   spread must be ≤ 1 m, and record the position. One full-size shot (shrink it before you look).
2. **Waypoint pipeline:** pick a point ~20 m away on open ground (check the shot). Send
   `/waypoint x z dbg1`. PASS when (a) the chat shows the echo, (b) the waypoint panel lists
   "dbg1", (c) the panel's distance is within 3 m of the distance computed from HUD coordinates,
   and (d) the arrow reads a direction. This is Marc's "no wp": find out exactly which of
   a–d fails.
3. **Movement:** hold forward 3 s, then read the HUD. Moved 10–20 m? Did the heading match the
   camera direction? Then turn left 1 s and right 1 s, and record the heading change for each.
4. **Short goto:** `go.py goto <dbg1 x> <dbg1 z> --stop 3` (waypoint + D*, 20 m, open ground).
   PASS = arrived, under 60 s, no stuck events.
5. **Medium goto, outside:** `goto -47 -4718 --stop 5` (the south opening). Record the time,
   stucks and the shots of each stuck.
6. **Short recorded walk:** only the 07:50 hall-floor part, from the south opening to
   (-92,-4714) (~50 m), as its own walk. PASS = within 8 m of the terminal.
7. Stop. Write a 10-line summary at the top of the debug file: which step first failed, and
   your best guess of the cause, with evidence. Then fix only that, add a test, and re-run
   from that step.
