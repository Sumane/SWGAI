# JedAI: who does what (draft, 20 Nov 2026)

Four parts make up the bot, plus Marc. Each has one job, a fixed set of inputs and
outputs, and things it never does. Matches the three systems in ROADMAP §0, with the
trained perception models split out.

```
screen -> [in-house models + OCR] -> observe() state -> [decider] / [Qwen 27B]
       -> skill call -> [harness] -> keys/clicks -> Result -> logs -> training data
```

---

## 1. Qwen 27B (System 3, plus author)

Slow (minutes), asynchronous, on llama-server. Hooked into the DeepSeek harness (DSH)
for tools: web search for guides, reading research, files. Runs as the council in §1a.

**At runtime**
- Pick the current objective from OBJECTIVES.md, choosing only objectives whose
  prerequisites are met. An objective that hits a missing skill goes onto a
  "skills needed" list. It is not retried.
- Turn the objective into a plan of skill calls, using the skill cards.
- Handle escalations: read `data/live/escalations/`, judge the screenshot, and answer
  in named targets ("click Yes in the Really destroy box"). The harness finds the
  pixels and does the click.
- Write a short review of each anomaly folder (what went wrong, which skill).

**Offline (author)**
- Read guides, the wiki and the Core3 source, and check guide claims against the source.
- Write skill protocols, the decider's option lists for each context, combat macros
  and scripts, OCR region specs and template crops.
- Review and label data: digit crops, chat lines, UI elements.
- Propose rule changes. Marc approves them.

**Never:** presses keys or picks pixels itself; merges its own code without passing
the benchmark gate; relaxes hard rules (runtime knowledge, stay in cities, navmesh
rule).

---

## 1a. The council (agreed with Marc, 20 Nov)

The 27B runs as eight experts. Test for a role: it owns state nobody else owns and
makes decisions nobody else makes. No two roles cover the same ground.

| Expert | Owns | Typical question |
|---|---|---|
| **Overseer** (the CEO) | Current objective and short-term goals; the Jedi unlock checklist; the timeline (Village phases, cooldowns) | "What do we work on now, and whose plan wins?" |
| **Environment** | Travel, POIs, places, navigation status | "How do we get to X, and what's the route risk?" |
| **Combat** | Fights, combat macros, healing and wounds, death cost, whether an area is safe | "Can we take this fight, and how?" |
| **Professions** | Knowledge of every profession plus this character's build: skill points, boxes, XP, trainer locations | "What do we train next, and how do we grind it?" |
| **Crafting** | Everything about crafting: schematics, experimentation, resource stats that matter, what sells. If the overseer says "become an armoursmith", it researches the path, the market and the best resources | "What do we make, at what quality, and from what?" |
| **Resources** | Everything in the inventory, including crafting resources: counts, stats, durability, credits, bank, bazaar, harvesters | "What do we have, and what is it worth?" |
| **Engineer** | UI knowledge (where every window is, how to open it, `/ui action`s, keybinds, layout) plus writing skills and scripts for the other experts, retraining models, running benchmarks | "Build me a skill that does X" / "How do I open the mail window?" |
| **Auditor** | Hard rules, regressions, anomaly reviews | "Why did we fail the objective?" |

### The turn loop (Marc's design)

One 27B instance, so experts take turns one after another, continuously.

1. **Each expert's turn:** it gets the new game events since its last turn and updates
   its wants and needs on the **needs board**. With nothing to add, it passes.
2. **The overseer** reads the board and decides the course of action: keeps the
   current objective, sets a short-term goal, or switches.
3. **At any time the overseer can open a conversation** with one expert to ask what it
   wants and why (capped at a few exchanges).

**Needs board** (one shared JSON file; persistent, not rewritten each turn):

```
{id, owner, need, why, urgency: 1-3, prerequisites, est_time, est_credits, risk,
 status: open | accepted | in_progress | done | rejected, overseer_note}
```
- Experts update their own entries (change urgency, add detail, withdraw). They don't
  re-add a need that's already on the board.
- A rejected need keeps the overseer's reason. The expert sees it and can only re-raise
  the need if something has changed (new evidence in `why`). Without this, every expert
  repeats its rejected requests every turn.

**Urgency, defined so it can't drift upwards:**
- **3:** blocks the current objective, or a safety risk now (gear about to break,
  out of a resource the current task uses).
- **2:** blocks the next objective on the checklist.
- **1:** worth doing when there's time.

The auditor checks urgency inflation (an expert marking everything 3) as part of its
review.

**Anything that needs an answer within seconds is not the council's job.** A full round
takes minutes. In-fight reactions belong to the decider and the harness. An urgency 3
need jumps the queue for the overseer's next look, but it still runs at council speed.

**Keeping it fast and bounded on one GPU setup:**
- **Skip in code before asking the model.** Each expert subscribes to event types
  (Resources: inventory and loot changes; Combat: damage, deaths, aggro; Environment:
  zone changes, travel failures). An expert with no new events for it is skipped
  without a model call, apart from a periodic heartbeat turn. Most "passes" then cost
  nothing.
