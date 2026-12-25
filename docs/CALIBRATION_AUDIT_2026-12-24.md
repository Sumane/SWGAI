# Calibration audit, 24 Dec 2026

Marc's ask: go through the code for numbers and assumptions that were right once and are then trusted
forever, like the slow hill that got mapped as a wall. "Measured" = tested against logs, the live game or
the real code today. "Read" = found by reading, not tested.

Last update 25 Dec, 06:30 Marc's time: the night's findings are A22 to A50, what isn't solid yet stands near the end.

18:30 (PC time), after the big test: Corellia > Naboo > Rori > Naboo > Corellia > Yavin 4, all on
foot and by shuttle, tickets bought by the bot, no admin commands. 16:45 to 18:22, with stops for fixes.
That one needed fixes in between; the trips after it did not (see "The evening and the night").

## The live numbers (new character, Coronet plaza, 24 Dec)

| What | Measured | The code assumed |
|---|---|---|
| Turn rate, number pad 4 / 6 (turns the camera; he runs where it points) | 43 deg/s running and standing, 6.8 m circle | 42 standing, 100 running |
| Turn rate, number pad 1 / 3 (turns the character) | 345 deg/s: a full circle in 1.03 s | 42 |
| Running speed | 5.1 m/s | 5.8 |
| Short taps on FORWARD | 0.4 s = 1.0 m, 0.8 s = 1.4 to 2.2 m, 1.0 s = 3.6 m, 1.4 s = about 6 m | seconds x speed |
| Coordinates after letting go | final after up to 0.97 s | at once |
| Fares (server's table, and the cash agrees) | Corellia-Naboo 500, Naboo-Rori 300, Corellia-Yavin 4 3000, Yavin 4-Corellia 1750 | |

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

### Found in the evening and the night (18:30 to 06:15 Marc's time, 25 Dec)

| # | Assumption | What happened | Fix |
|---|---|---|---|
| A22 | He must stand at one exact metre to buy or board | Minutes of hopping round it | Anywhere within reach: 8 m of any ticket terminal, 25 m of the shuttle |
| A23 | Every port is new ground | 15 of 16 starports are one building, all outposts another, all shuttleports a third | What he walked or bumped in one counts in the others (`navigation/twins.py`; his own map only, no game files) |
| A24 | Known and unknown ground just differ in price | He explored where he had already walked | A known way is taken unless it is 6x longer. If it stops short of the goal: along it as far as it goes, then explore |
| A25 | Standing still while FORWARD is down = blocked | 24 of 96 simulated walks over an empty field had bumps | Only the time he can really move counts. 0 of 96 |
| A26 | The arrow on the panel belongs to this waypoint | An old waypoint's row turned him round five times | Rows of waypoints he set earlier are recognised and ignored |
| A27 | Loading what he saw on a planet is quick | Theed and Keren in one map: he went over the 9 million square metres in between, 11.5 minutes standing still | Only the pieces that exist: 2 s |
| A28 | Planning is quick | 13 s for 180 m of new ground (sandbox), and at 260 m no route at all | Ground where nothing ever happened isn't worked out cell by cell, and new ground is planned 80 m at a time. 0.4 s. Checked: 0 of 400,000 prices differ |
| A29 | His track is where he can walk | It is one metre wide. On the way back he copied every zigzag in 1 m hops, 35 m in 40 s | A straight line may run 2 m beside it where he never bumped into anything (simulated: 310 to 135 s) |
| A30 | A badge is at its coordinates | The theatre stands in the middle of its own circle; he was inside it and went on looking for the middle | Stops at 85% of the radius and reads the chat |
| A31 | The cross on the waypoint panel deletes a row | It closes the whole panel. Three flights and a badge without a compass | Not clicked any more; he checks that rows show, and switches the panel back on (its tab had been read as "hisc") |
| A32 | Looking round every 12 to 16 m pays | 59% of the first badge walks went into it, and what he saw as wall wasn't used | Only at the start and after a bump, and walls he sees count as a warning on ground he never walked (see the badge table; one setting: `vision.scan.step_mode`) |
| A34 | A walk ends where it was aimed | The shuttle took him while he was walking to the other side of the pad, and he spent 3 minutes in Keren on the way to a spot in Coronet | A jump of 400 m ends the walk; and where he can board he waits instead of walking off |
| A35 | ESC closes the options window | It also cancels what was just ticked, so the waypoint panel stayed off | "Done" is clicked, where it was measured if it can't be read |
| A33 | A try that hangs ends some time | trip.py waited 25 minutes | Stopped after 9 minutes without output, and the log says where it hung |
| A36 | A waypoint in the datapad is found by its label | A long name is on two lines there. He found badge_theed_falls_bottom by the second ("bott"), the box asked for "badge_...", and four starts stopped before the first step | What the box says it destroys decides; only his own waypoints may go |
| A37 | Three equal position readings are true | Standing still, every picture is the same: -4670 was read as 4671 three times (bright falls behind the minus sign) and the walk ended as "a shuttle has taken him" | If only one of the two numbers jumps it has to hold for 10 s |
| A38 | Where he has walked is on the map | Only what he crossed without a stop. Hops start from standing, so 14 to 40% of every first walk was missing, and minutes later it was "no way he knows, exploring". Of five first walks last night NONE had a way back | When he arrives, the way he came (without its loops) is written down. `tools/remember_ways.py` did it for the walks before: all five have a way back now |
| A39 | The second bump into a cell makes it a wall | Not since 2 Dec: on ground he had walked it stayed "1st bump" forever, and the old steps outweighed it. Simulator: the same step 12 times, then "trapped" | The same cell stopping him twice counts in full, until he gets through |
| A40 | Each gap in a wall is worth a try | Theed, 90 m of wall at 45 degrees: 16 bumps in 13 minutes, one gap of 5 m after the other | Between bumps into one long wall there's probably more wall, the surer the more bumps (`line`). Not inside ports |
| A41 | A mission's place has to be found out on the way | 15 minutes until he knew it to 2 m, and no looks round at all until then ("no compass": 14 of 14 skipped) | The terminal says "189 m to the E", the panel says how far it is from here: two circles and a direction. On last night's numbers right to 1 m, at once |
| A42 | The panel's distance is right when it's read twice | "189m" read as 1898, twice (the arrow beside it as an 8), and he went to fly across town | Checked against what the terminal said |
| A43 | A flight moves him more than 300 m | Theed Spaceport to Shuttle B is 230 m: he landed, nobody noticed, and he walked back. 18 pairs of ports are that close | Out of where he stood and at the far end = flown |
| A44 | The target bar can be read | 3 m from the mission terminal "(3m)" read as "(&m)" over pink marble, and the delivery ended with "not reached" | Turn a little and read again; else his own measuring counts |
| A45 | An anomaly folder holds that run's pictures | Every one took along 150 pictures since 7 November, 60 MB a time, on a disk with 2 GB left | Only the last half hour's |
| A46 | A picture on the screen means the game is running | 02:47, the client crashed on the way to the shuttle. Its last picture stayed up with the coordinates on it, and he "walked" against it for five minutes, nine bumps on the map | The same picture to the pixel for 12 s = crashed. The bumps since then come off the map again, the dead client is closed, the game started, the held mission carried on with |
| A47 | A 1 m step that didn't move him was a wall | After a turn 31% of them do nothing, of 2 m steps 9%: he hadn't got going yet. On an avenue he had walked three times that wrote "blocked" to the south, west and east of one spot, and he then ran across it | The same step again, 0.35 s longer, before anything is written down |
| A48 | A walk starts where its record starts | The last steps up to somebody, the talk and the first 2 s of the next walk were on no record, so every walk of a delivery was an island. Way back to the mission terminal: 292 m through an alley he knew instead of the 190 m he had just come | What lies between two walks belongs to the next one's track, and a known way may have holes (25 m at most) |
| A49 | A mission that can't be seen in the datapad is gone | The datapad didn't open (the client was dead), and a mission already picked up was dropped | He looks twice, then carries on with it |
| A50 | The way he faces has to be worked out | From key times, steps, a 45-degree arrow. The ring round the radar turns with him (triangle = north) and nothing read it. Against it the reckoned heading was up to 100 degrees off on 24 Dec 18:02, about 150 with the dead turn keys (12:12), and in Kaadara (25 Dec 04:10) 6 degrees in the middle, 34 at worst, in 21 pictures | `perception/radar.py`: read off every picture, 0.3 ms, to about 2 degrees. 150 pictures read (75 of them made the template; the 21 from Kaadara are new to it), 11 refused, most of them login screens. Turns end when the radar says so. **Written and tested offline; not yet run live** |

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

### Trips without a fix in between (evening and night)

| Trip | Legs | Result |
|---|---|---|
| silky_trip: Dearic, Coronet, Mos Eisley, Theed, Coronet (from Yavin 4) | 6 | All arrived, 43 min; one leg needed 3 tries (an old ticket opened a list) |
| twin_trip: Nashal, Coronet, Bestine, Keren, Restuss, Moenia, Coronet; four ports never seen | 7 | All arrived, 37 min; one stop, A27 |
| badge_trip: 10 flights and 6 badges, 5 planets | 16 | All 16 on the first try, 105 min, 6 of 6 badges |

### Deliveries (`go.py deliver`, `--count N` for a loop)

| Mission | Paid | Time | Notes |
|---|---|---|---|
| Into the hot zone (Theed) | 84 cr | 15 min for the last try | Four tries: A41 to A44 were found on it |
| Hand-carry vital software (Theed) | 79 cr | 9 min | First one straight through |
| Illegal activity? (Theed) | 73 cr | 12 min | |
| Illegal activity? (Theed to near Shuttle C) | (190) | | Picked up; the client crashed on the way (A46), then dropped (A49) |
| Secret passcodes (Theed to Kaadara, 10 km) | (1,076) | | Picked up, flown there, 190 m short when the run was stopped at 04:15 GMT; still held |

Short missions pay about 80 credits for 10 minutes. The list also has 1,000 to 4,000 credit ones that end in another city.
The goal (10 in a row, unattended) is not reached: 3 done.

### Badges (`go.py badge <key>`, earned = the game's chat says so)

| Badge | Straight line | Whole try | Looks round | Stuck |
|---|---|---|---|---|
| Crystal fountain, Bela Vistal (a plaza with a railing round it) | 181 m | 578 s | 16 | 4 |
| Outdoor theatre, Vreni Island | 231 m | 735 s | 25 | 4 |
| Imperial outpost, Talus (no compass, A31) | 76 m | 220 s | | |
| *from here on: looks round only after a bump, A32* | | | | |
| Rebel outpost, Rori (a long wall across the way) | 101 m | 278 s | 4 | 5 |
| Top of the falls, Dee'ja Peak (nothing in the way) | 178 m | 134 s | 1 | 0 |
| Bottom of the falls, Theed (over the cliff, 216 m down) | 263 m | 672 s | 9 | 11 |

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

## Not solid yet

- New ground. In known places he arrives, slowly (about 1.3 m/s of a possible 5). In places he has never seen he still loses minutes at
  walls: Theed 01:24 (15 minutes, gave up), Kaadara 04:10 (45 m closer in 4.5 minutes).
- Crash recovery, the compass, the talk with choices and the window tour are written and tested offline only.

## Next

1. The compass live, on the held mission. Then the benchmark: 20 legs in Theed (`scripts/trip.py --go-on`, `tools/legs.py`), 18 must
   arrive with a median of 2 stops.
2. Ten deliveries in a row unattended, credits per hour (CAPABILITIES P8).
3. Seeing while he runs (`map_while_moving`, off since 28 Nov because the heading was too noisy; with the compass it isn't).
4. The radar also shows who is around, with red rings on some: a first eye for threats (C1).
5. Conversations with choices (N2): needs a first picture of the window. Theed has no junk dealer; a trainer instead.
6. The HUD-reading models.
