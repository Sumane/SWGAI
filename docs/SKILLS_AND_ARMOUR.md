# Skills and Armour — what actually protects Sumane

Written 26 Dec 2026 for Claude's task 155 A. Every number carries a tag:

- **[SRC]** — verified in the Core3 server source (`/mnt/nvme/Core3-src/MMOCoreORB`, read-only). File:line given.
- **[WHY]** — player wisdom / wiki / Claude's cite. Not in our source tree.
- **[REASON]** — my reasoning from [SRC] facts. Sound, but not measured.
- **[VERIFY]** — must be seen in game (numbers live in `.iff` templates that are not in the source tree, or in Sumane's live state).

The `.iff` object templates (weapon damage, armor rating *values*) are still **not** in the source tree — but the **creature** stats
(`chanceHit`, `damageMin`/`damageMax`, `baseHAM`) **are** in the public **Lua** (`bin/scripts/mobile/tatooine/*.lua`) **[SRC, Claude
163]**: the source has the machinery *and*, for creatures, the numbers. Wherever a number is still missing here, it is a [VERIFY] item in §6.

---

## 1. The whole damage-taken order (one hit, start to finish)

Path: `doCombatAction` → `creoTargetCombatAction` (CombatManager.cpp:423-514) → hit roll → damage range → armor piercing →
per-type resist → PSG → body armor → hit location → HAM pools. **[SRC]**

### 1.1 Hit roll

`getHitChance` (CombatManager.cpp:2072-2236) calls `hitChanceEquation` (:2238-2260). Constants (CombatManager.h:72-78):
`toHitBase=75`, `toHitScale=50`, `toHitStep=25`, `toHitStepMax=3`, clamp `[0,100]`. **[SRC]**

```
roll = (attackerAccuracy − targetDefense) / 50
toHit = 75
for i in 1..3:
    if roll*sign > i:  toHit += sign*25;  roll -= sign*i
    else:              toHit += (roll/i)*25;  break
clamp toHit to [0,100]
```

For |acc − def| ≤ 50 this is simply **toHit ≈ 75 + (acc − def)/2**. **[SRC]**

| acc − def | toHit % |
|---|---|
| 0 | 75 |
| +25 | 87.5 |
| +50 | 100 |
| −25 | 62.5 |
| −50 | 50 |
| −100 | 37.5 |
| −150 | 25 |

**Attacker accuracy** (:1949-2005) **[SRC]**:
- AI creature: `getChanceHit() * 100` — `chanceHit` is a float on the creature's **Lua** template (`bin/scripts/mobile/tatooine/*.lua`) **[SRC]**; per-enemy values in the §2 table.
- Player: weapon's accuracy mods + `private_*` + `attack_accuracy` + `melee_accuracy`/`ranged_accuracy`. If total = 0 → **−15** unskilled
  penalty (:1979-1980, with a TODO comment that it might be −50 or −125).

**Defender defense** (`getDefenderDefenseModifier` :2011-2045) **[SRC]**: base = `defender->getLevel()`, hard cap 125, plus the weapon's
defense mods (`ranged_defense`, `melee_defense`, …) + `private_defense` (only when attacked by a player) + group mods + `dodge_attack`
(food bonus, on top of cap). **Sumane is level 1 with no defense skills → targetDefense ≈ 1.** **[SRC + REASON]**

**Evade**: a separate roll at :2167-2178 uses dodge-type mods; Sumane has none → evade ≈ 0. **[REASON]**

Outcomes in `creoTargetCombatAction`: MISS (0 damage), BLOCK (0.5×), COUNTER, RICOCHET (0), else full hit. **[SRC]**

**There are no critical hits anywhere in the damage path** — grep for crit in CombatManager is empty. **[SRC]**

### 1.2 Damage range

`calculateDamageRange` (:1261-1306) **[SRC]**: weapon `minDamage`/`maxDamage` from the template (**.iff → [VERIFY]**). A player
attacker without certification is restricted to **5–10**. If the defender has `melee_damage_mitigation_1..3` /
`ranged_damage_mitigation_1..3`, the top of the range is cut: `max = min + (max−min)×(1 − 0.2×level)`. Returns the range
(`max−min`); the actual hit rolls inside it.

### 1.3 Armor piercing vs rating

`getArmorPiercing` (:2647-2673) **[SRC]**:

```
if ap > AR:  multiplier = 1.25^(ap − AR)     (armor pierced → MORE damage)
else:        multiplier = 0.50^(AR − ap)     (armor holds  → LESS damage)
```

Defender AR: worn armor `getRating()` if not broken; vehicle `getArmor()`; turret `getArmorRating()`; a creature with no armor → **AR = 0**.
Composite armor's rating is the string `LIGHT` — its numeric rating value is in the `.iff` (**[VERIFY]**). With AR = 0 (naked Sumane) and
any positive piercing, the multiplier is ≥ 1.25× — **naked, armor does nothing and piercing actively hurts.** **[SRC + REASON]**

### 1.4 Per-type resist + condition

Armor resists are per damage type (kinetic/energy/heat/cold/acid/blast/electricity/stun/lightSaber). Composite set (source lua):
75 on kinetic/energy/blast/heat/cold/acid, 80 electricity, 30 stun, 0 lightSaber; vulnerability STUN + LIGHTSABER;
specialResists ELECTRICITY. **[SRC]** `bin/scripts/object/tangible/wearables/armor/composite/*.lua`

Condition penalty (TangibleObject.idl:830-841) **[SRC]**: broken → halve resist; condition below 75% → no penalty; else
`(ratio − 75)/50 × value`. So armor resists only work at full-ish condition.

### 1.5 PSG (personal shield generator)

`getPSGArmor` (:2323-2330) **[SRC]**: the object in the **`utility_belt`** slot whose template is `SHIELDGENERATOR` (0x108).
Mitigation (:2543-2566) **[SRC]**: **iff `!psg->isVulnerable(damageType)`** → `damage *= (1 − reduction/100)`, and the PSG takes
`damage × 0.2` as condition damage. If the PSG is vulnerable to that type, mitigation is skipped entirely.

**Why the PSG "does nothing" to him — the honest answer [SRC]:** there is **no skill check anywhere in the damage path**. The claim
"PSG is useless without shield skill" is **not supported by the server source**. A PSG mitigates as long as (a) it is in the belt slot,
(b) it is not vulnerable to the damage type, (c) it has resist value for that type, (d) it has condition left. So if it does nothing
for Sumane, one of these is true — **[VERIFY] which**:

1. He is not wearing a PSG in the `utility_belt` slot at all (most likely — the frog gives one under Items → Armor → Components/Personal
   Shield Gen, terminal_character_builder.lua:3055, but it must be equipped).
2. The PSG he wears is vulnerable to the types he is being hit with.
3. Its resist for those types is 0.
4. Its condition is already depleted (it absorbs `damage×0.2` per hit and must recharge).

### 1.6 Hit location → HAM pools

`applyDamage` (:1417-1621) **[SRC]**: the damage type maps to body locations, and each location maps to a pool:

- HEALTH damage → {BODY, BODY, LARM, RARM} (:1469-1470)
- ACTION damage → {LLEG, RLEG} (:1504-1505)
- MIND damage → HEAD (:1539)

Pool flags (CombatManager.h:46-51): HEALTH=1, ACTION=2, MIND=4, RANDOM=8. RANDOM → health if ≤ 60, action if ≤ 95, else mind.
Spill-over between damaged pools: `(0.0834 × numSpillOverPools) / max(poolsDamaged, 1)` (:1450-1452). **[SRC]**

---

## 2. Hard Tatooine enemies vs Sumane — the table

**Numbers status — now [SRC].** Claude 163: the creature stats are in the public source as **Lua**, not `.iff`:
`bin/scripts/mobile/tatooine/*.lua` (`level`, `chanceHit`, `damageMin`/`damageMax`, `baseHAM`/`baseHAMmax`). Every creature number
in the tables below was read from those files on 26 Dec **[SRC]**. Still **[VERIFY]**: Sumane's real HAM pools (bar pixels, §2.2),
the damage *type* each creature deals (kinetic assumed for the resist), and the in-game confirmation pass (§6).

### 2.1 Hit chance against Sumane (the brutal part)

Sumane defense ≈ 1 (§1.1). An AI creature's accuracy = `chanceHit × 100`. Plugging into the equation:

| creature chanceHit | acc | toHit vs Sumane |
|---|---|---|
| 0.26 | 26 | 87.5% |
| 0.5 | 50 | ~99.5% |
| 0.75 | 75 | 100% |

**[REASON from SRC]** Unless a Tatooine creature has chanceHit below ~0.26 (unlikely for a raider), **Sumane is hit essentially every
swing** — he has no dodge, no armor piercing break, nothing. The only mitigation is resist + PSG + pool size. **[VERIFY]** each
creature's chanceHit in game (observe hits landed vs swings taken).

### 2.2 The one table (per 155 A; creature numbers now [SRC], Claude 163)

**Hits to death = health pool ÷ damage taken per hit**, where damage taken = damage per hit × piercing × (1 − resist/100).
- **Naked** (AR 0, no resist): damage taken ≈ the full damage per hit. A creature's melee armour-piercing is **[VERIFY]**; it is
  ≥ ×1.0, and §1.3 says any positive piercing against AR 0 makes it ≥ ×1.25 — so naked is if anything worse than the table.
- **Composite set** (resist 75 kinetic at full condition, §1.4): damage taken ≈ **×0.25**. That 75 is the whole game.

Sumane's health pool: **336 [VERIFY]** — bar pixels (163: "336 / 333 / 384", health read full at 336). Pixels are not numbers; the
stat window is **[VERIFY]**. But 163's "a raider needs about two hits on one bar" is exactly 336 ÷ ~185, so the estimate holds.

**AGGRESSIVE — these attack on sight; avoid, or flee (§4). Hits to death for Sumane:**

| Creature **[SRC]** | Lvl | hit chance | Dmg/hit | HAM pool | **Naked** | **Composite** |
|---|---|---|---|---|---|---|
| tusken_raider | 19 | 0.33 | 180–190 | 4500–5500 | **~2** | **~7** |
| tusken_savage | 20 | 0.33 | 190–200 | 5000–6100 | **~2** | **~7** |
| dune_lizard | 18 | 0.32 | 170–180 | 4100–5000 | **~2** | **~8** |
| tusken_brute | 34 | 0.41 | 315–340 | 8700–10700 | **~1–2** | **~4** |
| tusken_warrior | 38 | 0.43 | 335–380 | 9100–11100 | **~1** | **~4** |

**ATTACKABLE — passive, "they leave him alone" (163); they only fight if provoked, so the damage column is what *they* take, and
the threat to Sumane is nil unless he starts it:**

| Creature **[SRC]** | Lvl | hit chance | Dmg/hit | HAM pool |
|---|---|---|---|---|
| alkhara_bandit | 13 | 0.30 | 140–150 | 1500–1900 |
| bantha | 15 | 0.30 | 150–160 | 2000–2400 |
| dewback | 19 | 0.32 | 170–180 | 4100–5000 |
| cu_pa | 11 | 0.29 | 120–130 | 1000–1200 |
| womp_rat | 10 | 0.28 | 90–110 | 810–990 |
| rockmite | 8 | 0.27 | 70–75 | 405–495 |
| eopie | 7 | 0.26 | 45–50 | 405–495 |

**The armour question — the numbers settle it.** Naked, Sumane dies in **1–2 hits** to any aggressive Tatooine creature (raider /
savage / lizard ~2, brute / warrior ~1). The composite set's 75 kinetic resist stretches that to **4–8 hits** — roughly **3.5–4×**
the survivability, and the single biggest survival lever in the game. Two honest limits, though. (1) The full set is very likely
**not equippable at level 1**: the chest piece alone is 300 health-encumbrance against a level-1 human's strength/constitution,
which are almost certainly under 300 (§3.2 **[VERIFY]** — try each piece and read the message). The light pieces (bicep / bracer /
glove / boot, 80 each) may fit. (2) Even composite, single-digit hits is not survival — it buys time, not a win. **So the answer is
both: wear what light composite he can equip, and lean on avoidance and flee** (stay off the nest, out of the Bestine wilds where
the tuskens patrol). On a swoop the gear is irrelevant anyway (§2.3). **[REASON from SRC]**

**Out of the plan (Marc, 163): the PSG and Novice Marksman are useless here — both dropped from the skill plan.** §1.5's PSG
analysis stays as the honest "why it does nothing for him" note; the plan simply does not build around it, and no marksman novice
is taken for a character who will not be shooting.

### 2.3 On a swoop — the gear does not apply

**[SRC]** A rider on a **non-mount vehicle** (swoop, speeder) **cannot start combat**: `startCombat` returns false for a rider on a
non-mount (CombatManager.cpp:56-68). Attacks target the **mount/vehicle**, not the rider; the rider's armor and PSG are **never applied**
(the vehicle path returns early, :2473-2483). If the vehicle is destroyed, the rider is ejected (VehicleControlDeviceImplementation.cpp:246-274).
On a **mount** (not galloping) the rider *can* fight, and combat applies `mounted_combat_slow` to the mount (:770-808).

So on a swoop: Sumane's armor/resist/PSG are irrelevant; what matters is the **swoop's condition and decay** (§3.5) and whether the
enemy's attacks knock the swoop/rider (§4). The "on swoop" column above is therefore "gear irrelevant" for every enemy — the real
question per enemy is knockdown frequency (§4) and whether the swoop survives.

---

## 3. Encumbrance: the composite set vs his pools

### 3.1 The set's numbers **[SRC]** `bin/scripts/object/tangible/wearables/armor/composite/*.lua`

| Piece | Health enc | Action enc | Mind enc |
|---|---|---|---|
| chest | 300 | 120 | 85 |
| leggings | 130 | 230 | 85 |
| helmet | 80 | 80 | 350 |
| bicep_l / bicep_r | 80 | 80 | 80 |
| bracer_l / bracer_r | 80 | 80 | 80 |
| gloves | 80 | 80 | 80 |
| boots | 80 | 100 | 80 |
| **set total** | **990** | **930** | **1000** |

All pieces: rating LIGHT, vulnerability STUN + LIGHTSABER, specialResists ELECTRICITY, maxCondition 30000, resists 75
(kinetic/energy/blast/heat/cold/acid), 80 electricity, 30 stun, 0 lightSaber. The lua carries the comment "These are default Blue Frog
stats" — these are what the frog hands out.

### 3.2 The equip gate (the real barrier) **[SRC]** `checkEncumbrancies` PlayerManagerImplementation.cpp:2376-2400

You cannot equip a piece if:

```
healthEnc >= strength  OR  healthEnc >= constitution   → "equip_armor_fail"
actionEnc >= quickness OR  actionEnc >= stamina
mindEnc   >= focus     OR  mindEnc   >= willpower
```

The failure message even tells you how many points of the stat you are short. Human base strength/constitution are wiki numbers
**[WHY]** and Sumane's live values are **[VERIFY]**. If human str/con is below 300 (very likely at level 1), **the composite chest
(H300) cannot be equipped at all** — and with it the logic that the whole frog set is heavy gear for a stat'd-up character, not
level-1 kit. **[REASON + VERIFY]** Try equipping each piece and read the message.

### 3.3 What encumbrance does to max HAM **[SRC]** `fixHAM` PlayerManagerImplementation.cpp:5024-5099

Attributes are grouped in threes (order per BuffAttribute.h:12-21: HEALTH, STRENGTH, CONSTITUTION, ACTION, QUICKNESS, STAMINA,
MIND, FOCUS, WILLPOWER — consistent with the gate pairing in §3.2; **[VERIFY]** against `CreatureAttribute::getName` output).
The loop subtracts encumbrance from the **non-primary** member of each group:

- max **STRENGTH / CONSTITUTION** ← reduced by **health** encumbrance
- max **QUICKNESS / STAMINA** ← reduced by **action** encumbrance
- max **FOCUS / WILLPOWER** ← reduced by **mind** encumbrance
- max **HEALTH / ACTION / MIND pools themselves are NOT reduced** (they are the primary, `i % 3 == 0`, attributes)

So heavy armor lowers your *stats* (str/con/qui/sta/foc/wil), not your HAM pools directly. **[SRC]** This is different from the folk
reading ("encumbrance lowers your health") — worth knowing before blaming the wrong number.

### 3.4 Regen and movement **[SRC]**

HAM regen (CreatureObjectImplementation.cpp:3197-3234): per tick `ceil(max(0, stat) × 13/2100 × modifier)`, minimum 1;
modifier = latency/1000; kneeling ×1.25, sitting ×1.75; player tick ~2 s (PlayerRecoveryEvent.h Task(2000)); NPCs skip regen in
combat (:3202-3203). **Encumbrance does not change the regen rate** — it only caps the max of the secondary stats (§3.3), which
indirectly lowers the ceiling. Passive wound regen at :3236-3278.

**There is no general weight system and no movement penalty** anywhere in the source — encumbrance is only the equip gate (§3.2) and
the max-HAM cut (§3.3). You are not slowed by a heavy set. **[SRC]**

Best piece per weight **[REASON]**: the lightest are bicep/bracer/glove/boots (H80 each); the helmet (M350) is the worst for mind
encumbrance and the chest (H300) the worst for health. At level-1 human stats, probably **none** of the set is equippable until
strength/constitution are raised — **[VERIFY]** by trying.

### 3.5 Vehicle decay (for the swoop column) **[SRC]**

`VehicleDecayTask.h:36-45`: decay cycle 600 s, default rate 15, **first tick at half rate**, and it runs **from spawn whether ridden
or not** (scheduled VehicleControlDeviceImplementation.cpp:161-165; storing cancels it, :215+). `speederbike.lua` decayRate = 25;
`speederbike_swoop.lua` decayRate = 50. A swoop left parked decays fast — condition matters even when you are not on it.

---

## 4. What throws him off a bike, how often, what helps

**[SRC]** CombatQueueCommand.h:647-676 (:655-658), DizzyFallDownEvent.h:24-52, CreatureObject.idl:1495-1503,
PetManagerImplementation.cpp:510-515:

- **KNOCKDOWN while riding → forced dismount**, unconditionally. Knockdown recovery cooldown 30000 ms; state duration
  `max(5, stateLength × (1 − targetDefense/120))`.
- **DIZZY → fall down event → dismount** if riding.
- **POSTURE UP/DOWN also dismounts** (:681-683, :712-714).
- **Mount death dismounts the rider** (PetManagerImplementation.cpp:510-515).

**Dismount is unconditional — there is no mount-specific knockdown resistance in the source.** **[SRC]**

What reduces knockdown/dizzy: only combat-skill mods. `knockdown_defense` exists only on: pistol_ability_04 (50),
carbine_ability_02 (15), unarmed_speed_03 (20), 1hsword_speed_02/04 (20/30), 2hsword_master/ability_04 (10/15),
polearm_ability_02/04 (10), commando_heavyweapon_accuracy_02 (5). `dizzy_defense`: rifleman_ability_03 (10), pistol_ability_03 (40).
**The novice kits grant none of these** (§5). **[SRC]**

**How often**: depends on the enemy's attack-state chances, which live in the attack command templates / `.iff` (example player
command `unarmedKnockdown2.lua:54-69`: DIZZY chance 75, KNOCKDOWN chance 100 — NPC attacks use their own templates). **[VERIFY]**
per enemy in game: how often a tusken/lizard knockdown actually fires on him.

