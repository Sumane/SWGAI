# Vision navigation: the plan (27 Nov 2026)

**For the agent. This is the current top priority. It comes before the delivery benchmark and the
G1 badges, and it replaces the goto/indoor steps of AGENT_NOTE_2026-11-22 §17.3.** Run §17.3's
HUD and waypoint checks only if a goto in step 6 misbehaves for a reason that isn't the map.

## Why

Navigation fails because the Core3 navmesh prior is wrong in the places that matter:
- facades sit inside "open" street cells (the Coronet trap block, about (-516..-414, -4566..-4475));
- buildings are holes, so D* can't plan indoors or through a door;
- it is stale indoors.

D* plans confidently on that map, then learns the walls one bump at a time.

**Marc's decision, 25 Nov:**
- No game geometry at runtime, neither .pob/.flr/.ws files nor the navmesh.
- The bot builds its own map from what it sees, using only off-the-shelf depth models, with nothing
  trained on SWG. The same pipeline has to work on a real robot one day.
- The navmesh comes out of runtime once vision works (step 7). After that it is an offline scoring
  tool only.

How it works: depth model → metres per pixel → 3D points placed with the HUD position and the
walking heading → a 0.5 m occupancy grid (walls / open floor / unseen) → cost multipliers on
D*'s 2 m cells, through the same `planner.hints` slot depth hints use today. Contact marks
(CLEAR / BLOCKED / SUSPECT) still overrule vision. Vision makes a wall cell 20x dearer, which is
a strong "go round" but not a closed door.

Marc, 27 Nov: the depth models here are approved for the 3060, **one at a time, and only between
bot runs** (AGENTS.md rules 6 and 9 otherwise stand). Never stop llama-server. Check free VRAM
with `nvidia-smi` before the bake-off. If less than about 3 GB is free, leave `depth_pro` out of
`--backends`.

## What's new (all tested offline: `python -m pytest -q tests/test_vision_geometry.py`)

| File | What |
|---|---|
| `jedai/perception/camera.py` | First-person camera geometry: back-projection, world transform, the FOV-from-spin and eye-height-from-walk solvers, HUD masks |
| `jedai/perception/metric_depth.py` | Depth backends returning metres: `da2_rel_ground` (the Small model we already run, made metric by fitting the floor), Depth Anything V2 metric indoor/outdoor Small/Base, Depth Pro |
| `jedai/navigation/occupancy.py` | `OccupancyGrid` (0.5 m log-odds), `VisionLayer` (D* multipliers; a 2 m cell stays open if a 1 m x 1 m clear block fits, which keeps doorways open), `render_topdown` |
| `jedai/navigation/vision_map.py` | `VisionMapper`: the live per-tick hook for the runner (not wired yet: step 5) |
| `scripts/vision_capture.py` | Stop-and-go first-person captures with an exact HUD pose per frame: `spin`, `walk`, `bump`, `still` |
| `scripts/vision_calibrate.py` | Camera FOV (from a spin) and eye height + horizon (from a walk); writes `data/vision/camera.json` |
| `scripts/vision_bakeoff.py` | Scores every depth backend on the captures: floor scale and shape, wall-contact depth, fused map vs the nav DB's contact marks, speed, VRAM |
| `tests/test_vision_geometry.py` | Synthetic room with a 2.5 m doorway: calibration solvers, mapping, and D* routing through the door once vision has seen it |

## Steps

Work on a new branch. Commit or stash your own open work on `agent/interplanetary-travel` first;
don't discard it. Then:

```bash
git checkout -b agent/vision-nav
pip install -U transformers          # in ~/venvs/jedai, if `python -c "import transformers"` fails
python -m pytest -q                  # all must pass, including tests/test_vision_geometry.py
git add jedai/perception/camera.py jedai/perception/metric_depth.py jedai/navigation/occupancy.py \
        jedai/navigation/vision_map.py scripts/vision_*.py tests/test_vision_geometry.py docs/VISION_NAV_PLAN.md \
        config/settings.yaml AGENTS.md
git commit -m "Vision navigation: camera calibration, metric depth bake-off, occupancy map (Marc 27 Nov)"
```

Log every step in the journal as PASS or FAIL, with the evidence (folder names and numbers). If a
step fails, stop at the first failure, fix only that, and keep to the 20-minute time-box
(AGENTS.md §6). Escalate with `scripts/escalate.py` if it's still stuck.

Before each capture: `python scripts/go.py boot`, no other go.py run active, character on foot, no
mount. Nothing in these steps is irreversible.

### 1. Calibrate the camera (once; redo only if Marc changes the game's FOV or resolution)

