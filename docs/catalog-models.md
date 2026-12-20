---
title: Catalogue and models
nav_order: 6
---

# Catalogue and models: `catalog`, `models`

```
heat3d-wows-replay catalog    # every ship, shell, torpedo, consumable, upgrade: $HEAT3D_LEVELS/wows/catalog.json
heat3d-wows-replay models     # each ship's model: $HEAT3D_LEVELS/model-packs/wows/
```

Without `HEAT3D_LEVELS` both write into the current folder; `-o` names another
place. The game is found in the Steam libraries and in `X:\Games`; `--game`
names its folder (the one holding `bin` and `res_packages`).

**`catalog`** lists every ship with its English name, class, nation, tier,
group, size, speed and health, and every shell, torpedo and bomb with its
calibre, kind, damage and penetration numbers, every consumable (`gadget`:
its kind, reload, duration and charges) and every upgrade (`equipment`: its
slot, tiers and ship classes). The viewer names, groups and
filters ships with it, and the converter uses it to name the other ships of a
replay (a replay stores only their numbers).

**`models`** writes each ship as the game draws it, scaled to metres, one
`.glb` per ship: the hull sections with the superstructure, and every module
the ship carries in its top configuration on its mount point: main and
secondary turrets (each turret turns about its own pivot, its guns elevate
about theirs; an after turret is marked as built facing aft; each turret's
`extras` say its `weapon`, `main_gun` or `secondary_gun`, its `gunId`, the
game's gun number in the replay's turret rows, and its hard point `hp`), AA mounts,
directors, finders, radars, torpedo tubes and catapults. Rigging, rails and the
flag pole are `aerial` (drawn, not counted in the ship's size). Three levels of
detail: the game's finest whole (`lod0`), the game's next one (`lod1`), and a
light far level (`lod2`): the game's coarsest level with 600 to 8,000
triangles, or, where it has none, one simplified part by part to about 8,000;
a part
of more than 65,000 vertices is split (`hull`, `hull.2`, ...). Beside it, under
`dm`, the armour plates the game resolves hits against, grouped by thickness in
millimetres, so hits can be coloured by the plate they struck. Left out: the
broken section ends the game shows only once a ship breaks apart. A ship whose
drawn model cannot be read gets its armour shell as its hull.

Each ship is painted as in the game: every part has one primitive per
material, with the material's base-colour texture (from the game's DDS files,
at most 1,024 px, JPEG; PNG where it is alpha-tested), texture coordinates and a
colour per vertex (the texture's colour there, for a draw without the texture).
Grilles and nets are alpha-tested (`MASK` with the game's cutoff), glass is
`BLEND`, rigging and rails are drawn from both sides. At most about 3 MB of
base-colour images per ship.

On the finest level (`lod0`) each material also has its normal map
(`normalTexture`, glTF's +Y-up convention, the game's own) and its metal and
gloss as glTF's metal/roughness map (`metallicRoughnessTexture`: red = ambient
occlusion where the material has its own map, then also `occlusionTexture`;
green = roughness = 1 - gloss; blue = metalness), each at most 512 px, JPEG, at
most about 2 MB per ship. The coarser levels use the material's average
roughness and metalness as numbers. Detail maps are not written.

A ship the game gives a permanent camouflage of its own (its native
permoflage: black ships, many tier X and premium ships) is drawn in that look:
with its own hull and mount models where the permoflage has them, and the
camouflage painted into the base colour as the game composes it (the
camouflage texture as colour index into the first colour scheme, or as paint
colour, on the painted areas the material's paint mask marks). The ship's base
paint is kept as a second look: glTF material variants
(`KHR_materials_variants`; the permanent camouflage is the default, the base
paint the variant named `base`), listed in `model-pack.json` under `variants`.
Other camouflages (bought, limited or event ones) are not written. The
camouflage's metal/gloss changes are not baked. `--no-permoflages` draws every
ship in its base paint and base models.
`--no-textures` writes the shapes only.

Ships are large: a battleship is about 13 MB, a carrier about 17 MB, the whole
pack about 14 GB (about 5 GB with `--no-textures`).
`--only Yamato` builds just the ships whose name contains it.

Both stay on your machine; nothing is uploaded or shared.
