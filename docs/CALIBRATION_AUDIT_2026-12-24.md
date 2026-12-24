# Calibration audit, 24 Dec 2026

Marc's ask: go through the code for numbers and assumptions that were right once and are then trusted
forever, like the slow hill that got mapped as a wall. "Measured" = tested against logs, the live game or
the real code today. "Read" = found by reading, not tested.

Updated 18:30 (PC time) after the big test: Corellia > Naboo > Rori > Naboo > Corellia > Yavin 4, all on
foot and by shuttle, tickets bought by the bot, no admin commands. 16:45 to 18:22, with stops for fixes.
It has not yet been done in one go without a fix in between.

## The live numbers (new character, Coronet plaza, 24 Dec)

| What | Measured | The code assumed |
|---|---|---|
| Turn rate, number pad 4 / 6 (turns the camera; he runs where it points) | 43 deg/s running and standing, 6.8 m circle | 42 standing, 100 running |
| Turn rate, number pad 1 / 3 (turns the character) | 345 deg/s: a full circle in 1.03 s | 42 |
| Running speed | 5.1 m/s | 5.8 |
| Short taps on FORWARD | 0.4 s = 1.0 m, 0.8 s = 1.4 to 2.2 m, 1.0 s = 3.6 m, 1.4 s = about 6 m | seconds x speed |
| Coordinates after letting go | final after up to 0.97 s | at once |
| Fares, read from the chat | Corellia-Naboo 500, Naboo-Rori 300, Corellia-Yavin 4 2000 | 3000 for Yavin 4 |

`tools/turn_test.py` measures the first five again (plain, `--standing`, `--hops`, `--keys L,R`).

## A. Was wrong (measured)

