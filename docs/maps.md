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
the rocks and buildings and the ground picture are, and `--no-plants` leaves
the trees and bushes out. In the standalone program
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
| `ground:<map>` | the terrain: islands and sea floor from the map's height grid, simplified where it is flat, with a ground picture (see [Colours](#colours)) |
| `ground:<map> rocks` | the map's island tiles, rock and cliff models: the tiles in the game's ground colours, the others each in its material's colour |
| `structure:<map> buildings` | buildings, lighthouses, landmarks, wharves |
| `plants:<map> <kind>` | the map's trees and bushes, one node per kind (`Spruce_04_winter`, `Palm_02` ...), see [Trees](#trees) |
| `water:<map>` | the sea at height 0, over the whole map |

Left out: models and plants under water, animals, birds, vehicles, boats and
anything outside the map: the horizon scenery and the sky effects (clouds,
auroras). `.json` counts what was written and left out.

## Colours

The islands are built of tile models. Each tile's material mixes up to four
ground layers of the map (snow, rock, moss, sand ...) by the tile's own weight
picture over the tile's own colour picture, and the map's weather adds snow
on faces that look up. Older maps (Islands of Ice, Archipelago ...) build their
islands of models with one colour picture of their own (`landscape_detail`
materials): those take that picture and the weather's snow in the same way.
The level takes these colours from your install:

- each tile's vertices get the mixed colour at their place (below the sea it
  fades into the sea floor's colour);
- the tiles are painted from above into the ground picture, so the terrain
  under and between them shows the same colours: white on winter maps, green
  and sand on tropical ones;
- where no tile lies, the ground picture is made from heights and slopes:
  sea floor by depth, beaches, the land in the tiles' mean colour, rock on
  steep slopes, the trees' leaf colour where they stand.

The weather's snow is an approximation of the game's own shader. `.json`
`parts.groundColour` gives how many tiles were painted, the share of the
picture they cover and the land's mean colour.

## Trees

Every tree and bush the map places (`forest.bin`: hundreds of thousands on a
wooded map) is in the level, each at its own place, turn and size. A kind is
one `plants:` node with the glTF extension `EXT_mesh_gpu_instancing`: one
shape, drawn once per tree, so the file stays small and the viewer draws them
fast. Each kind has two shapes: a near one (a few dozen triangles) and a far
one (a few), listed in the node's `extras.lods`.

The shapes are built by the kind's family - conifer (stacked cones), broad-leaved
tree (a trunk and a round crown), palm (a trunk and fronds), bush (a dome),
cactus (a column) - at the kind's own size (the size its SpeedTree file stores
times the tree's size), in the kind's own colours (its leaf texture's
brighter and darker pixels for leaves and trunk). The game's own tree meshes
are not used. `.json` `parts.plants` lists each kind with its family, number
of trees, tallest height and triangles.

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
