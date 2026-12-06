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
about theirs; an after turret is marked as built facing aft), AA mounts,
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

Each ship is painted as in the game without camouflage: every part has one
primitive per material, with the material's base-colour texture (from the
game's DDS files, at most 1,024 px, JPEG; PNG where it is alpha-tested), texture
coordinates and a colour per vertex (the texture's colour there, for a draw
without the texture). Grilles and nets are alpha-tested (`MASK` with the game's
cutoff), glass is `BLEND`, rigging and rails are drawn from both sides. At most
about 3 MB of images per ship. Normal, gloss and detail maps are not written.
`--no-textures` writes the shapes only.

Ships are large: a battleship is about 12 MB, a carrier about 16 MB, the whole
pack over 10 GB (about 5 GB with `--no-textures`).
`--only Yamato` builds just the ships whose name contains it.

Both stay on your machine; nothing is uploaded or shared.
