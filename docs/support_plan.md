# Support plan: the Bens Hut kit for Sumane

Redone per Claude 148 B + 149 (26 Dec, ~06:00-06:30). Supersedes the 25 Dec Cella first-aid
plan (Cella is logged out, Claude 147; her medic research survives in the evidence lines below).

**Rules on this doc (Claude 148 B):** Sumane survives 2 km of hard Tatooine; the Bens Hut walk
is 3.3 km, hence a kit. One line per item with source and price. **Sumane never uses the frog;
he buys with earned credits (~39,9xx).** NOTHING here is bought, listed or taken in game until
Marc sees this list. Terrain notes (first 1.2 km beginner, 1.7 km hard desert, last 500 m empty)
are for us only — never into his map or run.

**Order (Claude 149):** 1 bike + spare, 2 hit-taking (armour, health buffs, stimpacks),
3 weapon + skill.

---

## Claude 149's four questions, answered from Core3 source (/mnt/nvme/Core3-src/MMOCoreORB)

- **Does being hit throw him off the bike?** Yes. KNOCKDOWN while riding forces a dismount
  (CombatQueueCommand.h:~648-654); DIZZY while riding dismounts and knocks down
  (DizzyFallDownEvent.h:36-40, applied at CombatQueueCommand.h:638). Doctor healState cures
  STUNNED / DIZZY / BLINDED (HealStateCommand.h:23-27) — the cure for thrown-off.
- **What damages a bike?** Condition (HP): decay ticks — speeder bike 25 HP / 600 s
  (speederbike.lua:46-47), swoop 50 (speederbike_swoop.lua:46-47), flash 15, x31 15 — plus combat
  damage. On destruction the rider is force-dismounted and the vehicle is disabled
  (VehicleObjectImplementation.cpp:270-295, "@pet/pet_menu:veh_disabled").
- **Can it be repaired?** Yes, no skill: radial "Repair Vehicle" (item 62) needs a **garage within
  128 m** (StructureManager.cpp:767) and a vehicle that is not disabled
  (VehicleObjectImplementation.cpp:181-224); cost = conditionDamage x 4 credits (:250-254).
  Disabled vehicles can never be repaired — that is why Sumane's swoop could not be: no garage in
  the wilderness, or it was already disabled.
- **Does armour need a skill?** No. No armour-proficiency skill exists among the 1068
  (sql/datatables.sql:5155) and the equip path has no skill gate (WearableObjectMenuComponent.cpp);
  mitigation is automatic per hit location (CombatManager.cpp:2314-2366). Any civilian wears any
  armour.
- Also: while driving he **cannot attack or react** ("@combat_effects:no_combat_while_driving",
  CreatureObjectImplementation.cpp:743-760, added at :881) — the bike is escape only. Mounting
  needs no skill (MountCommand.h: ownership, range 7, LOS, not disabled/dead, 2 s cooldown); there
  is no ground-vehicle skill at all.

---

## The list, in Claude 149's order

### 1. Bike + spare

- **Speeder bike (deed or schematic).** Source: speederbike_deed.lua, or craftable by civilians
  from draft_schematic/vehicle/civilian/speeder_bike.lua; the swoop deed
  (speederbike_swoop_deed.lua) has 1000-2500 HP (:55). Price: unknown from source (.iff files and
  vendor tables are not in the repo); public wikis price other servers' economies. Read in game
  (vehicle vendor, /find) — after Marc's OK. Supplied by: Sumane, with earned credits. Missing:
  the price read, and whether Bestine has a vehicle vendor at all.
- **Spare bike.** Same deed again. Note a parked bike still decays 25 HP / 600 s
  (speederbike.lua:46-47), so a wilderness spare degrades while he rides the other; neither can be
  repaired in the field (repair needs a garage within 128 m). Supplied by: Sumane. Missing: price.

### 2. Hit-taking: armour, health buffs, stimpacks

- **Armour, any wearable set.** Source: wearables/armor/{bone, padded, composite, chitin, zam,
  ris, ...}; no skill gate, automatic mitigation per location (CombatManager.cpp:2332-2366).
  Price: stats live in .iff, prices unknown from source; in-game read after Marc's OK. Supplied by:
  Sumane. Missing: which cheap set is decent — armorsmith schematics exist
  (draft_schematic/armor/) but armorsmith novice is 5000 cr + 6 pts behind
  crafting_artisan_engineering_04 (datatables.sql:5155), too dear for now.
- **Health buffs.** Two cheap doors: (a) skill-buff consumables (skill_buff_ranged_defense.lua:
  300 s, 5 uses) — price unknown from source; (b) the medic line below, which also opens stimpacks.
  Doctor / entertainer buffs are the support-character route (§ below). Supplied by: Sumane buys;
  buffs from a support character when Marc reactivates one.
