# Ideas, strategies and decisions

Marc, 26 Dec 2026: "ensure EVERYTHING we build gets recorded, including ideas and strategies". What is built: `BUILD_RECORD.md`.

**Keeping it:** an idea goes in when it is said, with who and when, also if nobody takes it up. State: *decided* (Marc said so), *in use*,
*to build*, *open*, *tried, dropped* (with the reason). Nothing is deleted. Marc's own words are quoted.

## 1. Decisions by Marc

| When | Decision |
|---|---|
| 21 Nov to 27 Nov | Vision only: no navmesh, no game geometry, no spawn tables at runtime. Nothing is ever solid; known ways 99% of the time |
| 24 Dec | Badges only inside cities, "so as not to get the bot killed" (lifted for Ben's Hut only, 26 Dec 07:54) |
| 25 Dec | The bot never uses a blue frog. Separate characters support him: shops, doctor and entertainer buffs. Three games at most |
| 26 Dec, 07:48 | Enough delivery data; on to a new challenge |
| 26 Dec, 07:50 | Deliveries for money: Doaba Guerfel to Vreni Island and back, two missions at a time |
| 26 Dec, 07:54 | Ben's Hut now. "If it fails, he needs more preparation. Skills armour and weapons (and vehicles)" |
| 26 Dec, 08:03 | "Theres no way to avoid some mobs, you just need to tank a couple of hits and get past on your bike" |
| 26 Dec, 08:13 | With threat avoidance by the minimap, "9 times out of 10 a bike alone will be enough. But hes going to need that other stuff anyway" |
| 26 Dec, 09:31 | Personal shield generator and Novice Marksman are useless here. The agent does a deep dive on skills and armour and a long-term skill plan |
| 26 Dec, 09:31 | Composite armour from the frog is "a bit of a cheat", allowed this once. **From now on support characters may train and take resources at the blue frog, but must craft their own gear** |
| 26 Dec, 09:31 | Everything built, every idea and strategy gets recorded |

## 2. Strategies

| Strategy | Whose | State |
|---|---|---|
| **Money route.** Pay = 40 + (terminal to pickup + pickup to destination) / 10, one credit per 10 m. Doaba to Vreni is 14 km: about 1,440 to 1,510 each. About 1,140 to 1,270 from Doaba is Tyrena or Bela Vistal: leave those. Two held at most, refresh until two fit. About 5,800 a round trip before tickets | Marc; figures Claude | to build: holding two, picking by pay, refreshing |
| **Crossing dangerous ground.** Bike first (16 m/s against 5.8), keep clear of red rings, take a few hits, never stop to fight | Marc | avoidance built (n76, n77); bike to come |
| **Supplies.** Support characters train and get resources at the frog, craft, and sell on the bazaar; he buys with what he earned | Marc | to build: crafting, listing, buying |
| **First aid.** Novice Medic heals health and action wounds between runs, 20 or so a cast; mind wounds need an entertainer | Claude | in use |
| **Buffs before a trip.** Doctor in the hospital, entertainer in the cantina, both on a macro | Marc | to build |
| **Skills.** A long-term plan to a mastered profession and on to Jedi | Marc | the agent is on it (message 155) |
| **Learning a town.** What he bumps into stays on his map; the second run in a town had a quarter of the bumps (165 to 43, Dee'ja Peak) | Claude | in use |
| **Road to Jedi.** 5 easy badges (done), 3 Jedi, 2 dangerous, 1 mastered profession, 5 content badges | server rules | Ben's Hut first |

## 3. Ideas

| Idea | Whose, when | State |
|---|---|---|
| The bot's helpers behave like players, so that he learns to earn, buy and prepare, and would cope on a server with real players | Marc, 25 Dec | decided |
| Read the red rings live by pressing TAB beside one and writing down who it is (`tar_blip`) | agent, 25 Dec | built, off |
| /burstrun when hurt: 1.8 times as fast for 30 s, every 5 minutes | Claude, 25 Dec | open |
| Sumane learns Novice Medic himself: stimpacks, healing himself | Claude, 26 Dec | open, waits for the skill plan |
| Doctor's state cure against dizziness, which throws him off the bike | agent, 26 Dec | open |
| Remember pickups where nobody stands (Dee'ja Peak (5171,-1557)) and refuse missions there | Claude, 26 Dec | open |
| Rich missions once he is healed (1,200 and more at Dee'ja Peak) | agent, 26 Dec | replaced by the money route |
| Looking round after a bump costs 18% of a walk and brings little: drop it? | Claude, 25 Dec | open, Marc's own rule of 28 Nov |
| Every bump makes other gaps nearby dearer (`place` 2.0) | Claude, 25 Dec | tried, dropped: quicker round buildings, but trapped in some towns |
| Decision model, council of the 27B, vision for step prices, 20-leg benchmark | ROADMAP | later |
| Mellichae: weaken him on the server, several bots, or another way | Marc, 17 Nov | open |
| Krayt Skeleton, 3.4 km from Bestine: a dangerous badge from the same town as Ben's Hut | Claude, 26 Dec | open |
| The port bumps lie on a ring-shaped wall: get out by its door (east, -1292,-3591), not by finding a "gate" — the old "walled town" read was probably wrong | Claude, 26 Dec | in use (n78, bens_hut_1e) |
| Relay the game ports only inside the tailnet (tools/port_relay.py, UDP 44453/62/63 + TCP 44455 on the tailscale IP to the server's loopback): no funnel, no router ports | agent, 26 Dec | in use |
| Damage-mechanics findings (155 A doc): PSG has NO skill gate in Core3 source ("useless without shield skill" unsupported); encumbrance lowers stats (str/con/qui/sta/foc/wil), not the HAM pools; dismount on knockdown is unconditional, novices grant no knockdown_defense; no crits exist; rider gear never applied on a swoop | agent, 26 Dec | in docs/SKILLS_AND_ARMOUR.md |