**The target (Marc, 27 Nov): 1 m in the game = 1 m in the bot's map.** Every distance the map
holds must match the HUD's coordinates one for one, so a wall the map puts 7 m ahead is reached
after 7 m of walking by the HUD. Calibration is the first half of that: the HUD is the ruler, so
the eye height comes out in HUD metres. Step 3's approach test is the proof (slope 1.00).

Find a spot outdoors near the Coronet starport with open, textured ground (paving, not a blank
floor) and nothing within about 10 m. Don't touch the mouse: pitch must stay level.

```bash
python scripts/vision_capture.py spin --label calib
python scripts/vision_calibrate.py spin data/vision/captures/<that folder>
python scripts/vision_capture.py walk --label calib --steps 12        # straight ahead, open ground
python scripts/vision_calibrate.py walk data/vision/captures/<that folder>
```

- First, open `0000.jpg` from the first capture, shrunk (AGENTS.md rule 9). It must be first
  person with no HUD at all. Anything left on screen (name tags, chat bubbles, the cursor): write
  down where it sits.
- **PASS (spin):** the loop closes, hfov is between 40 and 110 deg, and the step spread is under
  2 deg. Run the spin a second time: the two hfovs must agree within 1 deg. The spin also prints
  the standing turn rate. Report it next to `navigation.standing_turn_deg_s` (42 today). Don't
  change the setting yourself; propose it.
- **PASS (walk):** the eye height is between 1.2 and 2.2 m, the fit residual is under 10%, and a
  second walk agrees within 5%.
- **FAIL:**
  - no loop closure: `--spin-deg 450`
  - too few matches: `--turn-secs 0.2`
  - few floor matches: longer steps with `--walk-secs 0.8`, on more textured ground

### 2. Capture the Coronet set

Targets come from the handoff (walked doorways, world_points), never from planner logs.

- a. **South opening walk-in.** `go.py goto -47 -4730 --walk --stop 3`, then
  `go.py goto -47 -4723 --walk --stop 2`. You now face north at the opening. Then
  `vision_capture.py walk --label coronet_south_in --steps 8 --walk-secs 0.4`.
- b. **Wall approach (the 1:1 test).** `vision_capture.py bump --label coronet_hall_wall`
  walks forward in short steps, recording the HUD position each time, until a wall stops it.
  **Start 6–10 m from the wall and face it squarely** (a short goto to a point straight out
  from the wall). Do it at least twice on different walls: the partition at about
  (-118, -4693), and one plain outdoor wall.
- c. **Spin inside the hall** at about (-60, -4700): `vision_capture.py spin --label coronet_hall`.
  It isn't used by the bake-off yet; it's for the look-around work later.
- d. **Street walk** outdoors, 12 steps straight along an open street:
  `vision_capture.py walk --label coronet_street --steps 12`.

**PASS:** every frame has a `pos`, positions advance by about the same amount each walk step, and
the frames look right (shrunk).

### 3. Bake-off (between runs; check `nvidia-smi` first)

```bash
python scripts/vision_bakeoff.py data/vision/captures/<a> data/vision/captures/<b...> data/vision/captures/<d> --points coronet
```

Read `report.md` and every `<backend>_map.png` (left raw, right scale-corrected; black wall, white
open, grey unseen; red/green/orange squares are the nav DB's contact marks; cyan crosses are the
Coronet points).

A backend **passes** when all of these hold:
- **`approach slope` between 0.95 and 1.05**: the 1:1 test. Depth straight ahead shrinks metre
  for metre with the HUD distance to the wall. A steady slope outside that range (the same on
  every wall) is one constant: put it in `vision.scale` and rerun. That should give 1.00;
- floor `scale spread` < 0.10 (a steady scale is one constant to correct);
- `floor shape` > 0.6 (not for `da2_rel_ground`: it is fitted on the floor);
- `contact depth` < 1.5 m on the bump frames;
- on the scale-corrected map, the S opening is white, walls lie along the red contact marks, and
  the partition wall shows up.

Pick the **cheapest backend that passes**, in this order: `da2_rel_ground` → `da2_metric_*_s` →
`da2_metric_*_b` → `depth_pro`. Write `docs/VISION_BAKEOFF.md`:
- the table;
- the winner and why;
- the map image paths;
- the winner's approach slope, which goes in `vision.scale` if it isn't 1.00 ± 0.05
  (`VisionMapper` divides depth by it).

If **no backend passes**, escalate as `vision_no_backend` with the report folder. Don't tune
endlessly.

### 4. Tell Marc

Tell Marc in one escalation-style note: `scripts/escalate.py vision_bakeoff_result "<winner, numbers, map path>"`.
**Carry on to step 5 without waiting** if the result is a clear PASS.

