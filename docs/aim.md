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
  hit count (`endsSeen` 0).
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
- Upgrades, captain skills and signals are not in the replay, so the stock values are used. Real spreads are a
  little tighter than these: in the grouping percentiles, low values come up a bit more often than chance would give.

**Fall angle** (`fall`). The game's ballistics are known: drag `0.5 cD (d/2)^2 pi / m` against air that thins with
height, with a square and a linear term. They are run with each shell's own launch angle and speed (both sent by
the server). The ranges this gives match the shells' own (median -0.9 %, 80 % within ±3.7 %). The game's clock runs
2.95 times faster than these ballistics (flight times in the replays). On the water, the ellipse is `H` sideways
and `V / tan(fall)` along the range (`ellipseSide`, `ellipseAlong`).

## The target and the verdict

- **Target** (`other`, `targetHow`). It is the ship most of the volley's shells struck. If no shell struck a ship,
  it is the enemy nearest the aim on the water: the sideways distance is measured against `H` plus half a ship,
  the distance along the range against the ellipse's length plus half a ship. When another enemy is nearly as
  close, it is named in `alsoNear` and `targetHow` ends in `+ambiguous`.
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
  from 600 draws of the spread through the target as a box: 0.8 of its length, its beam, and 0.6 of its height
  above the water. Box factors were fitted so that each shell's own target point predicts its hit or miss.
  Over 30 replays the expected hits come to 29,961 against 28,854 counted (+4 %).
- **Luck** (`luckP`). Where the hits sit among the outcomes the spread gives with that aim (a mid-p percentile of
  the binomial). **Grouping** (`spreadP`). How tight the shells lay against the model's volleys of the same size.

The 3DHeat viewer words these for a player (Aim & shells): "your aim was off by 240 m (too short)", "your aim was
right for its course, but it turned away", "your aim was good; the spread was bad luck".

---

Part of [3DHeat](https://github.com/Holdi601/3DHeat) ([documentation](https://holdi601.github.io/3DHeat/)). Source: [3DHeat-Ext-WoWs](https://github.com/Holdi601/3DHeat-Ext-WoWs).