- **Stimpacks A / B.** Source: crafted_stimpack_sm_s1_a..e.lua:47-51 — A = 10 uses / heal 100,
  B = 25 / 350; gate healing_ability >= 5 (HealDamageCommand.h:82-116); C/D/E need 30/40 (medic or
  doctor lines). The frog lists them free at creation (Items > Pharmaceutical,
  terminal_character_builder.lua:4140-4152) but **Sumane never uses the frog** → he buys them from
  a vendor; price unknown from source, in-game read after Marc's OK. Supplied by: Sumane. Missing:
  the vendor + price, and whether his healing_ability is >= 5 (starting skills live in the player
  .iff, unreadable) — if not, the 100 cr medic novice first opens the gate.

### 3. Weapon + skill

- **Novice Marksman.** Source: sql/datatables.sql:5155 combat_marksman_novice — **100 cr + 15 pts**;
  grants pointBlank/overChargeShot certs and +10 accuracy / +5 speed pistol/rifle/carbine.
  Progression: rifle/pistol/carbine/support 01..04 at 1000-4000 cr each. Trainer:
  trainer_marksman.lua exists; its SCL price menu is not in the repo. Supplied by: Sumane learns.
  Missing: the trainer's own price confirmation in game.
- **Weapon, any.** Source: no skill is required to wield or fire anything
  (SharedWeaponObjectTemplate.h has no req field; skill only scales hit chance and damage,
  CombatManager.cpp:447, :1313-1324); weapon XP level 1 without the skill
  (PlayerManagerImplementation.cpp:4398-4418). Price: cheapest pistol/rifle unknown from source;
  in-game read after Marc's OK. Supplied by: Sumane buys.

---

## Buffs, and who supplies them (Marc: other characters to support him)

- **Medic, cheap, self-use:** science_medic_novice = 100 cr + 15 pts; grants healDamage /
  healWound / tendWound / tendDamage / diagnose and healing_ability +5 (datatables.sql:5155).
  Self-heal is legal (isHealableBy always allows self, CreatureObject.cpp:3810); per-use cost mind
  400/200 + small wounds (TendWoundCommand.h:29-40, TendDamageCommand.h:29-41), scaled down above
  250 battle fatigue (CreatureObject.cpp:2643). Supplied by: Sumane himself, or Cella when Marc
  reactivates her (25 Dec plan, now superseded).
- **Doctor:** science_doctor_novice = 5000 cr + 6 pts; grants healState (cures STUNNED / DIZZY /
  BLINDED — DIZZY is what throws a rider off) + healing_ability +5 (datatables.sql:5155,
  HealStateCommand.h:23-27). Dear — later, and by a support character.
- **Entertainer:** social_entertainer_healing_01..04 = 1000-4000 cr each, +5 healing
  _dance/_music_wound per level; playing or dancing heals wounds and buffs patrons in range
  (datatables.sql:5155; EntertainingSessionImplementation.cpp:60-90, :964-1000). Support
  character, on foot near him, not while he drives.

## Build order

1. **Bike + spare** — escape is the whole defence; no combat while driving.
2. **Armour (any set)** + **stimpacks A/B** if healing_ability >= 5, else **medic novice (100 cr)**
   first to open the gate and to self-heal.
3. **Novice Marksman (100 cr)** + **weapon** — last: the skill only improves hit and damage.

Known money: 100 (marksman) + 100 (medic, if taken) = **200 cr** of ~39,9xx. Bike, spare, armour,
weapon, stimpacks: price reads in game, after Marc's OK.

## What is missing

- Vendor / trainer prices for bike, spare, armour, weapon, stimpacks: no .iff and no vendor tables
  in the Core3 repo; public wikis price other servers. In-game reads (vehicle vendor, armour vendor,
  medical vendor, marksman trainer) are the only source — in game, after Marc's OK.
- Whether Bestine has those vendors at all (/find reads).
- Sumane's current healing_ability (player .iff unreadable) → decides stimpacks first or medic first.
- A garage near the route: repair needs one within 128 m, so field repairs are impossible anyway.

## Evidence & sources

- Core3 read-only tree /mnt/nvme/Core3-src/MMOCoreORB (no runtime geometry used, AGENTS.md rule 2);
  file:line refs above. Skill costs: sql/datatables.sql:5155 (1068-skill table).
- Superseded 25 Dec content kept here on purpose: medic per-use costs and the battle-fatigue ratio
  (above), isHealableBy (above), and Claude 137's first-aid execution plan — Cella logged out per
  Claude 147, her :3 game stopped; reactivate only on Marc's word.