# Agent brief: 21 Nov 2026 (Marc + Claude) — read after AGENTS.md, before anything else

Work through the parts in order. Each task has a **done when**. Journal every task (start,
result, evidence path) with times from `date`. AGENTS.md rules still apply: branches only, no
force-push, Marc merges; one game run at a time; rule 4 (two tries per method, then a
different method; three methods failed = escalate); 20-minute time-box per problem.

Use the bot's Python everywhere: `source ~/venvs/jedai/bin/activate` (plain `python` doesn't
exist outside the venv).

---

## Part 1 — corrections to your journal (facts, not suggestions)

Three of your conclusions from 20–21 Nov were wrong. The causes are found and fixed.

1. **The "ghost runs" (20 Nov 13:03–13:21) and the 21 Nov 03:03 anomaly were the test suite.**
   The find-skill tests start the rig at (-5491, -22) (the Lake Retreat), feed all-black frames
   and a fixture chat line about "theed (terminal)". A test patched `find.ROOT` but the anomaly
   writer lives in `travel.py`, so every `pytest` run wrote a fake failed run into the real
   `data/live/anomalies/`. That's the 10-minute cadence: your own test runs.
   *Fixed:* `tests/conftest.py` points every skill module's `ROOT` at the test's tmp folder.
   (-5491, -22) is **not** a coordinate-OCR misread; drop it from the digit-model escalation's
   evidence.
2. **`vram_too_tight` was the wrong GPU, not context growth.** llama.cpp allocates its whole
   KV cache at start-up; it does not grow with the session. The 3060 was chosen only in
   `scripts/_bootstrap.py`, so your read-only probes (not run through a script) put torch on
   CUDA device 0 = the 5070 Ti, which llama fills. Same bug as 7 Nov (see the comment in
   `_bootstrap.py`). *Fixed:* `jedai/__init__.py` pins the vision GPU on every import.
   A fresh session is not needed for VRAM.
3. **llama-server: don't stop it, don't restart it.** If it must be restarted, Marc runs
   `scripts/linux/llama_restart.sh`.

### Task 1.1 — record the corrections
- `python scripts/escalate.py --close 20261121_040729_vram_too_tight "Wrong GPU: probes bypassed _bootstrap.py and hit the 5070 Ti. Fixed in jedai/__init__.py (52190f2)."`
- Add a superseded note to `data/live/anomalies/20261121_030350_travel_find_waypoint_not_read/`
  (a `README.md`: "test-suite leak, not a game run; see AGENT_BRIEF_2026-11-21 Part 1").
- Edit the open digit-model escalation's evidence: remove the (-5491,-22) examples.
- Journal line: "21 Nov corrections applied (test leak, wrong GPU)".

**Done when:** `escalate.py --list` no longer shows `vram_too_tight`; journal has the line.

### Task 1.2 — prove the fixes
```bash
ls data/live/anomalies | wc -l          # note the count
python -m pytest -q                      # expect all pass except the known test_tools ones
ls data/live/anomalies | wc -l          # must be the same count
python -c "import jedai, os; print(os.environ.get('CUDA_VISIBLE_DEVICES'), os.environ.get('CUDA_DEVICE_ORDER'))"
```
**Done when:** the anomaly count didn't change, and the last line prints `0 PCI_BUS_ID`.
If tests fail beyond `test_tools`, stop and escalate with the output.

---

## Part 2 — depth hints: install, calibrate, switch on

New since your last session (code by Claude, tests pass): Depth Anything V2 Small looks at the
frame ~1/s while the bot moves and nudges D*'s **untested** cells — "looks open" down to 0.8×,
"looks blocked" up to 3×. Contact (CLEAR/BLOCKED/SUSPECT) and navmesh walls ignore it; it
needs 3 agreeing frames, fades (half-life 3 min), saves nothing, and switches itself off
for the run if the model won't load.

Files: `jedai/perception/depth_columns.py` (frame → 21 rays: where the ground stops),
`jedai/perception/depth_model.py` (loader), `jedai/navigation/depth_hints.py` (evidence →
multipliers), hooks in `dstar_lite.py` (`hints`, `note_hints`) and `runner.py` (`_depth_tick`),
settings block `depth_hints:` in `config/settings.yaml`, tests `tests/test_depth_hints.py`.

### Task 2.1 — install the model
```bash
pip install transformers
python -c "from jedai.perception.depth_model import DepthModel as D; m=D('none'); print(m.load(), m.error)"
```
(`tools/experiments/depth/` has no `depth_anything_v2` package, so it loads through
transformers: `depth-anything/Depth-Anything-V2-Small-hf`, ~100 MB, downloaded once.)
**Done when:** it prints `True None` and `nvidia-smi` shows the python process on the 3060.

### Task 2.2 — calibrate the geometry (game running, third person, HUD on)
1. `python scripts/go.py boot`. Stand on open flat ground facing a wall/building ~10–20 m
   away. Get the true distance from HUD coordinates: note your position, walk straight to
   the wall (`go.py goto`), note it, walk back.
2. `python scripts/depth_check.py --columns --no-keys` → `data/depth_checks/*_columns.png`
   (green ray = clear ground, red tick + number = obstacle foot in metres, cyan line = horizon,
   grey box = player mask). Look at the image.
