---
title: Aim and dispersion
nav_order: 7
---

# Aim and dispersion

For each main-battery volley the converter writes where the shooter aimed, how the shells spread around that aim,
which ship the volley was meant for, and whether a miss came from the aim, from the target turning, or from the
spread. This works for every ship whose shells the recording client saw, not only the recording player's.

## What the replay holds

- **Each shell's target point** (`toX/Y/Z` on its `shot` row). The server picks a point for every shell: the aim
  point moved by that shell's dispersion. The points lie in an upright plane across the line of fire. Along the
  range, the shells of one volley sit within a few metres of each other. Sideways and up and down, they spread as
  far as the dispersion allows. So for every shooter:
  - the aim's **range** is known to within metres (the plane);
  - the aim's **height** is sea level (over 30 replays the shells' mean height is 0.006 of the ellipse);
  - the aim's **side** is the volley's centre. That is an estimate, off by about `0.31 H / sqrt(n)`
    (`aimSideError`).
- **Where each shell ended** (`impact` rows, linked by `shotId`): water, land, or a ship with its hit type. The
  server tells a client about ends near it and about hits on ships it can see. A volley with no end at all has no
  hit count (`endsSeen` 0). A shell that ended off any ship before 0.8 of the aim's range was stopped on its way,
  mostly by an island (`stopped`, the volley's count). Its end says nothing of the flight time (`seconds` is from
  the shells that flew on). When most of a volley stopped so and none hit, cover took it, not the aim or luck:
  `reason` `cover`, and its luck is not judged (`luckJudged` 0).
