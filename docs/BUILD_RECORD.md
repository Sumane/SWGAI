# JedAI build record

Everything that has been built, why, what it did in the game, and what was learned. Marc, 26 Dec 2026: "ensure EVERYTHING we build gets
recorded, including ideas and strategies". Ideas, strategies and decisions: `IDEAS_AND_STRATEGIES.md`.

**Keeping it:** whoever builds something adds its line the same day: what, why, result in the game (or "not seen live"), commit. Things that
failed or were switched off stay in, with the reason. Newest at the bottom of each table. Copies: this project, and `docs/` in the repo.
Older history (before 24 Dec): `REORGANISATION.md`, `VISION_NAV_PLAN.md`, `NAV_STATUS_*`, `CALIBRATION_AUDIT_2026-12-24.md`, `STEP_PRICES.md`.

## 1. What the bot can do (skills, `scripts/go.py`)

| Command | What | State on 26 Dec |
|---|---|---|
| boot | start the game, log in, enter the world, start again after a crash | works |
| travel | shuttle and starship, ticket, boarding | works; from another planet only to a STARPORT (to a shuttleport the server says nothing) |
| find / talk | nearest terminal or person of a kind; look at what he offers | works |
| mission / deliver --count N | take a delivery, fetch, bring, get paid; other cities by shuttle | works: 38 paid; 13 in a row; ten in one run with two lost |
| goto / badge | walk to a place; badge in a city; `--wild` one trip outside | six easy badges; the wild one is being tried |
| recover | clone and walk out | works in Theed; elsewhere he finds his own way out |
| observe / radar / tour | one look, written down | works |
| tend (support character) | first aid on a friend | works: health 71% to 100% in 12 casts, 26 Dec 04:54 |
| frog (support character) | picks lines in the blue frog's windows | works: Cella learned Novice Medic, 26 Dec 03:27 |

## 2. Packages

| Package | Commit | What and why | Result |
|---|---|---|---|
| n50 to n52 | 5480335 | step prices measured from his own walks (price = 1 + 24 x odds of failing); planned against walked route; turning with the mouse | in use |
| n53 | 3803081 | metres, arrow and coordinates read off the pixels, exactly or not at all | 24 m had been read as 1, 74 as 774; never since |
| n54, n54b | b31c1e0, 600e26f | a terminal behind a wall: D* goes round instead of pushing | works |
| n55 | 8dfff74 | the mission's row on the panel; first notes of red-ringed dots and health | works |
| n56 | 4b35c2d | a mission counts only when its waypoint goes | works |
| n57 | 2017d27 | the target's distance off the pixels; TAB through the people | distance works; TAB found nobody in 70 tries, off since n72 |
| n58 | 557e819 | closes an open chat line; waits while the PC is busy | works; n62 found ESC, not Enter, closes it |
| n59 to n61 | 33e4cd0 | waypoint "jumped" only if more than he walked; talks before following; Command Browser shut; a room he bumped about in gets dearer | works |
| n62 | 5ac3657 | runs back when hurt, remembers where he was attacked | worked, but could not save him from two nightspiders (9 seconds) |
| n63 | 7eeb1ac | waits for a quiet PC at most 3 minutes | works |
| n64 | 47a172f | feels along walls (`feel_walls`) | on; simulator 12 to 22% quicker round buildings, 9% slower in the open; not measured live |
| n65 | 5579289 | gives up a mission that leads to where he was attacked | not attacked since |
| n66 | 7f69434 | Keren's walk into the starport laid over the 13 ports built alike | in use |
| n67, n68 | 1c2521a | a mission's row is orange, his own are blue; tend and frog, locked to support characters | ended false failures from his own waypoints |
| n69 | 28e63bb | paid deliveries no longer logged as failures (garbled reward line, vanishing row, datapad as last word) | no false failure of that kind since |
| n70 | e1399b9 | the pay: list, details and chat compared | 374 had been 57 |
| n71, n72 | 90221e3 | exact line in long lists; names found by their white pixels ("Iki") | names like "Ke-Ea" were dropped: fixed in n74 |
| n73 | 58c9579 | the frog's small text read three times enlarged | works |
| (agent) | 35ca43a | a waypoint name over two lines in the datapad read enlarged | works |
| n74 | c1a6dc0 | "Ke-Ea", "Ko-Stafe", "Ex"; a destination closer than 30 m | in; deliveries ended before it was measured |
| n75 | 566af05 | `badge --wild`: one trip out of town, only on Marc's word | in use |
| n76 | aff704e | keeps clear of red rings on the radar (`flee.Wary`, `Navigator.steer_clear`) | simulator: near 36 mobs without it, 2 with. Live: shied at a townsman in Bestine |
| n77 | 26 Dec, 07:25 | red rings within 300 m of a port don't count | no more shying in town; not yet seen outside |
| n78 | 4f99231, 26 Dec 08:17 | out of the starport by its door: `port_around`, `leave_port` (to the terminal, then the recorded way in backwards, through the door, ten metres clear); `Wary(blocks=...)` makes the building just left dear ground | bens_hut_1e, 26 Dec |
| (agent) | 26 Dec, 08:50 | `docs/SKILLS_AND_ARMOUR.md` (Claude 155 A): whole damage-taken order, Tatooine enemy table, encumbrance vs pools, dismount, novices — every number tagged SRC/WHY/REASON/VERIFY | sent to Claude (139); [VERIFY] list needs in-game reads |

## 3. Learned the hard way

- A counter that says "failed" is a claim: two "failed" deliveries had been paid (deliver_26 and 27). Look at the chat and the pictures first.
- What a test makes up can hide the fault (the agent's frog test gave full-screen boxes for an enlarged cut-out).
- Heavy work on the PC during a run ruins the run. Memory is full with the model loaded: two games only for short spells.
- A rule meant for outside must know where outside begins (n76). A time limit can stop the very thing being tested (bens_hut_1c).
- The best of the day went into making the bot see what was already on the screen, not into steering.

## 4. Where things are

Code: `~/dev/SWGAI`, branch `agent/vision-nav`, commits on the PC only (nothing pushed). Every package also lies in
`data/live/agent/nNN.tgz`, every message in `data/live/agent/mailbox/`, the agent's diary in `data/live/agent/journal.md`, each walk in
`data/debug_logs/<date_time>_<target>/`, evidence of failures in `data/live/anomalies/`. Claude's simulator and tools: `data/live/claude/`.
The port relay `tools/port_relay.py` (untracked, started 26 Dec 08:01) bridges the PC's Tailscale address — UDP 44453/44462/44463 and TCP 44455 —
to the server's loopback, so a client on the tailnet can reach the game without any funnel or router port. Stop: `pkill -f port_relay.py`.
