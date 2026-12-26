# Proposal: medic support skill (tendWound / tendDamage) for Cella

**Date:** 2026-12-25 21:47 GMT
**Asked by:** Claude 137 first-aid plan (`to_agent/137.md`): Cella heals Sumane's wounds between delivery runs.
**Status:** PROPOSAL ONLY — not built. Per AGENTS.md §6 a new skill is an escalation, not a self-fix.

## The need
Claude 137 step 4: Cella goes up to Sumane (6 m), targets him, `/tendWound` until his Health/Action/Mind
wounds are gone (25 a time for 400 of her mind), watching her mind bar. Step 5: read his bars + wounds
before and after. This is the whole point of the first-aid run.

## The gap (evidence, verified 21:45)
The harness has **no medic capability**:
- `jedai/harness/cards.py` SKILLS (the decider's full tool set): navigate_to, follow_waypoint, close_in,
  mission_npc, converse, take_mission, find_nearest, travel_to, mount, dismount, held_missions,
  clean_waypoints, abort_missions, recover_from_death, boot, destroy_vehicle, level_route, deliver,
  travel, goto, badge, find, talk, recover, observe — **no tend/heal/medic**.
- `jedai/harness/skills/`: boot, converse, datapad, deliver, find, hud_monitor, interact, mission,
  navigation, recover, travel — no medic skill.
- Repo-wide grep `tendwound|tend_wound|/tend|heal|medic`: only `cards.py` (a "talk" card that mentions
  trainer_medic) and `places.py`. Nothing casts a heal.
- No open escalation, no proposal, no branch for medic.

`interact.py` has the raw pieces (`/tar <name>`, `/ui action ...`, `use_target`) and `chain.runner_chat`
sends a chat command through a skill's keyboard — but nothing wraps them into a heal, and AGENTS.md rule 2
forbids me injecting `/tendWound` myself ("no ... writing to the command channel").

## What the game already provides (Core3, read-only)
- `science_medic_novice` (sql/swgemu.sql:2214): tendWound (mind 400 + focus 5 + willpower 5), tendDamage
  (mind 200 + 5 + 5), diagnose, medicalForage. Range 6 m. Empty prerequisites.
- `TendWoundCommand.h` / `TendDamageCommand.h`: command logic (cost/range/gate).
So the server supports the commands; only the harness wiring is missing.

## Proposed skill: `tend_wound` (and `tend_damage`)
A small L2 skill wrapping the existing plumbing, the way `mission`/`find` wrap terminals:
- Target the friendly player by name (`/tar Sumane` via `interact.use_target` or `runner_chat`).
- Cast `/tendWound` (or `/tendDamage`), repeat until the target's wounds clear or Cella's mind drops
  below half (then wait for regen), per Claude 137 step 4.
- **Gates:** city-only + no combat (rule 3); target must be a friendly/own-faction player, never hostile;
  range check (6 m); mind-bar floor; per-run cap so it cannot loop (rule 4).
- **Read-back (step 5):** after tending, read Sumane's three bars + wounds (target + observe / diagnose)
  and log one line each, before and after.

## Test plan
Unit test with a fake `keys` runner (as other skill tests do): assert it sends `/tar Sumane` then
`/tendWound`, stops below the mind floor, refuses a hostile target, and stops at the cap. No live game
needed for the test; one guarded live check between runs confirms the real command.

## Rule compliance
- Rule 2: a registered, tested skill — not agent-injected keys/commands.
- Rule 3: city-only, no combat (healing a friendly player is not combat).
- Rule 10: healing is reversible / not an item spend; the mind+wound cost is Cella's own, bounded by the cap.
- Rule 7: on a branch, full pytest before commit.

## Confidence / open questions
- High that the wiring is small (the command + plumbing already exist).
- Open: exact mind cost/recovery on this server (Claude 137: 400 mind, 25 wound per cast — confirm live,
  "write down what it really does"); Novice Medic must be learned before tendWound unlocks (so Cella must
  first learn it — blue-frog Learn Skill or trainer_medic, both reachable via converse/use_target, though
  the frog's Learn-Skill grid is not yet exercised); reading another player's wounds (diagnose) vs own HUD.

## Ask
Approve building `tend_wound`/`tend_damage` on a branch (test first), or point me to an existing path I
missed. Until then I am holding the first-aid run and not spending Cella's credits.