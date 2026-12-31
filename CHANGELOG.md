# Changelog

## 0.16.0

- **See what made your guns better or worse.** Upgrades, signals, commander skills and consumables that change the
  spread, reload, range or turret speed, with the game's own numbers. Also how a ship makes the shells fired at it
  spread wider. Needs your game install while converting; convert older matches again to get it.

### Details

- Influence rows in their own side file `<match>.influences.parquet` (role `influences`, row format 4 in the file's
  metadata), never in the main table: fitted items from the ship's state, consumables while they work, `shootShift`
  as `inflOn` `incoming`; sizes from GameParams; `selfCheck.influences` names the file. Triggered skill
  parts and combat instructions are listed as not recorded.
- A commander skill's triggered part while it was on (`skill:<name>:triggered`), for ships whose class has learnt exactly one
  on-or-off trigger skill: `triggeredSkillsData` is then that skill's own (1 on, 0 off).
- A main battery turret out of action or destroyed, from the ship's module states, until it works again (`turret-out:<n>`,
  `turret-destroyed:<n>`, `inflKind` `damage`).
- A map's or mode's buffs (`state.buffs.buffItems`, read from the ship's create packet, its `state` updates and the
  nested property updates, packet type 35) that change the main battery: `inflKind` `buff`, from the packet that
  added it to the one that took it away, sizes from the buff's entry at its level. `events.buffs` counts every buff
  read, also those that change no gun.
- A volley mostly stopped by an island before its range, none hitting, says so (`reason` `cover`, `stopped`), with
  the flight time from the shells that flew on and no luck judged. Before, the island's half second stood as the
  flight time, and the miss counted as bad luck.
- Two shoot calls with one salvo number at one time no longer swap their shells' volleys: the `shot` rows of a
  volley now hold its own shells (before, a 6+2 split could show as 4+4).
- A hit the reader could not place on a hull, found on the target by the volley's analysis, names that target on
  its `impact` row.
- A volley whose target sank to someone else's fire more than a second before the shells came down, none hitting,
  says so (`reason` `sunk`, no luck judged); a ship sunk before the guns fired is no volley's target.
- The influences side file is written also when none was on (no rows), where the game's parameters were read: it
  says the battle was read for them, so 3DHeat says nothing affected a shot rather than that the game's recordings
  hold none.
- The tests build map levels with a small ground picture: the full 8192 pixels took over 3 GB per test.

## 0.15.0

- **See your aim and your luck for every salvo.** Where you aimed, how the shells spread, whether the lead was
  right, and how many hits that aim should have brought. Needs 3DHeat 0.3.0 to be shown; convert older matches again
  to get it.
- **See the shells that narrowly missed a ship.** Short, over or beside, how far, and from whom.
- **The whole battle is there.** Capture zones and score, smoke screens, power-ups, repairs, the winner, and ships
  sunk out of sight.
- **Islands and trees look like the game's.** They have their own pictures and shapes instead of plain colours.
  Extract your maps again to get this.
- **Converted matches show up in the Library by themselves.** A folder you chose yourself stays as it is, and
  matches converted before stay where they are.
- **Coming from 0.14.0 or older:** updating inside the old program does not work on Windows. Close it, click the
  file that ends in `windows-x64.zip` under **Assets** on this page, unpack it into a new folder and start it from
  there. Your settings stay. You do this only once: after that, updates install themselves. If you use the 3DHeat
  app, it updates its tools for you.

### Details

- What a battle was fought over, read with the game's definitions: the capture zones (`objectives` in the match
  document, who held them and how far captures had come in `<match>.objectives.parquet`), the score over the battle
  (`score`), smoke screens puff by puff (`smoke` rows), arms race power-ups and who took them (`power_up` rows,
  `powerUps`), the health repair parties won back (`heal` rows) and the quick commands (`command` rows).
