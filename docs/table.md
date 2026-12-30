---
title: The table
nav_order: 5
---

# The table

One row per sample or event, in `<match>.parquet`: 81 columns
([Column list](columns.md), generated from the code).

![The table of a synthetic replay, summarised](assets/img/table.svg)

![The coordinate frame](assets/img/frame.svg)

| Column | What |
|---|---|
| `match`, `map` | the battle's id; the map (`spaces/99_testmap` in the pictures) |
| `time` | seconds since the recording began (the countdown is in it) |
| `battleTime` | seconds since the battle began; negative during the countdown |
| `event` | what the row is (below) |
| `player`, `team`, `own` | the player's name; `ally` or `enemy` of the recording player; `1` on the recording player's rows |
| `vehicle`, `type` | the recording player's ship by name (`PASB018-Iowa-1944`), the others by the game's ship number (`4253956080`) unless `--ship-names` names them; `battleship`, `cruiser`, `destroyer`, `aircraft carrier`, `submarine` where the name says, else `ship` |
| `x`, `y`, `z` | the game's world units: x east, y up (sea level 0), z north |
| `dirX`, `dirY`, `dirZ` | where the bow points, a unit vector in the same frame (`dirY` 0: heading only); on a shell or torpedo the way it went |
| `other`, `reason` | the other ship of an event (killer, victim, attacker); the game's cause number for a sinking (not named), the hit type for an impact, the channel for chat |
| `value`, `health` | the event's number (damage, a shell's or torpedo's speed in world units a second); the ship's health after a hit |
| `text` | a chat line |
| `shot`, `params` | a salvo's id; the shell's or torpedo's type, as the game's parameter number |
| `entity` | the ship's id in the replay |
| `otherVehicle`, `otherType` | on an `impact` on a ship: that ship and its class |
| `hitLocalX`, `hitLocalY`, `hitLocalZ` | on an `impact` on a ship: where the shell ended in that ship's own frame, in metres (world units times 15): x forward, y up from the sea, z right |
| `pitch`, `roll` | on a position, the ship's pitch and roll (radians) as the game sends them: a ship heels in a turn |
| `mapSide` | the side of the map the row's team plays in this battle: `1` the team that starts in the south (on a map whose two starts lie east and west, the west), `2` the other; `0` on a row of no team. `team` says ally or enemy of whoever recorded the battle, `mapSide` says which end of the map: found from where each team's ships first appear (their `position` rows), so side 1 is the same end of a map in every battle, and battles recorded by different players line up. The rule: [map sides](https://github.com/Holdi601/3DHeat/blob/main/docs/map-side.md) |
| `mapSideFrom` | how `mapSide` was found: `spawn` (from the teams' first positions) or `unknown` (`mapSide` 0: no team, or not two teams with positions) |
| `won`, `matchWon` | 1 the row's team won, 0 it lost or drew, empty where the replay does not hold the result |
| `round`, `roundEndReason` | always 1; how the battle ended (`elimination`, `time`, `objective`, `draw`, `other`), empty where unknown |
| `placed` | how a death or kill out of sight was placed: `last sample`, the last place the ship was seen |

| `event` | On the row of | What |
|---|---|---|
| `position` | every ship | while the client saw it |
| `death`, `kill` | the victim, the killer | each sinking twice: where the ship sank, and where its killer was |
| `hurt`, `damage` | the victim, the attacker | a hit: `value` the damage, `health` what is left |
| `shot` | the shooter | one row per shell, at the gun, in the direction it flew |
| `torpedo` | the shooter | one row per torpedo, where it was launched, in the direction it ran |
| `impact` | the shooter | where a shell, torpedo, bomb or rocket ended (hit, miss into the water, ...); `reason` the hit type number; on a ship (any type but 0 a torpedo's end of run, 32, 34, 64 water, 8, 72 land, within 6 units of a ship) `other`/`otherVehicle`/`otherType` the ship and `hitLocalX/Y/Z` the point in its frame (above) |
| `chat` | the sender | `text` the line, `reason` the channel (`battle_team`, `battle_common`) |

## With the game's definitions

Where the converter has the game's entity definitions for the replay's build (read from your install, or kept
from an earlier run) and its parameter table, every call is read by name
([how it reads](how-it-reads.md)), and the table gets more. All words are game-neutral; the game's own term is
in a column of its own (`ammoGame`, `damagePartGame`, `reasonGame`).

| `event` | On the row of | What |
|---|---|---|
| `shot` | the shooter | as above, with the true launch: `dirX/Y/Z` from the gun's elevation towards the aim point, `value` the muzzle speed (m/s), `toX/Y/Z` the shell's own target point (the aim moved by its dispersion, [Aim and dispersion](aim.md)), `shotId` its number; main-battery shells also `volley`, `aimH`, `aimV` (their place in the ellipse); `weapon` `main_gun`, `secondary_gun`, `torpedo`, `aircraft`, `depth_charge`; `ammoType` `AP`, `HE`, `SAP`, `torpedo`, `bomb`, `rocket`, `depth_charge`; `calibre` mm |
| `impact` | the shooter | as above, plus `damageKind` (`penetration`, `overpen`, `nopen`, `ricochet`, `explosion`, `torpedo`), `damagePart` (`citadel`, `bow`, `midship`, `stern`), and `value` the damage this one hit did where it is known, `matchedBy` how: `exact` (the game's own per-shell figure, recording player's hits), `time+attacker` (the only hit of that attacker on that ship just before the booking), `group` (several hits booked as one number: `groupDamage`, `groupShells`, `damageGroup`, nothing split), `none`; `shotId`, `shot` and `volley` of the shell that ended |
| `salvo` | the shooter | one row per main-battery volley at its aim point: the ellipse, the target, the aim's error split into lead and the target's manoeuvre, hits against the expected ([Aim and dispersion](aim.md)) |
| `hurt`, `damage` | the victim, the attacker | one row per part of a booking: `value`, `damageKind` (as above, or `fire`, `flooding`, `unknown`), `weapon`, `ammoType`, `damagePart`, `matchedBy` (`exact`, `time+attacker`, `group`, `fire`, `flood`, `none`), `healthMax`; a fire or flood tick its `fireId`/`floodId` (`split` 1: one booking for several of the attacker's fires, shared evenly) |
| `fire_on`, `fire_off`, `flood_on`, `flood_off` | the ship burning or flooding | each fire and flood from the ship's own fire and leak flags: `fireId`/`floodId`, `firePart`/`floodPart` the compartment (fires `bow`, `amidships_fore`, `amidships_aft`, `stern`; floods `fore`, `aft`), `fireLocalX/Y/Z` where on the hull (metres, ship frame; `firePlace` `hit` where the shell that set it struck, `compartment` the compartment's middle), `other` who set it with `weapon`, `ammoType`, `ammoGame`, `calibre`; on `_off`: `reason` `burnt_out`, `repaired` (Damage Control Party), `sunk`, `out_of_sight` (it ended while the ship was out of view), `battle_end`; `value` its damage over its life, `ticks`, `seconds`; `how` `seen` or `out_of_sight` |
| `module` | the ship | a module's change: `damagePart` (`main_turret`, `secondary_turret`, `engine`, `steering`, `torpedo_tube`, `aa_mount`, `magazine`, ...; `hull_section`), `moduleState` `damaged`, `out`, `repaired`, `destroyed`, `value` its health 0..1, `seconds` the repair time, `gunId` |
| `aim` | the ship | where it aims: `aimYaw` the world bearing, `value` the distance (world units) |
| `turret` | the ship | a main or secondary turret's turn over time (`weapon`): `gunId` the game's gun number, `gun` the model pack's turret (`turret.N`), `turretYaw` (radians from its rest, the direction its model is built facing; a turret without stops runs on past pi), `turretPitch`, `how` `sync` (the game's exact angle), `aim` (turning towards the aim at the turret's speed), `fire` (on its shell's target as it fired). The game sends no aim for secondaries: theirs come from their shells |
| `gunfire` | the ship | one row per gun that fired: `weapon`, `gunId` the game's gun number, `gun` the model pack's turret (`turret.N`) |
| `unit_start`, `unit`, `unit_end` | the owner ship | an aircraft squadron or a torpedo as a unit of its own: `unit` its id (`plane:<id>`, `torpedo:<owner>:<n>`), `unitKind` `aircraft` or `torpedo`, `unitType` (`fighter`, `dive_bomber`, `torpedo_bomber`, `skip_bomber`, `scout`, ...); `how` `flight`, `minimap` (x and z only), `launch`, `turn`, `sync`, `server`, `reach`; `value` planes at start or torpedo speed; `unit_end` `reason` `shot_down`, `removed`, `hit`, `water`, `ran_out`, `land` |
| `plane_lost` | the owner ship | planes shot down: `value` how many, `killer` the ship's entity |
| `drop` | the owner ship | a bomb, rocket, skip bomb or depth charge where it falls; `reason` the kind, `seconds` its fall, `shotId` |
| `position` | every ship | also from the minimap (`how` `minimap`: x and z on a 2.44-unit grid, `y` 0) where the client got no position packet |
| `lost`, `spotted` | the ship | out of sight (no position of either kind for 3 s): `lost` at the last known place, `spotted` where it is seen again; `seconds` the gap |
| `range` | the ship | each range in metres (`rangeName`: `concealSurface`, `concealAir`, `concealSmokeFiring`, `concealBurning`, `mainBattery`, `mainBatterySpotter`, `secondary`, `torpedo:<ammo>`, `aaNear`, `aaMedium`, `aaFar`, `radar`, `hydro`, `hydroTorpedo`, `subLocator`, `hydrophone`, `fighter`, `smoke`), `inner`, `source`, `applied` (the modifiers), `assumed` (what it rests on that the replay does not say) |
| `consumable`, `range_on` | the ship | a consumable used: `reason` its kind (the game's `consumableType`), `seconds` it works; a range it switches on for that long |
| `smoke` | the ship that laid it (empty when it was never seen near) | one puff of a smoke screen: its place, `value` its radius (world units), `seconds` how long it stood, `smokeId` the screen; `how` `end`: it still stood when the recording ended |
| `heal` | the ship | a repair party: `value` the health the ship gained while it ran, `seconds` how long it ran |
| `power_up` | the ship | a power-up taken (arms race): `reason` which (`health`, `repair`, `damage`, `reload`, ...) |
| `command` | the sender | a quick command: `value` the game's number for it, `other` the ship it is about, `toX`, `toZ` the point marked on the map |

Three columns say on every `position` row what the ship was doing, wherever
the client was told:

| Column | What |
|---|---|
| `rudder` | the rudder in degrees, right positive (30 is hard over on most ships) |
| `throttle` | the engine in tenths of its power, -10 to 10; negative going back, and braking while the ship still runs ahead |
| `detected` | 1 while the ship was detected by the other side, else 0: the places a ship was seen in, as a heat map |

**Units.** A world unit is not a metre. A battleship at speed covers about 2.4
of them a second, and a map is about 1,200 across. Placed against the ships'
hull geometry, a unit is 15 m; the game's own range figures make it 30 m
(landaire/wows-toolkit, `crates/wows-core/src/units.rs`, MIT, which leaves the
two unreconciled). The table keeps world units at scale 1, as every 3DHeat
source keeps its game's own units, so a level exported in the same units lines
up. The footer's `heat3d` hints: Y up, Z flipped (so the map is not mirrored),
a ship 12 units long, `player` as the person, `team` as the group, `match` as
the session.

---

Part of [3DHeat](https://github.com/Holdi601/3DHeat) ([documentation](https://holdi601.github.io/3DHeat/)). Source: [3DHeat-Ext-WoWs](https://github.com/Holdi601/3DHeat-Ext-WoWs).
