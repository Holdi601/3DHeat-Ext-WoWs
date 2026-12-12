---
title: Maps as levels
nav_order: 6
---

# Maps as levels: `maps`, `map`

```
heat3d-wows-replay maps                    # the install's maps: name, kind, English title
heat3d-wows-replay map 44_Path_warrior     # one map: $HEAT3D_LEVELS/wows/44_Path_warrior/
heat3d-wows-replay map all                 # every map
```

Without `HEAT3D_LEVELS`, `map` writes into `wows` in the current folder; `-o`
names another place. `--game` names the game's folder, `--force` writes a map
again, `--detail low|medium|high` (default `medium`) sets how fine the terrain,
the rocks and buildings and the ground picture are. In the standalone program
and in 3DHeat, **Maps from the install** does the same, and `status` /
`extract` list and write the maps that are new or changed after a game update.

A map's name is its folder in the game (`44_Path_warrior`), the name a replay
gives it (`spaces/44_Path_warrior`). `maps` lists the battle maps, the
operations (`s..`), event maps and the training ocean; the port is left out.

## What a level holds

`<map>/<map>.glb`, with `<map>.json` and the game's minimap
(`<map>_minimap.png`) beside it:

| Part | What |
|---|---|
| `ground:<map>` | the terrain: islands and sea floor from the map's height grid, simplified where it is flat, with a ground picture: sea floor by depth, beaches, grass, rock on steep slopes, a darker green where the map's trees stand |
| `ground:<map> rocks` | the map's rock and cliff models, each in its material's colour |
| `structure:<map> buildings` | buildings, lighthouses, landmarks, wharves |
| `water:<map>` | the sea at height 0, over the whole map |

Left out: models under water, animals, birds, vehicles, boats, the trees
themselves (they colour the ground instead) and anything outside the map: the
horizon scenery and the sky effects (clouds, auroras). `.json` counts what was written
and left out.

## Where things are

The level is in the replays' own units and frame: glb `x` = east, `y` = up,
`z` = south (the game's north mirrored), which is how the viewer draws the
tables of this tool (their `flipZ` hint). A replay's ships therefore sail on
the level's sea without any moving or scaling; the viewer loads the level by
itself when a match's `map` names it.

`.json` `bounds` gives the terrain's square (centred on 0), the map's own
bounds and `playable`, the square the minimap shows and battles are fought
in (the map's bounds less two 100-unit chunks on every side).

## Checking a level

`python tools/check_wows_levels.py <converted tables> [--levels <folder>]`
compares extracted levels with converted replays and the game's minimaps:
ship positions on water (at most 0.05 % on land), a shifted or unmirrored
frame putting more of them on land, the `.glb` terrain equal to the game's
heights, and the minimap's land over `playable` matching the terrain's.
It needs the install and your own replays; the tests under `tests/` run on
made-up files only.
