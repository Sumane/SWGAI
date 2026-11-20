# G1: easy exploration badges inside city limits (20 Nov 2026)

G1 needs **5 "easy" exploration badges**. Hard rule: stay in cities, no combat — so
first the badges that sit inside a city navmesh, reachable with city navigation and
shuttles only.

## Method

- **Categories** (which badges are easy / Jedi / dangerous): SWG Restoration wiki,
  "Badges" page (fetched 20 Nov, saved at `data/live/g1_wiki_swgr_badges.txt`). The
  page lists three exploration sets: *Jedi Exploration Badge Collection* (the 3 Jedi
  badges), *Dangerous Exploration Badges*, and per-planet *General Exploration
  Badges* — the general ones are the "easy" set G1 needs.
- **City vs wilderness**: `scripts/badge_city_check.py` (20 Nov) cross-references the
  45 badge coordinates in `jedai/data/world_points.json` against the Core3 navmesh
  dumps (`paths.navmesh_dir`). Inside a `*_city_*` mesh = city; inside a
  `*_region_*` mesh = a small POI pocket (technically outside city limits); otherwise
  wilderness. Output: `data/live/badge_city_check.out`.

## The three sets (of our 45 badges)

**Jedi (G2 — 3 required):** Ben Kenobi's Old Home (Tatooine, id 12), Hidden Temple of
Exar Kun (Yavin IV, id 23), Ruined Jedi Temple (Dantooine, id 30).

**Dangerous (G3 — 2 of 5 required):** Pool Beneath Fort Tusken (Tatooine 13), Krayt
Dragon skeleton (Tatooine 14), Sarlaac pit (Tatooine 16), Krayt graveyard (Tatooine
18), Lesser Sarlaac of Dathomir (Dathomir 26). All wilderness — blocked until C1
(threat avoidance) exists.

**Easy/general:** the other 37 (per-planet general exploration badges).

## Easy badges inside city meshes (navmesh check)

| # | Planet | Badge (key) | id | x, z | City mesh |
|---|---|---|---|---|---|
| 1 | Naboo | Theed Falls bottom (`theed_falls_bottom`) | 75 | -4614, 4261 | `naboo_city_theed` |
| 2 | Naboo | Dee'ja Falls top (`deeja_falls_top`) | 76 | 5161, -1627 | `naboo_city_deeja_peak` |
| 3 | Corellia | Bela Vistal fountain (`bela_vistal_fountain`) | 81 | 6767, -5617 | `corellia_city_bela_vistal` |
| 4 | Corellia | Tyrena theater (`tyrena_theater`) | 80 | -5418, -6248 | `corellia_city_vreni_island` |
| 5 | Talus | Imperial base (`imp_base`) | 91 | -2185, 2383 | `talus_city_talus_imperial_outpost` |
| 6 | Lok | Imperial outpost (`imp_outpost`) | 98 | -1814, -3086 | `lok_city_lok_imperial_outpost` |
| 7 | Rori | Rebel outpost (`rebel_outpost`) | 95 | 3664, -6501 | `rori_city_sdungeon_rebel_outpost` |

Borderline (inside a *region* mesh, not a city — POI pockets, use only if needed):
Endor Ewok tree village (86), Endor lake village (87), Rori imperial camp (96, sdungeon
mesh), Rori hyperdrive facility (97).

Everything else is wilderness (hundreds to thousands of metres from the nearest
mesh) and needs C1.

## Status (20 Nov)

2 of 5 done: **Theed Falls bottom** was already earned 7 Nov (the Theed Falls run;
`badges` table in `data/harness/world_state.db`, earned timestamp). Re-visited 20 Nov
13:06 (goto ok, 5 m from center) — no new chat line, as expected. **Dee'ja Falls top**
earned 20 Nov 16:00 (travel to Dee'ja Peak Shuttleport, goto 5161 -1627, 5.4 m from
center) — chat line: *"[Detail] You have received a new badge (location: The head of the
falls at Dee'ja Peak)!"* (the wiki's expected wording was wrong; the real line is the
generic "received a new badge" with the location).

## Visit order (character starts on Naboo, Theed)

1. ~~**Theed Falls bottom**~~ (Naboo, Theed) — **earned 7 Nov**.
2. ~~**Dee'ja Falls top**~~ (Naboo, Dee'ja Peak) — **earned 20 Nov** (see Status).
3. **Corellia trip**: Bela Vistal fountain + Tyrena theater — two easy badges on one
   planet trip (needs an interplanetary shuttle from a Naboo starport: Theed Spaceport
   or Keren Starport — Dee'ja Peak Shuttleport is intra-Naboo only).
4. Talus or Lok imperial POIs if #2–3 fall short (2 more available).

Badge radii are 10 m on Naboo/Lok/Tatooine/Rori and 30 m on Corellia/Talus/Dathomir/
Dantooine/Endor/Yavin IV (`world_points.json`), so arriving within `--stop 5` of the
recorded coordinates is comfortably inside the trigger.

## Sources

- Wiki (categories, chat lines): SWG Restoration "Badges" page —
  `data/live/g1_wiki_swgr_badges.txt` (snapshot 20 Nov 2026).
- Coordinates: `jedai/data/world_points.json` (45 badges, 10 planets).
- City/region containment: Core3 navmesh dumps, `scripts/badge_city_check.py` →
  `data/live/badge_city_check.out`.
- G1 in-city assumption (Marc, 17 Nov): `docs/OBJECTIVES.md` §G1 — matches the
  Corellia examples there (Bela Vistal fountain, Tyrena theater).
