---
title: Command reference
nav_order: 90
---

# Command reference

This page is generated from the code by `tools/gen_docs_reference.py`; do not edit it by hand.
The other pages explain each command step by step.

## `heat3d-wows-replay`

```text
usage: heat3d-wows-replay [-h] -o OUT [--force] [--again] [--ship-names JSON]
                          [--game GAME] [--version]
                          replays [replays ...]

World of Warships replays into 3DHeat tables

positional arguments:
  replays            .wowsreplay files, or folders searched for them

options:
  -h, --help         show this help message and exit
  -o, --out OUT      folder to write into (a folder per map inside)
  --force            convert again what is already written
  --again            the inputs are battles converted before (.3dheat, or .match.json
                     with .messages.parquet beside it): convert them once more from
                     the packets they kept, without the replay file
  --ship-names JSON  a JSON object of shipId -> ship name; replays carry only the
                     number for every ship but the recording player's (default: the
                     ship catalogue, `catalog`, when it is under HEAT3D_LEVELS)
  --game GAME        the World of Warships folder, for turrets, hits by kind, fires,
                     floods and modules (default: found in the Steam libraries and
                     X:/Games; without it those are left out)
  --version          show program's version number and exit

other commands (heat3d-wows-replay <command> --help for each):
  catalog   the ship catalogue from your install: ships, shells, torpedoes, consumables, upgrades
  models    each ship's 3D model with its armour from your install, as a local model pack
  maps      list the maps of your install
  map       maps from your install as 3DHeat levels: islands in the game's colours, rocks, buildings, trees
```

### `heat3d-wows-replay catalog`

```text
usage: heat3d-wows-replay catalog [-h] [-o OUT] [--game GAME]

every ship, shell, torpedo, consumable and upgrade with names and numbers
(catalog.json)

options:
  -h, --help     show this help message and exit
  -o, --out OUT  where to write (default under $HEAT3D_LEVELS, else the current
                 folder)
  --game GAME    the World of Warships folder (default: found in the Steam libraries
                 and X:/Games)
```

### `heat3d-wows-replay models`

```text
usage: heat3d-wows-replay models [-h] [-o OUT] [--game GAME] [--only ONLY [ONLY ...]]
                                 [--no-textures] [--no-permoflages]

each ship as the game draws it (hull, turrets, every mount, the game's levels of
detail, its base-colour textures) with its armour plates, as a local model pack for
the viewer (model-pack.json + one .glb each)

options:
  -h, --help            show this help message and exit
  -o, --out OUT         where to write (default under $HEAT3D_LEVELS, else the current
                        folder)
  --game GAME           the World of Warships folder (default: found in the Steam
                        libraries and X:/Games)
  --only ONLY [ONLY ...]
                        just the ships whose parameter name contains these
  --no-textures         shapes only: no materials, colours or images (a smaller pack)
  --no-permoflages      every ship in its base paint and base models (no native
                        permanent camouflage, no material variants)
```

### `heat3d-wows-replay maps`

```text
usage: heat3d-wows-replay maps [-h] [--json] [--game GAME]

the maps of the installed game (battle maps, operations, events)

options:
  -h, --help   show this help message and exit
  --json       as JSON
  --game GAME  the World of Warships folder (default: found in the Steam libraries and
               X:/Games)
```

### `heat3d-wows-replay map`

```text
usage: heat3d-wows-replay map [-h] [-o OUT] [--detail {high,low,medium}] [--force]
                              [--no-plants] [--game GAME]
                              maps [maps ...]

each map as a 3DHeat level: terrain in the game's ground colours, the sea at height 0,
rocks, buildings and trees; <out>/<map>/<map>.glb with <map>.json and the minimap

positional arguments:
  maps                  space names as replays name them (44_Path_warrior), or all

options:
  -h, --help            show this help message and exit
  -o, --out OUT         the World of Warships levels folder (default
                        <HEAT3D_LEVELS>/wows)
  --detail {high,low,medium}
                        terrain triangles, the placed models' finest levels and ground
                        image size (default medium)
  --force               extract again what is already written
  --no-plants           leave the trees and bushes out (the ground still shows their
                        colour)
  --game GAME           the World of Warships folder (default: found in the Steam
                        libraries and X:/Games)
```