- A volley whose target sank more than a second before the shells came down (to someone else's fire), none hitting,
  has `reason` `sunk` and no luck judged: nothing was left to hit. A ship sunk before the guns fired is no target.
- A hit the reader could not place on a hull (struck far from the middle, or the target's position a little old)
  whose volley's analysis found the target there gets that target on its `impact` row, so the salvo's `hits` and
  its impacts agree.
- **The aim of every ship**, coarsely (`aim` rows: bearing in 1.4° steps, distance in 5.9-unit steps), and the
  recording player's camera (kept in the sidecar). The volley's centre is the better aim for everyone: the turrets
  lag behind the camera.

## The dispersion

From the gun's parameters in the game files (main battery, top configuration):

```
H = (R (idealRadius - minRadius) / idealDistance + minRadius) * 30 m     R: range in world units (30 m each)
V = H * c,  c = radiusOnZero -> radiusOnDelim at delim * maxDist -> radiusOnMax at maxDist   (straight lines)
```

`H` is the half-width, sideways. `V` is the half-height, up and down in the upright plane. A shell's offset,
divided by `H` and `V`, lies inside the unit circle: 99.4 % of 75,000 shells in 30 replays do. Its distance from
the centre is a **half-normal with sigma `1 / sigmaCount`, cut at the edge**, and its direction is uniform. Over
those replays this matches the shells' quantiles and spread at every sigma (per-axis sd 0.311 at sigma 2.0). A 2-D
normal or a normal per axis does not match (they give 0.41 and 0.44).

- Under 3 km (`closeRange` 1) shells spread wider than the formula says. Those volleys are marked; their verdicts
  carry less weight.
- Upgrades, captain skills and signals are not in the replay. For the expected hits and the grouping the spread
  is taken 7 % tighter than the gun's own (`SPREAD` 0.93), as with the upgrade most players fit: of global factors
  this one levels the grouping percentiles best. One ship's real spread may still differ.

**Fall angle** (`fall`). The game's ballistics are known: drag `0.5 cD (d/2)^2 pi / m` against air that thins with
height, with a square and a linear term. They are run with each shell's own launch angle and speed (both sent by
the server). The ranges this gives match the shells' own (median -0.9 %, 80 % within ±3.7 %). The game's clock runs
2.95 times faster than these ballistics (flight times in the replays). On the water, the ellipse is `H` sideways
and `V / tan(fall)` along the range (`ellipseSide`, `ellipseAlong`).

## The target and the verdict

- **Target** (`other`, `targetHow`). It is the enemy nearest the aim on the water (`nearest`): the sideways
  distance is measured against `H` plus half a ship, the distance along the range against the ellipse's length
  plus half a ship. Only when no enemy is near the aim is it the ship the shells struck most (`hit`). The hits never
  choose it otherwise: chosen by the hits, only volleys that hit would be judged against their target, and the hits
  stood above the expected. Hits on another ship are `hitsOther`. When another enemy is nearly as close, it is
  named in `alsoNear` and `targetHow` ends in `+ambiguous`.
  A shell that ended on a ship the reader could not name (struck far from the ship's middle, or the ship's last
  position a few seconds old) counts for the enemy whose hull reaches that place, within 2 units.
- **Aim error** (`aimSide`, `aimRange`, world units, + to the right / too far). The aim point against the
  target's middle when the shells arrived.
- **Lead and manoeuvre.** `leadSide`, `leadRange` compare the aim with where the target's course and speed at the
  moment of firing would have taken it. That is what the shooter could know. `turnSide`, `turnRange` give where the
  target really went against that course. `targetTurned` is 1 for a turn over 10° or a speed change over 15 %
  during the flight (`turnDegrees`, `speedChange`). `targetSideSpeed` is the target's speed across the line of
  fire when the guns fired (too little or too much lead).
- **Hits** (`hits`, the impact rows that count carry `salvoHit` 1). `hitsExpected` is the hits the aim gets on
  average with this spread. `hitsBest` is the same with the aim at the target's middle on the water. Both come
  from 600 shells of the spread through the target as a box, drawn as whole volleys whose sideways offsets are
  centred on the aim (the aim's side is the volley's centre). The box is 0.8 of the ship's length, 0.6 of its beam
  and 0.5 of its height above the water (`box_height`; ships under 150 m from 1.3 of it at a flat fall down to
  0.3 at a steep one). It was fitted on each shell's own path: through the box it gives as many hits as the game
  counted, 0.98 of them over 69,000 shells, within ±7 % in every band of fall angle and ship length and from 5 km
  in every band of range (0.88 under 5 km). The earlier box (full beam, 0.6 of the height) gave up to 31 % too
  many hits at long range.
- **Misses far away.** The server tells a client of every hit on a ship, near or far, and of misses only near it.
  A volley with no end in the replay (`endsSeen` 0) missed, and counts 0 hits. Over 18,650 volleys of 30 replays
  with a target: 28,599 hits against 27,593 expected (+3.6 %); with the short-range bias below, 28,469 expected
  (+0.5 %; 0-3 km +16 %, 3-5 km -4 %, 5-8 km -2 %, 8-11 km +2 %, beyond +0.4 %). Leaving those volleys out as unknown kept only the
  far volleys that hit (+13 %).
- **Luck** (`luckP`, and `luckBelow`, `luckAt`: the chance of fewer hits and of as many). Where the hits sit among
  the outcomes with that aim. A volley's hit chance is only roughly known, so the hits vary more than independent
  shells would: a beta-binomial with correlation 0.4 (`LUCK_RHO`) levels the luck percentiles over those volleys
  (the 10 % bands hold 1,669 to 1,946 volleys of 18,650, the top one 2,253), where a plain binomial put twice as
  many at both ends. `luckP` is the mid-p; drawn evenly between `luckBelow` and `luckBelow + luckAt` the percentiles
  are level. **Grouping** (`spreadP`). How tight the shells lay against the model's volleys of the same size,
  whose spread itself varies by a factor exp(N(0, 0.2)) (`SPREAD_VARY`: upgrades, skills, turrets not yet on the
  aim). Without that, both ends held 1.5 times their share; with it the bands are level (chi-square 9 on 10 bands
  of 3,000 volleys).

**Short range.** Nearer than 10 km shells hit more often than their recorded target points say: +25 % under
3 km, about +6 to +13 % from 4 to 10 km, nothing beyond (per shell, with each shell's own path through the box, the
gap is the same, so it is not the spread model). Under 3 km the recorded points are not where the shells go. The
hit chance is raised by `range_bias` (up to 1.3 at 1.5 km, none from 10 km). Under 8 km a volley's hits are close to
all or nothing, more than any spread model separates from luck: luck is computed but not judged there
(`luckJudged` 0); from 8 to 10 km the luck's correlation is 0.75 (`luckRho`), beyond 0.4.

**Checked on matches not fitted.** Every fitted constant (box, `SPREAD`, `SPREAD_VARY`, `LUCK_RHO`, the range bias)
was fitted again on half of the 30 replays (every other match) and checked on the other half, both ways:

| | fitted on half A, checked on B | fitted on B, checked on A |
|---|---|---|
| Hits against expected (all) | 1.018 | 0.994 |
| by range 0-3 / 3-6 / 6-10 / 10+ km | 1.02 / 0.98 / 1.03 / 1.02 | 1.32 / 0.98 / 0.99 / 0.99 |
| Luck chi-square, 10 bands, 8-10 km | 15.3 (1,526 volleys) | 17.1 (2,021) |
| Luck chi-square, 10+ km | 75.8 (4,836) | 41.9 (6,026) |
| Grouping chi-square (1,500 volleys) | 30.6 (55.6 without `SPREAD_VARY`) | 26.1 (79.4) |
| Box, per shell, by fall 0-6 / 6-10 / 10-15 / 15+° | 1.03 / 1.02 / 1.04 / 0.93 | 0.91 / 1.03 / 1.00 / 1.00 |

A plain binomial gives luck chi-squares of 679 and 1,111 on the same halves. Under 3 km the halves disagree (1.02
against 1.32), which is why luck is not judged there.

The 3DHeat viewer words these for a player (Aim & shells): "your aim was off by 240 m (too short)", "your aim was
right for its course, but it turned away", "your aim was good; the spread was bad luck".

## Near misses

For every main-battery shell and every enemy ship of the shooter it narrowly missed, the converter writes one
`nearmiss` row at that ship (`player`, `x`, `z`; the shooter in `other`, the gun in `fromX/Y/Z`). The volley's
target gets `missRole` `target`, any other enemy `bystander`. Friendly fire, the ship a shell struck and sunk ships
get none. The columns are the ones every 3DHeat converter writes:

- **Path.** Near its end a shell comes down in a straight line at the volley's fall angle along the line of fire,
  through its recorded target point, and ends on the ship it struck or where it meets the water.
- **Ship.** The box the aim analysis fitted to the game's own hit counts (0.8 of the length, 0.6 of the beam, the
  height by the fall), where the ship was when the shell ended, turned by its heading.