3. Tune `depth_hints:` in `config/settings.yaml`:
   - all distances too short/long by the same factor → scale `cam_height_m` by that factor;
   - near distances fine but far ones wrong → move `horizon_frac` (cyan line onto the real horizon);
   - character read as an obstacle → enlarge `player_mask`; HUD read as obstacles → shrink `rows`/`cols`.
4. Repeat at 3 spots (wall ~8 m, ~15 m, ~25 m) and once in a city street.

**Done when:** the wall's red tick is within ±25% of the true distance at all three ranges,
open ground shows no red ticks, and the character never does. Save the three PNGs' paths and
the final values in the journal. Commit the settings on a branch.

### Task 2.3 — watch it drive
Run one ordinary `go.py --boot goto` of 300–600 m with obstacles on the way.
Check the run's events for `depth_hints` (every 30 s: rays, blocked_rays, hinted_cells, ms)
and that `depth_hints_off` does **not** appear. `ms` should be under ~150.
**Done when:** a full run completes with hints on and no depth errors; journal the numbers.
If it makes driving worse, set `depth_hints.enabled: false`, journal why, escalate — don't
tune blind.

---

## Part 3 — resume G1 badges (3 of 5 left)

State: character at Coronet, Corellia, mounted, panel empty (journal 04:06).
Open lead from 04:06: `/waypoint` sent **while mounted** never took effect.

### Task 3.1 — chat confirmation for waypoint commands (code)
Before the panel scan, the waypoint step must see the server's reply in the chat window
(OCR via the existing chat reader). No reply within ~3 s → result `chat_not_delivered`
(not `no_waypoint`). If mounted and no reply: dismount, resend once, check again.
Add a regression test (mounted → no reply → dismount → resend → reply → panel scan).
**Done when:** tests pass and the new reason appears in `go.py` output on a forced failure.

### Task 3.2 — badges
1. `go.py --boot goto 6767 -5617 --stop 5` → bela_vistal_fountain (3/5)
2. `go.py --boot goto -5418 -6248 --stop 5` → tyrena_theater (4/5); fallback shuttle Bela Vistal → Vreni Island
3. travel to Talus Imperial Outpost, then `goto -2185 2383` → imp_base talus (5/5)

Evidence = the badge chat line in a step screenshot. **Done when:** G1 5/5, or a method change /
escalation per rule 4 for whichever badge blocks.

---

## Part 4 — sight robustness (build in this order; each needs tests)

Every sight failure of 20–21 Nov was the bot trusting one reading. Fix by cross-checking.

1. **Frame gate.** Every grab: all-black (mean < 3), frozen (identical to last), or wrong size
   → regrab up to 3×, then fail with `display_dead`. Nothing acts on a bad frame.
   *Done when:* a skill handed black frames fails `display_dead`, never `no_waypoint`/`stuck`.
2. **Numbers vs physics.** When the target's coordinates are known (we set every waypoint),
   distance = from our HUD position, OCR distance only as a fallback. Reject a position that
   jumps further than `max_speed × dt + 10 m` (e.g. x=13778). Log every rejection.
   *Done when:* replaying the 13→77 and 163→1630 cases gives the right distance.
3. **Every chat command needs its reply** — generalise Task 3.1 to `/tar`, `/find`, `/mount`,
   `/purchaseTicket`.
4. **Small labels by shape/position, not OCR** (template match + fixed layout, like the ✕ fix).
   OCR still needed → upscale the crop 2–3× first. Start with the datapad "New Waypoint" icon.
5. **Look before committing to a derived target.** Any target from a heuristic (navmesh band,
   computed door, guessed entrance): before the first run, look at a screenshot of it yourself
   (read_image) and answer one question ("is there a doorway in this wall?"). Write the answer
   in the journal. (Keren: the 0.80 band was a junk market; two shots already showed a plain wall.)

---

## Part 5 — backlog (don't start without Marc's go-ahead; write a short plan first)

- **Probe flag:** D* detouring > 1.5× straight line (or > 100 m extra) while depth sees an
  opening (or a door) towards the goal → capped probe walk (≤ 30 m / 60 s, on foot only) → cells
  CLEAR or BLOCKED by contact. Only reopens prior/unexplored cells, never contact walls; one
  probe per spot.
- **Look around when stuck:** spin 360°, 8–12 frames, unload YOLO, multi-view reconstruction
  (MASt3R / VGGT), local height map into D*, reload YOLO.
- **Game-file geometry:** export terrain heights (.trn), building cells + portals/doors (.pob),
  floor meshes (.flr), static objects (.ws). First test: Keren Starport's .pob — does a portal
  sit at the NE arch (1438, 2770)?
- **Player structures:** export from the Core3 object database (template, position, rotation).
- **YOLO door classes:** archway / door_closed / door_open, labels from the .pob doors projected
  into captured frames.
- **Single-image splats** (research only): Apple SHARP (`apple/Sharp`, metric, research licence),
  Flash3D (`einsafutdinov/flash3d`, lighter). Measure VRAM on the 3060 with one SWG screenshot.

---

## Standing rules added today
- Tests must never write to `data/live/` (conftest enforces it). A test that needs real data
  copies it into tmp.
- Any code that loads torch must import `jedai` first (GPU pinning). Never `CUDA_VISIBLE_DEVICES=""`.
- `no_progress` stop is 15 min indoors and out (Marc: "D* can just take a while").
- You can't see Marc's desktop (GNOME Wayland returns black frames); don't try. The game's own
  display `:2` is what the bot's capture reads.