- `--again`: converts battles once more from what their first conversion kept, for those whose replay file is gone
  ([docs/converting.md](docs/converting.md#without-the-replay-file)).
- `rudder`, `throttle` and `detected` on every position: how a ship was steered, and where it was seen by the enemy.
- The winner also for replays without a results block, from what the battle itself said at its end (`winnerFrom`).
- The completeness count names every kind of item that is not read, and counts what is read by the game's
  definitions as read ([docs/completeness.md](docs/completeness.md)).
- Near misses ([docs/aim.md](docs/aim.md#near-misses)): one `nearmiss` row per main-battery shell and enemy ship it
  narrowly missed (the volley's target and bystanders), out to 150 m from the hull, in the schema every 3DHeat
  converter shares: `missKind` (short, over, beside, cover), `missRole`, `missDistance`, `missRight/Up/Fwd` in the
  ship's own frame, `missPassUp` for short shells, `impactX/Y/Z`, `fromX/Y/Z`, `missCalc` (0 where the replay holds
  the shell's end), `burst` (the volley), `missNear` and, for HE, `missSplash`. Accuracy 14 m
  (`selfCheck.aim.nearAccuracy`), checked on 30 local replays.
- Every conversion checks itself: are all people of the replay there, inside the map, moving at a plausible speed,
  for the whole length, with their kills and the winner? The answer, `good` or `incomplete` with the reason, is in the
  table's footer (`heat3d_check`), in the match document (`selfCheck.check`) and on one `HEAT3D_CHECK` line per file
  (https://github.com/Holdi601/3DHeat/blob/main/docs/converters.md#the-verdict).
- `recorder` in the match document: the player whose own recording this is, by the name in the rows.
- Who won is on every row: `won`, `matchWon`, `round`, `roundEndReason`, read from the battle's result in the replay.
- Ships sunk while the recording player did not see them keep their death and kill, at the last place they were seen
  (`placed` = `last sample`), and ships only ever seen on the minimap have positions too.
- Aim and dispersion of every main-battery volley ([docs/aim.md](docs/aim.md)): one `salvo` row per volley at its
  aim point, with the dispersion ellipse from the gun's parameters (`dispH`, `dispV`, `sigma`; on the water
  `ellipseSide`, `ellipseAlong` with the fall angle `fall`), the target and where it was when the shells arrived,
  the aim's error split into lead (`leadSide`, `leadRange`: against the target's course at the shot) and the
  target's own manoeuvre (`turnSide`, `turnRange`, `targetTurned`), hits against the hits expected with that aim
  and with a perfect one (`hits`, `hitsExpected`, `hitsBest`), and luck and grouping percentiles (`luckP`,
  `spreadP`). Shells carry their `volley` and place in the ellipse (`aimH`, `aimV`), and their `shotId`; impacts
  carry `shotId`, `shot`, `volley`, and `salvoHit` where they struck the volley's target. Calibrated on 30
  replays: the dispersion model holds for 99.4 % of 75,000 shells; the target is the enemy nearest the aim, never
  chosen by the hits; a volley with no shell end in the replay missed; the target box was fitted on each shell's
  own path; and luck is a beta-binomial (`luckBelow`, `luckAt`) whose percentiles come out level. Expected hits
  come within 0.5 % of those counted. Nearer than 10 km the hit chance carries the measured short-range excess, and
  luck is judged from 8 km out (`luckJudged`, `luckRho`); every constant holds on matches it was not fitted on.

- An extract that writes an empty or broken .glb (or any other empty file) is no longer recorded as
  installed: the map fails with "<file>: empty or broken glTF, not installed", and the status shows such a
  file already in the levels folder as `changed`, so the program offers to extract it again.

- Maps: trees in the game's own shape. Each tree kind is its SpeedTree mesh with its leaf atlas (leaves cut out by
  their alpha, drawn from both sides) as the finest level, a thinned crown second and two crossed cards with a
  rendered side picture third; the levels switch at the distances where a tree is about 110 and 40 pixels tall.
  Before, every tree was a coloured stand-in.
- Maps: placed models in their own pictures. Island tiles get a picture baked from their ground layers (each
  layer's texture repeating as in the game, blend weights, overlay, snow on upward faces, sea-floor fade below the
  water line); other models carry their diffuse textures (alpha-tested ones as cut-outs). One glTF primitive per
  material. A map grows by about a fifth.
- Textures shrunk for a map are shrunk channel by channel: Pillow weighted an RGBA picture's colour by its alpha,
  which blackened a ground tile's weight picture wherever its fourth layer's weight (alpha) is 0.
- Maps and packs extracted before 0.15.0 count as outdated, so the program's extract makes them again.
- A check for new maps reads a game's item lists and hashes its big archives again only when the game or the tool changed,
  and no longer holds the PC up while it runs.
- Converted matches go to the 3DHeat library's own folder for the game by default, so they show up in the Library by
  themselves. Matches converted before stay where they are.

## 0.14.0

- Every match is named by what it is: `<Map>/<Map>_<Mode>_<Type>[_<Event>-<Year>][_<TeamA>-vs-<TeamB>]_[<date>-]<id>`, for example
  `Trap/Trap_Domination_Random-T10_2026-11-20-5987920647829166.parquet`. Sorted by name, the matches that belong together
  stand together, so a group is picked and loaded in one go. `_` stands only between the fields; what a file does not say is
  `unknown-mode` or `unknown-type`, never a guess; event and teams are there only when the file names them. A match
  converted before keeps its old name and is still known, so it is not converted twice; `--force` writes it again under
  the new name.
- Each player of the match document has the `tier` of its ship, where the game's files are there.
- Matches converted by 0.13.0 stay up to date in the 3DHeat Library: they hold the same, only their names are older.

## 0.13.0

- `turret` rows for the secondary batteries too. The game does not send where secondaries aim, but it sends each
  shell with the barrel it left: a secondary rests until it first fires, is on its own shell's target as it fires
  and turns there at its traverse speed. Where no shell of its own was in view it takes its battery's target
  about then, if its arc reaches it.
- Shells carry the gun they left (the game's `gunBarrelID`), so only the turret that fired is set on the target,
  at the shell's elevation, and no longer the whole battery.
- `gunfire` rows say the turret for secondaries as for main guns: `gun` is `turret.N` of the model pack.
- Turrets without stops turn: the game writes their arc as 0 to 0 degrees, which held them at rest on several
  ships. Such a turret's `turretYaw` runs on past pi instead of jumping to -pi.
- A turret's rest direction is read from the ship's model (wing turrets that rest abeam), no longer guessed from
  its place along the hull.
- Models: a ship takes the gun, torpedo and other parts made for its top hull. A module names one part per hull and
  the first was taken: 39 ships had an older hull's guns (Dresden 10 of 12, Bogatyr 10 of 14). Extract the models
  again to get those: `heat3d-wows-replay models --only <names>`.

## 0.12.0

- Maps: every placed model (island tiles, rocks, cliffs, buildings, wharves, and now wrecks, boats, vehicles and
  fences) is one `props:<map> <model>` node with `EXT_mesh_gpu_instancing` in the game's own levels of detail:
  the finest as the node's mesh, the coarser in `extras.lods`, the game's switch distances in
  `extras.lodDistances`, `extras.family` (`rock`, `building`, `wreck`, `vehicle`, `fence`). Each placement's
  exact rows (`_ROW0`..`_ROW2`) beside glTF's translation, rotation and scale: many tiles are stretched along
  the map's axes, which glTF's three cannot say. Up to 0.11 the tiles and buildings were melted into two meshes
  at one coarse level each (about 320 triangles a tile): the beaches looked bulky close up. `ground:<map> rocks`
  and `structure:<map> buildings` are gone. Needs a 3DHeat that reads `_ROW0`..`_ROW2` and `lodDistances`;
  an older one draws the new nodes as trees, only turned about the vertical.
- Maps: the terrain at the height grid's full resolution (`medium` was every second point) and kept 0.25 units
  under the island tiles: the grid lies above the tiles (a 4-unit shelf under the beaches), which buried the
  beaches under a stepped shelf. `.json` `parts.terrain.underTiles`. The tiles are painted into the ground
  picture at their finest level.
- Maps: the finer levels of detail of a placed model kept only up to a triangle budget per detail level, so
  rocks and cliffs stay light; tile skirts under the sea take the sea floor's colour.
- Docs: [Maps as levels](docs/maps.md) gains Placed models and Terrain.

## 0.11.1

- `models` works again: 0.11.0 stopped on the first ship (a local name hid the mount reader). A test now checks
  that no function's local name hides a module function it calls.

## 0.11.0

- Replays read by name: with the game's entity definitions for the replay's build (read from your install, kept
  as names and types only under `<levels>/wows/entitydefs/<build>.json`) every call on a ship or on the recording
  player is decoded by its declared types. Used only where the calls decode and agree with what the shape reader
  finds; without them the table is as before.
- Shells: the true launch - direction from the gun's elevation towards the aim point, `value` the muzzle speed
  in m/s, `toX/Y/Z` the aim point; `weapon`, `ammoType`, `ammoGame`, `calibre`. Before, every shell pointed
  nearly straight up (the launch angle and speed were read as a direction).
- Hits: `damageKind`, `damagePart` (citadel, bow, midship, stern), and the damage of each hit where it can be
  known (`matchedBy`: `exact`, `time+attacker`, `group` with `groupDamage`, `none`); damage rows one per part of a
  booking (the recording player's shells and the fire tick booked with them apart).
- Fires and floods per compartment from the ship's own flags (`fire_on`/`fire_off`, `flood_on`/`flood_off`):
  compartment and place on the hull, who set it with what, its damage over its life and ticks, and why it ended
  (burnt out, Damage Control Party, sunk, out of sight).
- Modules (`module`), aim (`aim`), turret turns (`turret`), guns fired (`gunfire`).
- Aircraft squadrons and torpedoes as units with tracks (`unit_start`, `unit`, `unit_end`, `plane_lost`);
  bombs, rockets, skip bombs and depth charges (`drop`).
- Ships on the minimap where the client got no position packet (`position` with `how` minimap), and when a ship
  drops out of sight and is seen again (`lost`, `spotted`).
- Ranges per ship from the ship as fitted and the parameter table (`range`), consumables used (`consumable`) and
  the ranges they switch on (`range_on`); anything the replay does not say is marked in `assumed`.
- Ship models: each turret's `extras` say its `weapon`, `gunId` and hard point.

## 0.10.1

- Maps: the older maps' islands and cliffs (`landscape_detail`, `landscape_multidetail`, `PBS_landscape_detail`
  materials, one `diffuseMap` of their own instead of tile layers) are coloured per vertex from that picture with
  the weather's snow, and painted into the ground picture like the tiles. In 0.10.0 a map built only of them (about
  half the maps: Islands of Ice, Archipelago, Ring, ...) painted no tiles, its land took the fixed green, and the
  winter map Islands of Ice stayed green.

## 0.10.0

- Maps in the game's own ground colours: the island tiles' materials (`pbs_tiled/landscape_*`) mix their four
  ground layers (the `AHArray` texture array, read layer by layer, picked by `g_tilesIndex`) by each tile's
  weight picture (`blendMap`) over the tile's own colour picture (`ODMap`, taken by each layer's
  `g_overlayOpacity`), and the weather's snow (`space.ubersettings`: `falloutIntensity`, `falloutAH`) settles
  on faces that look up. Tiles get these colours per vertex (fading into the sea floor below the sea) and are
  painted from above into the ground picture; where no tile lies, the land takes the tiles' mean colour and
  the trees' leaf colour instead of a fixed green. Winter maps are white instead of green.
- Trees and bushes: every plant of `forest.bin` (its kind table, each tree's size and turn as half floats) as a
  `plants:<map> <kind>` node with `EXT_mesh_gpu_instancing` (translation, rotation as normalised shorts,
  scale) over a near shape and a far shape (`extras.lods`), built by the kind's family at the kind's size (the
  bounding box of its `.stsdk`) in the colours of its leaf texture. Plants under water are left out.
  `map --no-plants` leaves them out. `.json`: `parts.plants`, `parts.groundColour.tilesPainted`,
  `paintedShare`, `landColour`.
- Docs: the command reference documents every subcommand (`catalog`, `models`, `maps`, `map`) with its own
  `--help`; `heat3d-wows-replay --help` lists them.

## 0.9.0

- Maps as 3DHeat levels: `heat3d-wows-replay maps` lists the install's maps (battle maps, operations, event maps,
  the training ocean; not the port), `heat3d-wows-replay map <map ...|all>` writes each one as
  `<levels>/wows/<map>/<map>.glb` with `<map>.json` and the game's minimap. Own readers for `space.settings`
  (bounds), `terrain.bin` (heights: run-length coded, chunked with a three-sample border; every chunk's decoded
  lowest and highest checked against its header), `space.bin` (placed models), the space's own `models.bin` /
  `models.geometry` and `forest.bin` (tree positions). The level holds the terrain (simplified where flat), a
  ground picture made from heights, slopes and trees, the rocks and buildings (one level of detail per model
  by a triangle budget, each in its material's mean colour) and the sea at height 0, in the replays' frame
  (glb z = -game z, the tables' `flipZ`). `--detail low|medium|high`.
- `.json`: terrain, space and playable bounds (the minimap's square: the bounds less two chunks a side), part
  counts, what was left out (models under water, animals, vehicles, boats, and models outside the map: horizon
  scenery and sky effects more than 100 units past the terrain or 300 above or below the sea).
- The app: **Maps from the install**, and `status` / `extract` list and write new or changed maps (a map's
  sources are its space's package files). `plugin.json` declares the `maps` capability.
- `tools/check_wows_levels.py`: ships of converted replays on water, the frame against shifted and
  unmirrored ones, the `.glb` terrain against the game's heights, the minimap over the playable square.

## 0.8.0

- Normal and metal/roughness maps on the finest level (`lod0`) of each ship: the material's `normalMap` as
  glTF `normalTexture` (the game's map holds x and y in red and green with +y up, as glTF; checked on the real
  maps, whose height field only adds up that way; its blue channel is not z, so z is rebuilt), its
  `metallicGlossMap` and `ambientOcclusionMap` as `metallicRoughnessTexture` (red = ambient occlusion where the
  material has its own map, then also `occlusionTexture`; green = roughness = 1 - the game's gloss in red; blue
  = metalness, the game's green). JPEG quality 90, at most 512 px, at most about 2 MB per ship (the densest
  halved first). `lod1` and `lod2` reference no maps: they carry the material's average roughness and
  metalness as `roughnessFactor` / `metallicFactor`.
- Native permoflages: a ship the game gives a permanent camouflage of its own (`nativePermoflage`: black ships,
  many tier X and premium ships; 636 of 1,257 ships in the current build, 538 with a camouflage drawn from
  `camouflages.xml`, 133 with their own models) is written as the game draws it by default: the permoflage's
  own hull and mount models where it has them (`hullConfig` / `nodesConfig`), and its camouflage baked into the
  base colour of each material it repaints. The camouflage entry for the ship is the one naming it, else one
  of its ship groups; its texture per part category (`Hull`, `DeckHouse`, `Bulge`, `Gun`, `Director`, `Misc`,
  `Wire`, else `Tile`) is sampled at the part's texture coordinates times the category's scale; with a colour
  scheme it is a colour index (black, red, green, blue = colours 0 to 3 of the first scheme, linear, their alpha
  = cover), without one its colour is the paint. It goes on where the blue channel of the material's metal/gloss
  map (the paint mask) is set, shaded by the base texture's own light and dark. Metal/gloss changes of a
  camouflage are not baked.
- Such a ship has glTF material variants (`KHR_materials_variants`, used, not required): the permanent
  camouflage (`extras.default: true`, `source: "permanent"`, `label`) and the base paint (`base`, `source:
  "default"`); `primitive.material` is the permanent look, and each repainted primitive on every level has its
  `mappings`. At most about 3 MB of images per extra look. `model-pack.json` lists the variants per ship
  (`variants`) and the permoflage (`permoflage`). `--no-permoflages` writes every ship in its base paint and
  base models, as before.
- The unit file's `asset.extras.version` is 3 and each ship's `key` changes, so packs written before are seen
  as out of date. Ships are about 10-15 % larger (a battleship about 13 MB, a carrier about 17 MB).
- The app's `status` calls a ship pack (and catalogue) written before 0.8.0 outdated (there was no output version),
  so the normal extract writes it again with the version 3 unit files.

## 0.7.0

- `models` writes each ship with its materials and base-colour textures: every render set's material file
  (`.mfm`, read from the asset database's material table) gives its shader, flags and `diffuseMap`; that
  texture is read from the game's DDS files (the `.dds` and its larger levels `.dd0`, `.dd1`, ...) and embedded
  as JPEG (quality 85), or PNG where the material is alpha-tested or glass. Each image at most 1,024 px on its
  longest side, at most about 3 MB of images per ship (the image with the most pixels per square metre is
  halved first); one image per texture, shared by every level and material that uses it.
- A part's mesh has one primitive per material, its vertices shared: `TEXCOORD_0` (the game's coordinates,
  stored moved by half the texture, put back), `COLOR_0` (the texture's colour at that place, blurred, so a
  draw without the texture keeps the ship's colours) and the material: `baseColorTexture`, `alphaMode`
  `MASK` with the game's cutoff for alpha-tested grilles and nets, `BLEND` for glass, `doubleSided` for
  rigging and rails (the wire shaders), alpha-tested parts and where the material says so, `extras.kind`
  `glass` / `emissive`. Texture seams are kept when vertices are welded.
- Where a level was simplified (the far level gathered on a grid), each piece keeps its material, drawn in
  its colour (a colour-only twin of the material without the texture).
- The look is the ship's own paint before camouflage (the texture the game draws without one); normal,
  metal/gloss, ambient-occlusion and detail maps are not written. A texture missing from the install or
  unreadable leaves its material its colour only and is listed at the end of the run.
- The unit file's `asset.extras.version` is 2 and each ship's `key` changes, so packs written before are seen
  as out of date. `--no-textures` writes shapes only, as before. Ship files are about 2.3 times larger (a
  battleship about 12 MB, a carrier about 16 MB): texture coordinates and colours per vertex, and vertices
  split along texture seams.
- New dependency: Pillow (DDS decoding, JPEG and PNG).

## 0.6.1

- The far level (`lod2`) is light: the game's coarsest level with 600 to 8,000 triangles over the whole ship;
  where the game has none, its coarsest level above that brought down to about 8,000 triangles by gathering
  vertices on a grid, each piece on its own (`packglb.cluster`: no torn decks or hull, unlike edge-collapse
  decimation, which opened holes in a carrier's deck; every part and joint kept). `lod0` (the game's finest whole) and `lod1` (the game's next) are unchanged.
  A battleship's far level drops from about 36,000 to 8,000 triangles, a carrier's from 59,000.

## 0.6.0

- `models` writes each ship as the game draws it instead of its armour shell: the hull sections with the
  superstructure, and every module of the top configuration on its mount point (main and secondary turrets,
  AA mounts, directors, finders, radars, torpedo tubes, catapults, the flag pole; a mount on a turret turns
  with it). Read from the game's asset database (`content/assets.bin`: models, visuals, skeletons, render sets,
  levels of detail) and the meshoptimizer-coded `.geometry` buffers, with decoders written for this tool
  (`meshopt.py`, `geometry.py`, `assetsbin.py`, `shipvisual.py`).
- Turrets are `turret.N` (yaw about the turret's own bone, `rest`: the way it was built facing, an after turret
  aft) with their guns as `gun.N` (pitch about the gun bone), main battery first, then the secondaries.
  Rigging, rails and the flag pole are `aerial`.
- Levels of detail are the game's own: `lod0` the finest whole (never simplified), `lod1` the game's next,
  `lod2` the first after that with at least 600 triangles; each level as the game draws it at that distance
  (modules at their own level there, left out where the game no longer draws them). A part over 65,000
  vertices is split into `hull`, `hull.2`, ... for the viewer.
- Left out: the broken section ends and their insides, shown only once a ship breaks apart.
- The armour plates stay under `dm` by thickness; they and the scale now come from the top hull. A ship whose
  drawn model cannot be read keeps the armour shell as before.
- The pack is much larger than before (a battleship about 5-9 MB, a destroyer about 4 MB).

## 0.5.0

- Every row says which side of the map its team plays (`mapSide` 1 / 2, `mapSideFrom`): battles recorded
  by different players line up, the same team assignment in Excel, Python or 3DHeat.
- Side 1 is the team that starts in the south of the map (west, where the two starts lie east and west),
  found from where each team's ships first appear; `team` stays `ally` / `enemy` of the recording player,
  rows of no team get `mapSide` 0 (`unknown`). The rule is the one every 3DHeat replay reader uses
  ([map sides](https://github.com/Holdi601/3DHeat/blob/main/docs/map-side.md)).
- The match document's `selfCheck.mapSide`: the rows per side and which team has each side.

## 0.4.0

- The catalogue (`catalog`) also lists every consumable (`gadget`: its kind, reload, duration and
  charges) and every upgrade (`equipment`: its slot, tiers and ship classes), with the game's English
  names.
- New-content hooks for the extractor kit: the catalogue and the model pack as content made from the
  newest build's package index (`contents`, `extract_content`), and the install's item ids by kind
  (`catalog_items`: ships, shells and torpedoes, consumables, upgrades), so new ships and consumables
  after a game update are listed by id.
- The shared app (3DHeat extractor kit) with new-content detection: `status --json` reports the content
  entries (catalogue, models) and the install's new items beside the maps, `extract --content` /
  `extract content:<id>`, and `check-new [--json] [--auto-extract]`, the unattended check that skips the
  game while it runs or updates and extracts only what is new (never replaces files).
- Maps extracted before the extract record (`.heat3d-extract.json`) existed are no longer all called
  outdated: when every output is newer than the game files it was made from it counts as current
  (`"untracked": true` in `status --json`, not recorded), otherwise outdated. A game file rewritten
  within the same second as its record is compared by its content.
- `plugin.json`: the manifest 3DHeat's Games page reads to know what this tool does, which games it is
  for and how to call it. The release archive carries it and the tool's icon (`icon-64.png`) beside the
  program.

## 0.3.0

- Its own icon: the 3DHeat cube with a text badge for its game (letters in 3DHeat's colours), as the
  program, window, taskbar and docs icon.
- A new window: the 3DHeat look in dark and light (follows the system, switchable), the logo and
  icon, sharp at any display scaling. Four steps: find the game (each requirement with its fix),
  choose (maps ticked when there is something to do, filters, search; jobs with their fields
  inline), work (progress, time left, cancel), done (open in 3DHeat, open the output folder, and
  for a failure what went wrong and what to do, copy details, report a problem).
- No console window on Windows: the program is a window program. From a terminal it still prints
  as before; `heat3d-wows-cli.cmd` beside it waits for it in a terminal and passes its exit code.
- The update offer in the same look: Update now / Later / Skip this version, and "Update
  automatically" from the dialog.
- CI draws every page and dialog of the window (on Linux under a virtual display) and checks the
  Windows build is a window program.
- `heat3d-wows convert <replay>... -o <out> [--progress-json]` and `heat3d-wows info <replay> --json` (what the
  replay says about its match, read from its header without converting it), the same verbs in every
  3DHeat replay reader; the old command lines work as before.

## 0.2.0

- A standalone program for Windows, Linux (also Steam Deck) and macOS (no Python needed), built by CI with a `SHA256SUMS` file.
  Without arguments it opens a window: what is found and what is missing, and the conversions as buttons.
- `status --json` and `--check --json` for the 3DHeat app's Extractors panel; a replay reader has no maps, so
  `extract` has nothing to do.
- Updates ask first (update now / later / skip this version) unless automatic updates were chosen
  (`--auto-update`, the window's checkbox, or `HEAT3D_AUTO_UPDATE=1`).
- The install is found in Steam libraries on Windows, Linux (native, flatpak, Steam Deck) and macOS, in
  the launcher's `Games` folders, and in `~/Games` and Wine/Lutris prefixes on Linux.
- `catalog`: every ship, shell, torpedo and bomb of the installed game with
  names and numbers (`catalog.json`, format `3dheat-catalog`).
- `models`: each ship's armour model as a local model pack for the viewer:
  the hull at three levels of detail and the plates by thickness.
- Replays name every ship from the catalogue when it is there and no
  `--ship-names` is given.

## 0.1.0

- `--version` prints the command's name with the version
  (`heat3d-wows-replay 0.1.0`), as the other 3DHeat converters do.
- Documentation: a page for beginners, a key table for the match document,
  generated reference pages, no real map names or replay figures.

- Every ship's position, heading, pitch and roll while the client saw it;
  every sinking where it happened.
- Hits and health, every shell and torpedo fired, where shells ended (on a
  ship: the point in its own frame), chat, the recording player's damage
  statistics, the results of 15.x clients.
- Ship names from a JSON file (`--ship-names`).
- Nothing lost: the sidecar keeps every item not read whole, and the
  self-check counts each kind.
- Installs with one pip line from the release zip, no Git needed; a pip install knows its version and updates itself with pip when a newer release is out.
- README: a quick start for new users.

## Docs

Where each feature is documented:

| Feature | Page |
|---|---|
| installing, updates | [Installing](docs/installing.md), [Before you start](docs/before-you-start.md) |
| converting, options (`--ship-names`), messages, exit status | [Converting replays](docs/converting.md), [Command reference](docs/cli-reference.md) |
| positions, heading, pitch, roll, units | [The table](docs/table.md) |
| sinkings, hits, shells, torpedoes, impacts | [The table](docs/table.md) (events) |
| players, chat, damage statistics, results | [The match document](docs/match-document.md) |
| every column and its type | [Column list](docs/columns.md) |
| the format, and how the reading was checked | [How it reads a replay](docs/how-it-reads.md) |
| sidecar, self-check | [Completeness](docs/completeness.md) |
| what it reads, licence | [Terms and licence](docs/terms.md) |
| releasing | [Maintaining](docs/maintaining.md) |