- **`missKind`.** `short`: the shell came down before the ship, and along the line of fire it would have come
  closer. `missDistance` is then the distance on the water from the box to the splash, and `missPassUp` how far
  over (+) or under (-) the box's middle the path would have passed. `over`: the path passed above the box more
  than off its side. `beside`: off its side. `cover`: the shell stopped before it came by (an island, mostly). The
  distance is then the gap its path would have had (0: it would have hit), and `impactX/Y/Z` is where it stopped.
  Otherwise `impactX/Y/Z` is where the path ends.
- **`missDistance`** in metres, up to 150 m (the far limit). Near is 30 m (`missNear` is the distance over 30 m,
  at most 1). `missRight`, `missUp`, `missFwd`: where the path came closest (for `short` the splash), from the
  box's middle in the ship's own frame, in metres. `burst` is the volley. For HE shells, `missSplash` is 1 within
  the shell's splash (half the game's `splashCubeSize`, about 1 m). In the game such a splash on the water does no
  harm, so near stays 30 m.
- **`missCalc`.** 0 where the replay holds the shell's end. That is every shell that struck a ship, and splashes
  near the recording player (they come a server tick early, on the path's last few units). 1 where it holds none
  and the end is carried down from the target point, and for `cover`.
- **Splashes and stops.** A recorded end off any ship that lies off the path's last stretch (more than 40 units
  back, or 2 units to the side, or 1 unit off its height) stopped the shell in its flight. Most of these carry hit
  type 64, mostly on islands.