**What helps [SRC + REASON]**: (1) buy a `knockdown_defense` combat skill — pistol_ability_04 (50) is the strongest single source;
(2) do not fight from a swoop — on a non-mount you cannot fight at all and get ejected if it dies (§2.3); (3) on a mount you *can*
fight, but a knockdown still throws you (§4 top); (4) avoid enemies whose attack templates carry knockdown states until skilled.

---

## 5. What the novices really give

**[SRC]** `sql/datatables.sql:5118/:5155` + skill templates. All four cost 100 cr + 15 points, no prerequisites, `IS_TITLE=1`.

**combat_marksman_novice**: pistol_accuracy +10, pistol_speed +5, rifle_accuracy +10, rifle_speed +5, carbine_speed +5,
carbine_accuracy +10, three `private_*_combat_difficulty` = 100. Commands: private_marksman_novice, pointBlankArea1,
pointBlankSingle1, overChargeShot1, cert_*_d*. (Beyond the novice, rifle_01..04 add rifle_concealment_chance = 5 and 04 adds
ranged_defense = 2; support_01..04 add defense = 2 + aim — but **no movement/terrain/scent mods in any marksman row**.)

**combat_brawler_novice**: unarmed_accuracy +10, unarmed_damage +15, unarmed_speed +5, polearm/1h/2h accuracy +10 speed +5,
taunt +10, center_of_being bits.

