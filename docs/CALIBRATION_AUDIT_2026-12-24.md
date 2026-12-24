# Calibration audit, 24 Dec 2026

Marc's ask: go through the code for numbers and assumptions that were right once and are then trusted
forever, like the slow hill that got mapped as a wall. "Measured" = tested against logs, the live game or
the real code today. "Read" = found by reading, not tested.

Updated 16:45 with the live measurements and what has been fixed. Everything marked "fixed" is written and
tested offline; the live comparison run is still to come.

## The live numbers (new character, Coronet plaza, 24 Dec)

| What | Measured | The code assumed |
|---|---|---|
| Turn rate, number pad 4 / 6 (turns the camera; he runs where it points) | 43 deg/s running and standing, 6.8 m circle | 42 standing, 100 running |
| Turn rate, number pad 1 / 3 (turns the character) | 345 deg/s: a full circle in 1.03 s | 42 |
| Running speed | 5.1 m/s | 5.8 |
| Short taps on FORWARD | 0.4 s = 1.0 m, 0.8 s = 1.4 to 2.2 m, 1.0 s = 3.6 m, 1.4 s = about 6 m | seconds x speed |
| Coordinates after letting go | final after up to 0.97 s | at once |

`tools/turn_test.py` measures all of these again (plain, `--standing`, `--hops`, `--keys L,R`).

## A. Was wrong (measured)

| # | Assumption | What happened | Fix |
|---|---|---|---|
| A1 | LEFT / RIGHT turn the character | Key bindings differ per character. The old one's arrows were bound to turning the camera; on a new character the arrows sidestep and the camera keys are number pad 4 / 6. Two runs lost, 18 false bumps (removed) | Fixed: `turn_check` (Marc's 90 deg idea) finds the keys, measures their rate and saves both for every skill (`data/harness/turn_keys.json`) |
| A2 | Under 8 m in 6 s = grinding along a wall | Of 71 stucks on 2 Dec, 42 came with under 2 of the last 6 s spent driving (turning, scanning), 8 while running freely in a circle, 5 slow, and only 16 against something. All 71 were saved as walls | Fixed: a clock that only runs while he drives |
| A3 | Slow ground is recognised | Only uphill. Flat or downhill at 1.4 m/s or less was called a wall after 5.5 s | Fixed: slow, straight progress the intended way is not a wall |
| A4 | Speed under 10% for 3 ticks = stopped | Positions are whole metres, so slow walking read as 0 | Fixed: judged by time and distance |
| A5 | He turns at 100 deg/s while running | 42 to 43. Every correction was 2.4x too small, and nothing closer than ~7 m to the side can be reached on the run: the orbiting | Fixed: on foot he stops, turns and runs exactly that far when the next point is under 8 m away |
| A6 | Heading = direction of the last 3 m | Turns didn't count until he had moved: in the simulator over 30 deg wrong a quarter of the time | Fixed: turns count at once, corrected by the track and the arrow. Now about 5 deg, never over 30 |
| A7 | Moving = making progress | Sliding along a wall counted as moving, so the wall was never learned | Fixed: the missing part of the step is a failed move into the wall |
| A8 | An unknown key name is harmless | It crashed the key controller, and the run carried on with dead keys | Fixed: reported, and a run stops after 5 unanswered commands |
| A9 | Scans are needed every 16 m | 6 scans (10 to 36 s each) in a 251 s trip, 5 of them on ground he had already walked, where scans can't change the route | Fixed: skipped while the next 12 m is walked ground |

## B. Will break if something changes (read, not tested)

| # | Assumption | Breaks when | Check |
|---|---|---|---|
| B1 | Camera pitch is set by holding keys for fixed times (4.0 s down, 2.6 s up; the settings call 2.6 a guess) | Frame rate changes, or a key is missed | Compare the horizon with the calibrated one |
| B2 | Eye height from the old character | Different species or height | Walk 5 m, compare vision distance with the HUD |
| B4 | HUD boxes to ignore are fixed to one screen layout | New character, moved windows | Compare panel positions at boot |
| B5 | Default vehicle is the swoop (16 m/s) | Character has no swoop: stop, arrival and bump rules use the wrong speed | Set the vehicle from measured speed |
| B7 | Pointer mode is on | Mouse-look: menu clicks turn the camera | Done at boot (`perception/mouse_mode.py`) |
| B8 | Waypoint distances are read correctly | An extra digit (153 for 13); mostly repaired | Compare with map distance at the start |
| B9 | Fixed step times in find (1.4 s) and travel (2.2 s, "13 m"; really about 10) | They land short | Harmless today: both read the position afterwards |

Datapad, travel, mission, deliver, find and recover otherwise read the same turn setting (now measured) and
place clicks relative to things they have read on screen, scaled to the window. The HUD-reading models have
not been audited.

## The evidence map

The map holds about 2,070 recorded bumps for Corellia at 1 m, many from the old stuck rule (A2). In the
simulator, removing the ones on ground he has also walked across changed little, so nothing has been removed.

## Simulator results (24 trips each, learned Coronet map)

| | Arrived | Bumps | Time |
|---|---|---|---|
| Before (22 Dec steering) | 24 | 14 | 1387 s |
| New driving, start-up delay as measured live | 24 | 1 | 1378 s |
| New driving, worst case (slow start, 0.5 s HUD lag, turn rate 8% off) | 24 | 3 | 1570 s |

On an empty map (a place he has never seen) the new driving arrives 20 to 23 times of 24, the old one 21.
That is the weak spot. The simulator has no vision, which should help there in the real game.

**Correction:** simulator numbers quoted before 24 Dec 16:00 were made with an empty map by mistake (the
planet was set in the wrong place). They describe a first visit, not a known city.

## Next

1. Live comparison run (same trip as the 14:02 baseline: 251 s in, 6 bumps at one spot).
2. Section C, one start-of-run check: turn (done), moves the way he faces, speed, waypoint distance, panels, horizon.
3. Better exploring on unseen ground.