### 5. Wire it into the runner (on the branch, behind `vision.enabled: false`)

1. **Drive in first person when `vision.enabled` is on.** Do the close-in at the start of a
   navigation run (`harness.first_person_zoom_in_s`) and zoom out at the end. Check that the
   coordinate reader and the waypoint panel still read in first person. They are overlays, so
   they should. Prove it on one short goto.
2. **Mask the HUD.** The live frame keeps the HUD on, so the depth must ignore it. Take one
   first-person screenshot with the HUD on, measure the boxes (minimap + coords, waypoint
   panel, chat, toolbar, anything else) as screen fractions, and put them in
   `vision.hud_mask_boxes`.
3. **Hook it up in `runner.py`:**
   - where `planner.hints = self.depth_hints` is set (about line 168), use `self.vision.layer`
     instead when vision is on;
   - in the tick, beside `_depth_tick` (about line 1210), call
     `changed = self.vision.tick(frame, pos, nav.heading)` only when
     `nav.state == nav.MOVING and nav.heading_stable()`, then
     `planner.note_hints(changed)`. Turn `depth_hints` off when vision is on: they share the
     slot.
   - Log a `vision_map` event every 30 s (frames, `vm.last`, `len(vm.layer)`), and at the end of
     the run save `render_topdown(...)` of the area, with the run's path, into the run's debug
     folder. That picture is the evidence for every review.
4. Add a test for the hook-up if the runner's tests make that practical, then run the full suite
   and commit.

### 6. Live test: Coronet, outside → terminal

Set `planner.navmesh_prior: false` and `vision.enabled: true` (both in `settings.local.yaml` for
the test). Then, from outside the south opening:
`go.py goto -95 -4710 --walk --stop 4` (the real terminal; never (-243, -4640)).

- **PASS:** it arrives within 5 m, with no `no_progress`, and with fewer bumps than the
  20–22 Nov runs. Save the map render. On the render, the walls the bot bumped (red marks) must
  sit on the walls vision drew, within a metre (1:1 again, now live).
- Then try the same through the north door (-51, -4674).
- Then an outdoor leg past the trap block.
- Compare against one run with `navmesh_prior: true, vision.enabled: false` from the same
  start. Journal both.

### 7. Navmesh out: DONE in settings (Marc, 27 Nov), code removal next

Marc, 27 Nov 22:52: "Quality dropped majorly when we implemented navmesh data, I think we need to
remove it completely." Evidence the same evening: plaza -> starport door took 13.5 min, 285 m of
wandering and 60 stucks with the navmesh prior on; with it off, ~30 s.

Done (Claude, 27 Nov): `planner.navmesh_prior: false` in `config/settings.yaml`; AGENTS.md rule 2
now forbids all game geometry (navmesh included). Not even offline scoring: removed completely.

To do (agent, on agent/vision-nav, one commit per item, full pytest after each):
1. Remove the navmesh from the planner: the `prior` code path in `navigation/dstar_lite.py`
   (prior costs, `cost_prior_blocked`, `hole_relax_m`, holes/"goal in navmesh hole" handling),
   `_navmesh_prior` and the `prior=` plumbing in `runner.py`, the `navmesh_prior*` settings.
2. Delete `navigation/navmesh.py`, `scripts/build_navmesh_priors.py`, `data/navmesh_priors/`
   (git rm; the raw dumps under `paths.navmesh_dir` stay on disk, untouched, just unused), and
   their tests (`tests/test_navmesh.py`, navmesh cases elsewhere). `scripts/level_route.py` plans
   over the raw navmesh dumps: remove it too, and anything that calls it (grep `level_route`,
   `navmesh`).
3. DONE (Marc, 28 Nov: "keep a clear path so the bot can build up a memory of where it's been"):
   `navigation.map_only_when_stuck: false`. Every walked cell is recorded CLEAR again, and slides
   along a wall mark the cells beside them BLOCKED. Contact marks beat vision. Watch the first runs
   for walls wrongly cleared (`scripts/clear_marks.py` undoes marks; journal it).
4. Keep the hand-made indoor workarounds (recorded walks, `entrance` points) until vision handles
   that building; retire them one by one with evidence.

## Later, not now

- **Look-around when stuck:** spin + multi-view reconstruction (VGGT / MASt3R, off the shelf,
  loaded only when stuck), checked against the HUD and fused into the same grid. Capture (c)
  is its first test data.
- NPC bumps as temporary (SUSPECT that fades).
- 1 m D* cells near buildings.
- The 27B only gets involved after repeated look-around failures. Stuck recovery is a reflex:
  plain scripts, no LLM.