- **A fixed prompt shape per expert:** static prefix (role, rules, its knowledge files)
  + its current notes (a rolling summary it rewrites itself) + its board entries + the
  new events. Old turns are dropped, not appended, so prompts don't grow until the
  context is full.
- **Keep each expert's static prefix cached.** llama-server can keep several slots
  (`--parallel N`), or save and restore a slot's KV (`--slot-save-path` and the
  `/slots` save/restore calls), so switching experts doesn't reprocess its whole prefix
  each turn. The trade-off is memory: parallel slots split the context. Measure both.
- **Short, structured output:** "pass", or board edits as JSON. Long answers only in an
  overseer conversation.

**Failure review.** When an objective fails, the overseer asks the auditor "why did
we fail?". The auditor reviews the logs, anomalies and decisions, and returns a cause
plus a plan. The auditor can block a plan that breaks a hard rule. That block can't be
overridden by the overseer; it goes to Marc.

**Authority.** Experts propose (via the board). Only the overseer sets objectives. Only
the engineer writes code, and only through the benchmark gate. None of them press keys.

**Context per task, not per persona.** Each expert loads only its own files: its
owned state, its notes, and the shared knowledge base (facts marked "verified against
Core3" or not). The engineer's UI knowledge lives in a UI map file (windows, how to open
them, `/ui action`s, layout), loaded for UI questions. Code tasks load the harness API,
not every script. If UI questions still get crowded out by code, split the engineer
into UI expert + engineer.

---

## 2. Decider 2B (System 2)

Fast (about 25/s on the 3060), at runtime only, text only.

**Does:** picks one option from a list the harness supplies, per tick or per event.
- Combat: "continue script" or a deviation, when the enemy does something unusual.
- Conversations: the response line, with the options OCR'd from the window.
- Branch points in chains: which valid next skill. Replaces the rules in `chain.py`
  one at a time, each measured against the current rule.
- Recovery: which of `Result.data["next"]` to try.

**Leash:** the option list is the boundary (every option is safe to carry out).
Deviations need a clear top-1/top-2 margin. Irreversible options need the same choice
in k of the last n decisions. Below that, the phase's safe fallback runs and an
anomaly is logged.

**Never:** invents options, sees images, or plans further than the next step.

**Later:** fine-tune on the logged (state, options, choice, outcome) records.

---

## 3. In-house trained models (System 1 perception)

These turn pixels into state. Trained on the bot's own logs.

| Model | Job | Status |
|---|---|---|
| YOLO HUD (panel, arrow, minimap, digits) | Waypoint rows, distance, coordinates | Built. Digits need a retrain on 1–19 m |
| UI finder | Boxes for icons, buttons, radial entries, dialogs | Template matching first (no training). YOLO UI model if that isn't enough |
| Depth Anything + occupancy head | Obstacles ahead (roadmap 1.2) | Planned |
| Combat perception | Creatures, target bar, health/action bars, enemy effects | After C1 |
| (EasyOCR, not in-house) | Names, windows, chat | Built. Crop to the window to save VRAM |

Labels come cheaply: successful clicks, navmesh cells, and the 27B's reviews.

---

## 4. Harness code (System 1 skills)

Deterministic and fast. Does everything that touches the game: navigation (D*),
keys, clicks, macros, verify-after-act, anomaly and escalation logging, the kill key,
the hard rules, and the benchmark gate. Builds `observe()`, the option lists, and the
event stream the council subscribes to. Carries out whatever the decider or the 27B
picks.

---

## 5. Marc

Sets objective priorities. Approves rule changes and merges. Decides auditor blocks.
Sets up the GM test scenarios on Core3 (creature spawns for combat practice). Steps in
during tests.

---

## 6. Tasks, in order

**A. Foundations (harness)**
1. Delivery loop: `deliver --count N`, credits read before and after, 10 in a row unattended.
2. `observe()` snapshot (CAPABILITIES §5.1).
3. Decision log: state, options, choice, margin, novelty flag, outcome.
4. Skill cards for every skill (§5.4).
5. Benchmark sets: 20 Theed legs, 10 deliveries, datapad clean-up from random states.

**B. Decider in**
6. Load it in the same process as YOLO and OCR on the 3060. Measure VRAM.
7. Labelled state set (50–100 states); score 2B Q8 against 4B; check calibration.
8. Replace the first `chain.py` rule (take_mission choice) behind the leash rules.
9. 2×2 review (expected/unexpected × confident/unsure) from real runs.

**C. Qwen in**
10. Confirm the llama-server address, model and vision projector.
11. Escalation reader and operator (the 27B names the target, the harness clicks).
12. Event stream + needs board + turn loop, with overseer + auditor first (objective
    picker over skill cards, failure review). Then add experts as their skills exist.
    Measure round time and slot caching (`--parallel` vs slot save/restore).
13. Experiment: the 27B writes the trainer-conversation skill end to end (N2).

**D. Models**
14. Digit model retrain (P4).
15. `find_template()` for the datapad radial and confirm dialogs; then all fixed offsets.
16. Depth / obstacle head (1.2).

**E. Combat**
17. C1 threat avoidance.
18. Combat practice on Core3 with GM spawns: the 27B writes macros and scripts, the
    decider handles deviations, the gate decides merges.