**outdoors_scout_novice**: trapping +5, camp +5, creature_knowledge +5, creature_harvesting +15 + craftScoutCampGroupA /
craftScoutTrapGroupNovice schematics.

**science_medic_novice**: healing_injury_treatment +5, healing_wound_treatment +5, healing_ability +5, healing_injury_speed +5,
medicine_assembly +10, medicine_experimentation +10, medical_foraging +10 + craftMedicineComponentGroupA / craftMedicineStimpackGroupA;
commands healDamage, healWound, medicalForage, tendWound, tendDamage, diagnose.

**What they do NOT give [SRC]**: no knockdown/dizzy defense (§4), no concealment beyond the marksman rifle line (and the
`rifle_concealment_chance` consumer is not in the source → **[VERIFY]** whether it does anything), no movement or terrain mods,
no encumbrance relief. For "just getting through" Tatooine: brawler/medic novices give the most survivability per point
(unarmed_damage +15 to end fights fast; medic heals); marksman novice is the weakest defensively. **[REASON]** (**Marc, 163: Novice
Marksman is out of the plan — useless here**; the choice narrows to brawler or medic.)

---

## 6. Must-see-in-game checklist (the [VERIFY] list)

1. **Sumane's exact pools + stats** — stat window: health/action/mind and str/con/qui/sta/foc/wil. (Bar pixels are not numbers.)
2. **Equip test** — try each composite piece; read the `equip_armor_fail` message and the stat shortfall it names.
3. ~~**Belt slot** PSG~~ — **out of the plan (Marc, 163):** the PSG is useless here; no need to identify which one he wears.
4. **Enemy damage *type* + hit rate** — the chanceHit / damage / HAM numbers are now **[SRC]** (Lua, §2 table). In game, confirm the
   damage *type* tuskens deal (kinetic assumed for the 75 resist) and the hit rate (hits landed vs swings taken).
5. **Knockdown frequency** — how often each enemy's attacks actually knock/dizzy him, on foot and from a mount.
6. ~~**rifle_concealment_chance**~~ — moot: Novice Marksman is out of the plan (Marc, 163), so the concealment mod no longer matters.
7. **Armor rating value** — the numeric LIGHT rating of composite (`.iff`), to finish the piercing calculation in §1.3.

---

*Sources: Core3 server source (read-only tree; creature stats in `bin/scripts/mobile/tatooine/*.lua`); composite armor lua scripts;
`sql/datatables.sql`; terminal_character_builder.lua (blue frog menu); Claude messages 155-163; wiki cites marked [WHY].*