| # | Assumption | What happened | Fix |
|---|---|---|---|
| A1 | LEFT / RIGHT turn the character | Key bindings differ per character. Two runs lost, 18 false bumps (removed) | `turn_check` (Marc's 90 deg idea) finds the keys, measures their rate, saves both (`data/harness/turn_keys.json`) |
| A2 | Under 8 m in 6 s = grinding along a wall | Of 71 stucks on 2 Dec only 16 were against something. All 71 were saved as walls | A clock that only runs while he drives |
| A3 | Slow ground is recognised | Only uphill. Flat or downhill at 1.4 m/s or less was called a wall | Slow, straight progress the intended way is not a wall |
| A4 | Speed under 10% for 3 ticks = stopped | Positions are whole metres, so slow walking read as 0 | Judged by time and distance |
| A5 | He turns at 100 deg/s while running | 43. Nothing closer than ~7 m to the side can be reached on the run: the orbiting | Next point under 8 m: stop, turn, run exactly that far |
| A6 | Heading = direction of the last 3 m | Turns didn't count until he had moved | Turns count at once, corrected by the track and the arrow |
| A7 | Moving = making progress | Sliding along a wall counted as moving, so the wall was never learned | The missing part of the step is a failed move into the wall |
| A8 | An unknown key name is harmless | It crashed the key controller, and the run carried on with dead keys | Reported; a run stops after 5 unanswered commands |
| A9 | Scans are needed every 16 m | 6 scans in a 251 s trip, 5 of them where they can't change the route | Skipped while the next 12 m is walked ground |

### Found during the trip

| # | Assumption | What happened | Fix |
|---|---|---|---|
| A10 | The heading is checked against the waypoint arrow | **That check had never run live.** It waited for a target estimate, and on a drive to a known place there isn't one. Its test faked that part. In Keren he walked 40 s facing 146 deg from where he thought | It runs whenever the target is known; the test no longer fakes it |
| A11 | A compass look that fails changes nothing | It had turned him up to 133 deg and nobody counted it | Every turn made there is counted. One misread arrow no longer ends the look |
| A12 | The panel row named like the target is the target | Every drive adds a row called route_port; with two terminal rows and one pad row he read the wrong arrow, and the new check believed it | The row must have the target's distance. Two that fit but point elsewhere: no arrow. One waypoint per drive |
| A13 | The first position reading is right | 1376 read as 11376 in Keren, so he thought he was still on Corellia | Beyond 8192 is impossible on any planet and is dropped; the first position needs 3 readings that agree |
| A14 | 6 s after boarding he has landed or he hasn't | The loading screen was slower: he stood on Naboo looking for the shuttle in Corellia's port | Landing is recognised at any later look (`_landed`) |
| A15 | Never tried = probably free | Coronet hall, x = -98: 20 passes along one side, 12 along the other, none across. He tried it cell by cell | `between`: often walked past on both sides, never through, costs up to two failed tries |
| A16 | A hop that got half-way is fine | Pushed sideways along a wall he still got "forward", so nothing was wrong: loops of minutes in Coronet | Pushed well sideways = failed. The same short hop missing twice = a wall |
| A17 | A failed step gets dearer, so he stops pressing it | Three old passes outweighed five fresh bumps | `w_now`: a hop that fails counts strongly in this run until it works. Only hops: a stop on the run is blamed on a guess |
| A18 | Navmesh decides if he is inside a port | It said "outside" just after landing in Keren, and he was sent out to the street door. It also broke the no-navmesh rule | Gone. Near the recorded walk he drives from where he is, with that walk in his map |
| A19 | "At the shuttle" = within 1.5 m of a walked spot | 2 minutes of hopping round it, when 12 m is enough | Stops as soon as he is surely in range |
| A20 | With a ticket he goes to the terminal first anyway | 100 m the wrong way, past the shuttle | Straight to the shuttle |
| A21 | Slow by the clock = slow ground | Marc's hill again, the other way round: hop, stop, look, turn, hop reads as 10 to 30% speed. 167 records of flat floor were saved as slow ground today, and in Coronet he started the hillside zig-zag in the hall (12 m off his route) | Only the time he runs counts. They were taken out with `tools/forget_slow.py`. Found after the trip: tested in the simulator, not live yet |

## B. Will break if something changes (read, not tested)

| # | Assumption | Breaks when | Check |
|---|---|---|---|
| B1 | Camera pitch is set by holding keys for fixed times (4.0 s down, 2.6 s up; the settings call 2.6 a guess) | Frame rate changes, or a key is missed | Compare the horizon with the calibrated one |
| B2 | Eye height from the old character | Different species or height | Walk 5 m, compare vision distance with the HUD |
| B4 | HUD boxes to ignore are fixed to one screen layout | New character, moved windows | Compare panel positions at boot |
| B5 | Default vehicle is the swoop (16 m/s) | Character has no swoop | Set the vehicle from measured speed |
| B7 | Pointer mode is on | Mouse-look: menu clicks turn the camera | Done at boot (`perception/mouse_mode.py`) |
| B8 | Waypoint distances are read correctly | An extra digit (153 for 13); mostly repaired | Compare with map distance at the start |
| B9 | Fixed step times in find (1.4 s) and travel (2.2 s, "13 m"; really about 10) | They land short | Harmless today: both read the position afterwards |

The HUD-reading models have not been audited.

## Live results

"Fell short" = a hop or step that didn't get where it was aimed. "Stuck" = he had to stop and turn away.

| Walk | Time | Metres | Fell short | Stuck |
|---|---|---|---|---|
| Baseline this afternoon, into Coronet starport | 251 s | | | 6, at one spot |
| New driving, same way | 162 s | | 14 | |
| Keren, landing to terminal, recorded walk in his map | 154 s, 181 s | 107, 118 | 3, 5 | 0, 0 |
| Rori, landing to terminal | 42 s | 10 | 0 | 0 |
| Coronet hall, out of the dead end to the terminal | 213 s | 183 | 13 | 0 |
| Coronet hall, from the south to the terminal, after A12 | 210 s | 111 | 5 | 0 |
| Coronet hall, terminal and round again, after A12 | 146 s | 145 | 2 | 0 |
| Coronet, terminal to shuttle, after A12 | 191 s | 154 | 15 | 3 |
| With the wrong arrow (A11, A12): Keren to shuttle twice, Coronet to shuttle | 372, 528, 479 s | | 33, 69, 90 | 2, 3, 2 |

About 0.7 m/s on average. Most of the time goes into turning (43 deg/s) and scanning (15 to 20 s each).

## Simulator results (24 trips each, learned Coronet map)

| | Arrived | Bumps |
|---|---|---|
| Before (22 Dec steering) | 24 | 14 |
| New driving, as measured live | 24 | 0 to 2 |
| New driving, worst case (slow start, 0.5 s HUD lag, turn rate 8% off) | 24 | 3 to 13 |

On an empty map he arrives 21 to 22 times of 24. That is still the weak spot.

The old city test had him run at 10.5 m/s on foot. At his real 5.1 m/s the final version needs 1,660 s for
its six cities, the version from this afternoon 2,430 s.

**Correction:** simulator numbers quoted before 24 Dec 16:00 were made with an empty map by mistake.

## Bumps in the map

Runs whose bumps came from a wrong heading are taken out with `tools/undo_bumps.py` (it backs up first):
the two with dead turn keys, 155700, and 180224, 172242 and 173616 (A11, A12).

## Next

1. The same trip in one go, without a fix in between. A20 and A21 haven't run live yet either.
2. Time: fewer scans, and faster turning (number pad 1 / 3 turns 8x as fast, but not exactly).
3. Section C, one start-of-run check: turn (done), moves the way he faces, speed, waypoint distance, panels, horizon.
4. Better exploring on unseen ground.
5. The HUD-reading models.

Where the time goes, six walks of 146 to 213 s: running 20 to 35 s, starting up 22 to 39 s, turning 22 to 49 s,
scanning 0 to 97 s, the rest mostly waiting for a steady position after each hop.
