# What a step costs D*, measured (25 Dec 2026)

Marc, 07:10: "Im not happy about how we are applying weights to each cell, we need to look further into that, ive had
a feeling its not right for a while." He was right. This is what was wrong, what replaced it, and how to check it.

## What was wrong

The price of a cell was the sum of 22 numbers set by hand, each added after something went wrong, none measured.
Held against 9,551 steps he really tried (99 walks, 24 Dec 16:24 to 25 Dec 05:03, 662 of them failed):

| Step | Fails | Fair price (m of detour) | Charged |
|---|---|---|---|
| New ground, no bump within 4 m | 2% | 1.5 | 3 |
| New, a bump 3 to 4 m off | 10% | 4 | 9 |
| New, the cell beside it failed | 31% | 12 | 30 |
| Failed before at 45 degrees into the same cell | 62% | 40 | 18 |
| Failed once, never worked | 48% | 23 | 93 |
| Failed twice or more, never worked | 100% (23 of 23) | over 1,000 | 276 |

The order was right (it ranks steps as well as the new model does), the sizes were not: too much fear after one bump,
not enough after two.

Fair price = 1 + 24 x p / (1 - p). p = the chance that the step fails. 24 m = what a failed step costs in time (15.8 s on
average until he is 2.5 m away) at 0.65 s a metre with everything in.

## What replaced it

`navigation/step_price.py`. One question per step: how likely is it to fail? A logistic model of 17 facts he knows about
the step beforehand, weights from his own walks, in `jedai/data/step_prices.json`. Made and checked by
`python tools/fit_prices.py` (add `--save`); run it again when there are many new walks.
Said against happened, on walks the model never saw: 4% / 4%, 7% / 7%, 14% / 19%, 28% / 24%, 51% / 54%, 88% / 79%.

Three things came out of the data that nobody had put in:
- **Walls go on past the last bump.** In line with four or more bumps, the next 2 m fail 100%, up to 4.5 m 75%, up to 8 m
  41%, then 10%.
- **Walls have a side.** Same cells, five bumps in the row: pushing through from the side he bumped 55 to 93% fail, along
  it or from behind 0 to 29%.
- **A gap between two bumps is only probably wall when it is short:** 3 to 6 m closed 60 to 93%, 6 to 14 m 19 to 55%.

Not measured, chosen in the simulator: `place` 0.5. Every bump of this walk makes the other gaps in the walls round here
less likely (his walks hold too few ways out of a closed room to measure it). At 1.2 it is better in the hospital and
worse in walled yards.

Kept by hand, because they are Marc's rule and not a chance of failing: `known_factor` 5 (new ground is dear when there
is a way he knows), and the two prices for the same building in another city.

Nothing is ever solid: every step has a finite price.

## Simulator, same worlds, old against new

| | Arrive | Time |
|---|---|---|
| 40 towns he has never seen | 37 -> 40 | 38% less |
| 40 hospitals, the only door on the wrong side | 39 -> 40 | 23% less |
| 96 walled yards with one gap | 88 -> 89 | 11% less |
| 40 long walls | 40 -> 40 | 10% less |
| 16 towns, there, back and there again (the last two on known ground) | 48 -> 48 | 15% less |

`place` was chosen on some of these worlds, so expect a little less than this. Live results: not yet.
Walled yards stay the weak spot: one in fourteen takes longer than ten minutes.

## Planned against walked

`navigation/planned.py`. Every walk writes D*'s route into its log ("plan") and saves `plan.png` in the run folder: yellow
planned, green to red walked, red squares failed steps, metres and seconds of both on top. `tools/legs.py` adds it up over
many walks. The seconds are the check on the prices: if walks keep taking longer than planned, the prices are wrong.

It showed two faults the first morning (both fixed): a long hop that slid past its cell was never written down as a bump, so
the same plan came back for 11 minutes; and among many bumps all prices hit the same ceiling, so he pressed one spot for the
fifth time with an untried one beside it.

## His eyes

170 scans, 3,373 pictures, headings corrected with the radar:
- A wall seen in a cell says little: 68% of the wall cells 3 to 5 m off are seen as wall, but so is 34% of the floor he has walked on.
- Better question: can he see past the spot at chest height? Where his view stops, it is wall five times as often as where it
  goes on. Not built in yet.
- Ground the scans call open is worth something: 1,444 steps on Corellia, about a third of the risk.

## The radar

Not a floor plan. At 64 and 32 m, inside Kaadara's hospital, it shows people and things but no walls; the blue outline is
probably the bracket round his target. It is a true map otherwise (7.5 m per pixel at 512 m), and yellow dots with red rings are
probably what attacks (for C1, not checked).