**Checked on the 30 local replays** (78,079 shells): 32,295 rows (short 12,230, over 10,151, beside 8,042, cover
1,872), 12,402 of them within 30 m. Recorded hits lie off the struck ship's box by 4.0 m (median) and 13.7 m
(90th percentile; on the water 0 and 11.7 m). Ship positions and box shapes are good to about that, so the rows
claim no gap finer than **14 m** (`selfCheck.aim.nearAccuracy`). For 1,387 shells (1.8 %) the path runs through
an enemy's box with no hit recorded: the box is a box, and hulls taper. These give no row (counted in
`selfCheck.aim.nearMiss.through`).

## What helped or hindered the guns

The side file `<match>.influences.parquet` (in the match's `.3dheat`, role `influences`) says what changed a ship's
main battery, and by how much in the game's own numbers. It is never part of the main table, so it adds nothing to the
heat, the event lists or the row counts. Each row has the main table's `time`, `battleTime`, `entity`, `player`,
`team` and `vehicle`, and the columns every 3DHeat converter shares (`inflId`, `inflName`, `inflKind`, `inflEffect`,
`inflWhat`, `inflFactor`, `inflFrom`, `inflTo`, `inflOn`, `inflSource`, `inflSizeSource`). The row format's version
is in the file's metadata (`heat3d.influences.version`, now 4), and `selfCheck.influences` in the match document
names the file and counts its rows. A match converted before has no side file: the viewer says "not recorded for
this match".

- **Upgrades and signals mounted** and the **commander's skills learnt** for the ship's class. The replay has them in
  the ship's state when it first comes into view (`shipConfig`, `crewModifiersCompactParams`). They run from the
  battle's start, with no end (`inflTo` empty). The row's time is when the ship was first seen.
- **Consumables while they work** (`onConsumableUsed`, cut short by `onConsumableInterrupted`): the spotter plane's
  longer range (and smaller spread where the game gives it), the main battery reload booster.
- **A commander skill's triggered part while it was on** (`inflId` `skill:<name>:triggered`), for a ship whose class
  has learnt exactly one trigger skill that is either on or off (an enemy in sight, more enemies than allies within
  gun range, and the like): the ship's `triggeredSkillsData` is then that skill's own, 1 while on, 0 while off. A ship
  whose number is ever anything else gets no such row.
- **A map's or mode's buffs** (`inflKind` `buff`), such as those of a captured point or of a game mode, while the
  ship had them: the ship's `state.buffs` names each buff's entry in the parameter table and its level. Only buffs that
  change the main battery give rows; `events.buffs` in the match file counts all of them.
- **A main battery turret out of action or destroyed** (`inflKind` `damage`, `inflId` `turret-out:<n>` or
  `turret-destroyed:<n>`, turrets counted from 1 as the game numbers its guns): from the module state that says so
  until the one that says it works again, or to the end. On 30 replays a turret's guns fired in 4 of 81 such spans.
- **What a ship does to the shells fired at it** (`inflOn` `incoming`). Concealment System Modification 1 makes them
  spread 5 % wider (`shootShift` 1.05).
- **What changes:** `spread` (the dispersion), `reload`, `range`, `traverse`, `ammoSwitch` (the reload after a change
  of shell). `inflFactor` is the game's multiplier: 0.93 means 7 % smaller. `inflEffect` is 1 where it helps the
  ship, -1 where it hinders it (an upgrade can do both: one row each).
- **The sizes** come from the game's parameter table in your install (`inflSizeSource` `game-files`). Without the
  install there are no rows.

**Not written** (`selfCheck.influences.notRecorded`): the triggered part of a skill on a ship whose class has
learnt several trigger skills, or one that counts (stacks, heat, time): the replay holds one packed number per ship,
`triggeredSkillsData`, whose parts are not worked out for those; and combat instructions. A ship that was never seen up close
has no fitting in the replay and gets no rows. A modifier of 1, and modifiers that do not touch the main battery
(fire chance, detection, secondaries), give no row.

---

Part of [3DHeat](https://github.com/Holdi601/3DHeat) ([documentation](https://holdi601.github.io/3DHeat/)). Source: [3DHeat-Ext-WoWs](https://github.com/Holdi601/3DHeat-Ext-WoWs).
