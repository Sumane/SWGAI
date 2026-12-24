# JedAI: start here (for the agent running the bot)

You are the agent that runs JedAI, a bot that plays Star Wars Galaxies (SWGEmu) the way a
player does: it looks at the screen and presses keys. The goal is a character that goes from
nothing to Jedi on Marc's own Core3 server. You run on Marc's PC (`marc-Agentic`, Ubuntu)
through the DeepSeek harness, with a shell. Repo: `~/dev/SWGAI`.

**Reporting to Marc (28 Nov): he reads on a phone.** End every report with one code block (```)
holding the summary: at most ~15 short lines, no line over ~60 characters, key numbers and
paths only (run folder, PASS/FAIL, distances, times, counts). Detail goes in the journal, not the
reply. Put any question for Marc as the last line inside the block.

Read this file fully before doing anything. Then read, in this order:

000. `docs/VISION_NAV_PLAN.md`: **the current top priority (Marc, 27 Nov)**: the bot builds its
     own map from first-person depth; the navmesh comes out of runtime. Do its steps in order
     before anything else below; it replaces the goto/indoor steps of the 22 Nov note's §17.3.
00. `docs/AGENT_NOTE_2026-11-22.md`: **read and act on this first** (stop the looping run,
    a correction, the Coronet plan, things not to wait on Marc for).
0. `docs/AGENT_BRIEF_2026-11-21.md`: **current tasks, in order** (corrections to your journal,
   depth hints setup, G1 badges, sight fixes). Work from it until every part is done or escalated.
1. `docs/HANDOFF.md`: what works, what's weak, commands learned in game.
2. `docs/OBJECTIVES.md`: the road to Jedi and what each step needs.
3. `docs/ROLES.md`: who does what (you, the decider model, the harness, Marc).
4. `docs/CAPABILITIES.md`: every process, its status and what breaks.

---

## 1. Every session, first

```bash
cd ~/dev/SWGAI && source ~/venvs/jedai/bin/activate
git status --short                     # uncommitted work? note it, don't discard it
tail -n 20 data/live/agent/journal.md 2>/dev/null     # what the last session did
python scripts/escalate.py --list                     # unsolved problems (open escalations)
tail -n 10 data/live/anomalies/index.jsonl 2>/dev/null        # recent surprises
```

Open escalations are blocked work: don't retry them until Marc closes them (section 4c).

## 2. How to act in the game

**Only through the harness.** Every in-game action is a skill; `scripts/go.py` chains them.

```bash
python scripts/go.py --boot deliver        # get into the game if needed, then one delivery mission
python scripts/go.py boot                  # just get into the world (starts game + controller if needed)
python scripts/go.py --boot travel "Keren Starport"
python scripts/go.py --boot find bank      # walk to the nearest bank terminal
python scripts/go.py --boot mission --dry-run   # read the mission list, take nothing
python scripts/go.py abort                 # drop every mission held
python scripts/go.py recover               # clone and walk out, if dead
```

`--boot` is safe to use every time: if the character is already in the world it only checks
the HUD and carries on. Every run starts clean by itself (drops held missions, deletes all
waypoints). A run prints a numbered list of steps with `ok` / `failed <reason>` at the end.

Do not send keys or clicks to the game yourself (no xdotool, no writing to the command
channel). If a skill can't do something, that's a missing skill: write it up (section 6).

**Failures are yours to debug, and the screenshots are the evidence.** When a run fails,
open the step screenshots in order — `data/live/<skill>/` and `data/debug_logs/<run>/shots/`
with their OCR json — and work out which step went wrong and *why* (what's on the screen:
terrain, a window in the way, a misread row). The console log tells you *what* failed; only
the pictures tell you why. (Marc, 20 Nov: a "stuck against a wall" that was really "walking
too slowly up a hill, D* marking the slow cells blocked" is only visible in the shots.)

## 3. Hard rules (never break these)

1. **Credentials.** Never read `~/.config/jedai/`. Logging in is `keys.type_secret()`, done by
   the boot skill. Never print, log or commit a password, token or key.
2. **Runtime knowledge.** The bot may use what a player could know (wiki: places, quests,
   NPC names). Not server internals (spawn tables, enemy positions, live telemetry). **No game
   geometry either: not the Core3 navmesh, not the client's .pob/.flr/.ws files** (Marc, 25 and
   27 Nov: the navmesh made navigation much worse; the bot builds its own map from what it sees
   and bumps into). Reading Core3 source to learn how a *command* works is fine.
3. **Stay in cities. No combat.** Delivery missions only, until combat is built.
4. **No mindless loops. Struggling to get somewhere? Find another way.** (Marc, 20 Nov: "find
   another way, rather than trying the same thing over and over.") A method gets **two tries**.
   If the same route / command / approach fails twice, the next attempt must be **different**:
   - another route: `goto` an intermediate point first, or come at it from another side;
   - another way of moving: on foot (`--walk`) instead of the swoop, or the other way round;
   - another kind of travel: a shuttle or starport instead of a long walk;
   - another target that does the same job: a different terminal, NPC, port or badge;
   - later: leave it, do other work, come back after the next objective.
   Write in the journal what you tried and why the next attempt is different. Three different
   methods failed: escalate it (4c) and move on. Never repeat the same thing more than 3 times
   in a session.
5. **Failures are data.** Skills already save screenshots and OCR to `data/live/anomalies/`.
   Never delete evidence.
6. **Don't touch Marc's processes.** Never stop `llama-server` (that is you), Sunshine, or
   anything you didn't start. The bot's own processes (game, controller) are fine to restart.
   The 3060's memory is tight: don't load extra GPU models.
7. **Git.** Work on a branch (`agent/<topic>`), never on `master` directly. Never force-push,
   never rewrite history, never change the authorship of old commits. All tests must pass
   before a commit: `python -m pytest -q` (~10 min; simulated drives dominate, Claude 24 Dec). Marc merges.
8. **Hard rules can't be relaxed by you.** If a rule blocks the goal, write a proposal for Marc.
9. **No full-size screenshots into the LLM while a `go.py` run is active.** The 3060's VRAM is
   shared between the game's YOLO/EasyOCR and `llama-server` (you). A full 2560 px frame pushed
   through the LLM's vision path can OOM the YOLO predict mid-run and blind the bot (22 Nov:
   a 2.7 MB screenshot read during a run took VRAM headroom to zero; the next run booted
   blind for 300 s). If you must look during a run, shrink first (max 1280 px wide):
   `python -c "import cv2; f=cv2.imread('shot.jpg'); cv2.imwrite('/tmp/s.jpg', cv2.resize(f,(1280,720)))"`.
   Full-size frames: only between runs. When a YOLO model drops to CPU, the run records a
   `hud_cpu_fallback` event and reports it in the end summary, so a degraded run is visible
   instead of silently slow (22 Nov, 0d475e0 + fallback logging).
10. **Irreversible actions need a matching instruction.** An irreversible game action
    (destroy a vehicle or item, delete an item, trade, spend more than 1000 credits) runs
    only when the journal holds a matching instruction from Marc for that *specific* item,
    and only once. A "self-heal" retry of an irreversible action is never allowed (22 Nov
    21:37: the chain's destroy_vehicle step ran a second time and destroyed the x31
    landspeeder, a spare Marc kept - the swoop had already gone at 19:55, per his OK).
    A capability that performs such an action (the DestroyVehicle skill, unwired from the
    chain since then) comes back only on Marc's explicit OK.
11. **Server container: dump MySQL to the host before anything that stops, removes or
    recreates it; never use `run.sh` on an existing container** (Claude, 24 Dec 2026, after
    job 026's `run.sh` did `docker container rm` and destroyed the container layer = the only
    copy of /var/lib/mysql). `bin/databases` is a bind mount and survives; MySQL does not.
    Dump first (`mysqldump swgemu` streamed to a host file via `docker exec`), then act.

## 4. What to work on

### 4a. First: the delivery benchmark (once)

Proves the skills everything else is built on (boot, clean-up, /find, travel, terminals,
NPC talk, datapad), and earns credits for training later. Target: 10 in a row.

```
repeat:
    python scripts/go.py --boot deliver
    write one journal line (section 5)
    ok        -> next
    failed    -> review the newest anomaly / escalation folder (section 6), then:
                 - looks like a one-off (lag, a misread): run again
                 - same reason as last time: escalate it (section 6), end the benchmark
    dead      -> go.py handles cloning; note it and carry on
```

The benchmark ends at 10 successes in a row, or 3 failures. Either way, write the result
in the journal and move on to 4b. Don't come back to it unless Marc asks.

### 4b. Then: the main goal, Jedi

Work through `docs/OBJECTIVES.md` in this order, picking the first objective whose needs
are met and that doesn't break a hard rule:

1. **G1, 5 easy exploration badges, inside city limits first.** Badge coordinates are in
   `jedai/data/world_points.json`. Which badges are "easy" and which lie inside a city isn't
   recorded yet: work it out first (wiki and Core3 badge data), write the list to
   `docs/badges_easy_in_city.md` with sources, then visit them one at a time:
   `go.py --boot travel "<port>"` to get to the city, `go.py goto <x> <z> --stop 5` to the badge.
   Record each badge earned (the chat message, from the step screenshots) in the journal.
2. **G2, 3 Jedi exploration badges**, in-city or safely reachable ones only.
3. **Credits and a profession (G4 groundwork):** more deliveries, then trainer
   conversations once that skill exists.
4. **Everything that needs combat or the wilderness (G3, G5, outside-city badges) is blocked**
   until threat avoidance (C1) exists. Don't attempt it.

### 4c. At every failure point: escalate and move on

When something stops progress and you can't fix it from the evidence (a missing skill, a
screen the bot doesn't know, a failure that repeats, a rule in the way):

1. Review the evidence (section 6).
2. Escalate it:
   ```bash
   python scripts/escalate.py <reason> "<what needs doing>" \
       --tried "<what you tried>" --fix "<proposed fix, with confidence>" --evidence <folders>
   ```
3. Mark that objective blocked in the journal, with the escalation folder name.
4. Move on to the next objective in 4b that isn't blocked.
5. Don't retry an escalated problem until Marc closes it (`python scripts/escalate.py --list`
   shows what's still open; check it at the start of every session).

When nothing in 4b can go ahead, escalate `no_runnable_objective` with the list of blockers,
write the session summary, and stop.

## 5. Journal

One file, `data/live/agent/journal.md` (git-ignored; create it if missing). Append only.

```
## 2026-11-20 10:05 session start
- 10:06 deliver ok (48 s) - mission "Grand Work of Mineral..." Theed -> Theed
- 10:09 deliver failed npc_not_talked - anomaly 20261120_100912_mission_npc_... reviewed: NPC on a terrace (see review.md)
- 10:20 benchmark ended: 6 ok / 2 failed (npc_not_talked twice) -> escalated 20261120_102011_terrace_npcs
- 10:25 G1: research which easy badges are inside cities -> docs/badges_easy_in_city.md
## 10:30 session end. Open escalations: terrace_npcs. Next: G1 Theed Falls bottom
```

## 6. When something fails

Review it the way `docs/qwen_tasks/T07_review_anomalies.md` describes: open the step images
in order with their OCR json, find the step that went wrong and why (wrong thing clicked,
OCR misread, window in the way, lag), and write `review.md` in that anomaly folder with the
evidence (file + pixel coordinates), a proposed fix and your confidence.

Fixing code yourself is allowed, on a branch, with a test that reproduces the problem, and
only when the cause is clear from the evidence. Anything bigger (a new skill, a rule change,
a new model) is an escalation (4c), with the full write-up in `docs/proposals/<topic>.md`.

**Lessons from 20 Nov (keep to these):**
- **Time-box a puzzle: 20 minutes.** No new evidence after 20 minutes on one question?
  Write down what you know and what you ruled out, escalate it, and go back to the objective.
- **Check your own runs first.** Before suspecting "another process": list what you started
  (your journal, `pgrep -af scripts/go.py`, your background jobs). On 20 Nov the
  "unexplained" runs were the agent's own.
- **One bot run at a time.** Before starting a `go.py` run, check none is running
  (`pgrep -af scripts/go.py`) and that any background job of yours has finished.
- **Journal times come from the clock**, never from memory: `date +%H:%M`.
- **Black screenshots, or "Read-only file system" under `~/jedai-data`** = the session is
  sandboxed, not a dead game. Say so to Marc (he switches it with `/permission
  danger-full-access`); don't debug the game for it.
- **Slow is not stuck.** Climbing a hill on foot is slow; the navigator now treats steady
  slow progress as slow ground (`navigation.slow_terrain`), not a wall. If a run still marks
  walls that aren't there (check the run's `events.jsonl` / shots), undo them:
  `python scripts/clear_marks.py --since "YYYY-MM-DD HH:MM" --near X Z RADIUS` (dry run),
  then the same with `--apply`, and journal it.
- (Navmesh history, 27 Nov: the navmesh is gone from runtime; this note explains the old
  hand-made workarounds below, which retire one by one as vision handles each building.)
- **Indoor starports are holes in the navmesh** (Keren, Theed Spaceport: the terminal sits
  inside the building, where the city navmesh has no walkable ground). D* can't plan in there;
  aimed at the terminal from outside it crawls along the outer wall (20 Nov: 34 min, 143
  stucks). `travel` now goes to the port's `entrance` (doorway, in `jedai/data/travel_ports.json`)
  first and then follows the recorded walk. A run that ends `no_progress_in_building` means a
  target inside a building with no doorway/walk known: don't retry it - record a walk with
  Marc (`scripts/capture_session.py`) or escalate. `no_progress` (15 min without getting 5 m
  closer) is the general version: rule 4 applies, try another way.
- **Vehicles and terrain:** a swoop can't get over a river's edge where feet can. Near water
  or steep ground use `--walk` (`go.py --boot travel "<port>" --walk`, `goto ... --walk`).
- **Trust position over the OCR'd distance when they disagree.** The waypoint panel's
  distance column is OCR'd and the digit model misreads it (open escalation). A run can
  end `no_waypoint` even though the bot is already standing at the target: check
  `dist_to_target` in the result (position-derived, reliable). If it's at/below the stop
  distance, the bot has effectively arrived — don't re-drive the same approach. Enter by a
  different path instead: near a port, plain `travel "<port>"` short-circuits to
  `at_the_port` (outdoor ports: within ~40 m; indoor ports: only when already on the recorded
  walk) and the travel skill walks the last few metres on foot (20 Nov: the bot
  was 6.7 m from Theed Spaceport's terminal, the panel read 13 m as 77 m, `no_waypoint`; a
  plain `travel` re-run then bought + boarded in 75 s).
- **A crash between take-off and landing leaves the saved planet stale.** Never trust
  `game.planet` after a crash: the bot persists the planet only after its OWN landing, so a
  death mid-flight leaves `settings.local.yaml` on the old planet. `data.resolve_planet`
  checks the position after every boot (75c2b97); the boot skill's "You have entered
  <city>" chat read is the backstop when the position is inconclusive (22 Nov:
  `boot._entered_city` + `data.planet_for_city`, wired in `scripts/go.py`).

## 7. Where things are

| What | Where |
|---|---|
| Chains (goals) | `scripts/go.py`, `jedai/harness/chain.py` |
| Skills | `jedai/harness/skills/` (`boot`, `deliver`, `mission`, `datapad`, `travel`, `find`, `recover`, `navigation`) |
| Settings | `config/settings.yaml` (+ Marc's `config/settings.local.yaml`, not in git) |
| Step screenshots | `data/live/<skill>/` (overwritten each run) |
| Anomalies | `data/live/anomalies/index.jsonl` + one folder each |
| Escalations | `data/live/escalations/index.jsonl` + one folder each (`request.json`, `screen.jpg`); write with `scripts/escalate.py` |
| Navigation runs | `data/debug_logs/<time>_<target>/report.html` |
| Skill log | `data/harness/logs/<time>/skills.jsonl` |
| Recordings of Marc playing | `data/captures/` |
| Game launch | `scripts/linux/start_swg.sh` (display `:2`, 2560x1440) |
| Kill switch | F8 (Marc's): stops the controller and the run |

Coordinates: `x` = east, `z` = north, height is the middle HUD number.
