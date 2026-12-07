"""
World of Warships' catalogue and local model pack, from your own install.

`catalog`: every ship (name, class, nation, tier, group, size, speed, health) and every shell, torpedo and bomb
(calibre, kind, damage, speed, penetration numbers) of the parameter table, every consumable (`gadget`: its kind,
reload, duration and charges) and every upgrade (`equipment`: its slot, tiers and ship classes), with the game's
English names, in the viewer's catalogue format (`3dheat-catalog`, version 1).

`models`: each ship as the game draws it, scaled to metres, as one `.glb` per ship plus `model-pack.json`: the hull
sections with every mounted module (turrets as `turret.N` turning about their yaw bone with their guns as `gun.N`
pitching about theirs, secondaries, AA mounts, directors, radars; rigging and the flag pole as `aerial`) at the
game's own levels of detail (`shipvisual`, read from the asset database and the meshoptimizer-coded geometry), the
top configuration's hull; a ship with a native permoflage (the look the game gives it by default: black ships,
tier X and premium permanent camouflages) as that look, the base paint as a second glTF material variant
(`camouflage`). Under `dm` the armour model (the plates the game resolves hits against) keeps each plate
group's thickness in mm (`extras.mm`, from the hull's `armor` table), so hits can be coloured by plate. A ship whose
drawn model cannot be read gets its armour shell, simplified, as its hull. Every part keeps its materials,
base-colour textures and, on the finest level, normal and metal/roughness maps (`textures`; off with
`textures_on=False`; permoflages off with `permoflages=False`). The pack is for this machine only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

import numpy as np

import struct
from collections import OrderedDict

from . import armour, assetsbin, camouflage, gamefiles, geometry, packglb, shipvisual, textures

GAME = "wows"
#: The game's models are at this fraction of the real size; checked against each hull's stated length.
MODEL_SCALE = 15.0
#: The unit file's format (`asset.extras.version`): 2 = parts may hold several primitives, one per material, with
#: texture coordinates, colours and base-colour images; 3 = also normal and metal/roughness maps on the finest
#: level and the native permoflage as glTF material variants (KHR_materials_variants).
UNIT_VERSION = 3
BUDGETS = (14000, 4000, 1000)  # the armour shell's levels, for a ship whose drawn model cannot be read
ASSETS = "content/assets.bin"
SPECIES = {"Battleship": "battleship", "Cruiser": "cruiser", "Destroyer": "destroyer", "AirCarrier": "carrier",
           "Submarine": "submarine", "Auxiliary": "auxiliary"}
PROJECTILE_NUMBERS = {"bulletDiametr": "calibre", "alphaDamage": "damage", "bulletSpeed": "speed",
                      "bulletMass": "mass", "bulletKrupp": "krupp", "alphaPiercingHE": "hePenetration",
                      "bulletDetonatorThreshold": "fuseThreshold", "bulletRicochetAt": "ricochetAt",
                      "bulletAlwaysRicochetAt": "alwaysRicochetAt", "maxDist": "range"}
CONSUMABLE_NUMBERS = {"reloadTime": "reload", "workTime": "duration", "numConsumables": "charges",
                      "preparationTime": "preparation", "distShip": "shipRange", "distTorpedo": "torpedoRange"}


def _ships(gp: dict) -> dict[str, dict]:
    return {k: v for k, v in gp.items() if isinstance(v, dict) and (v.get("typeinfo") or {}).get("type") == "Ship"}


def _hulls(ship: dict) -> list[dict]:
    """The ship's hull modules, stock first (`A_Hull`, `B_Hull`, ...)."""
    return [ship[k] for k in sorted(ship) if k.endswith("_Hull") and isinstance(ship[k], dict) and ship[k].get("model")]


def _name(texts: dict[str, str], index: str, fallback: str) -> str:
    return texts.get(f"IDS_{index}") or fallback


def build_catalog(gp: dict, texts: dict[str, str], *, game_build: str = "", source: str = "") -> dict:
    items = []
    for key, s in _ships(gp).items():
        info = s["typeinfo"]
        index = s.get("index", "")
        name = _name(texts, index, key.split("_", 1)[-1].replace("_", " "))
        hull = (_hulls(s) or [{}])[0]
        size = hull.get("size") or ()
        numbers = {k: v for k, v in (("tier", s.get("level")), ("health", hull.get("health")),
                                     ("maxSpeed", hull.get("maxSpeed")), ("length", size[0] if size else None),
                                     ("beam", size[1] if len(size) > 1 else None), ("draft", hull.get("draft")),
                                     ("tonnage", hull.get("tonnage"))) if isinstance(v, (int, float))}
        items.append({
            # The id as replays name a ship ("PJSB010-Nagato-1944"); `param` is the parameter table's own name.
            "id": key.replace("_", "-"), "param": key, "key": name, "kind": "vehicle", "name": name,
            "longName": texts.get(f"IDS_{index}_FULL", name),
            "class": SPECIES.get(info.get("species"), str(info.get("species", "")).lower()),
            "group": s.get("group", ""), "nation": info.get("nation", ""),
            "aliases": [index, key, str(s.get("id", ""))],
            "model": f"model-packs/{GAME}/{key.lower()}.glb", "numbers": numbers,
        })
    for key, p in gp.items():
        if not isinstance(p, dict) or (p.get("typeinfo") or {}).get("type") != "Projectile":
            continue
        index = p.get("index", "")
        numbers = {n: p[k] for k, n in PROJECTILE_NUMBERS.items() if isinstance(p.get(k), (int, float)) and p.get(k)}
        if "calibre" in numbers:
            numbers["calibre"] = round(numbers["calibre"] * 1000)  # mm
        items.append({
            "id": key, "key": _name(texts, index, key), "kind": "weapon", "name": _name(texts, index, key),
            "class": str(p["typeinfo"].get("species", "")).lower(), "group": p.get("ammoType", ""),
            "nation": p["typeinfo"].get("nation", ""), "aliases": [index], "model": "", "numbers": numbers,
        })
    items += _consumables(gp, texts) + _upgrades(gp, texts)
    return {"format": "3dheat-catalog", "version": 1, "game": GAME, "gameBuild": game_build, "source": source,
            "items": items}


def _typed(gp: dict, kind: str) -> dict[str, dict]:
    return {k: v for k, v in gp.items() if isinstance(v, dict) and (v.get("typeinfo") or {}).get("type") == kind}


def _text(texts: dict[str, str], key: str, fallback: str) -> str:
    return (texts.get(key) or fallback).replace(" ", " ")


def _consumables(gp: dict, texts: dict[str, str]) -> list[dict]:
    """Every consumable (the parameter table's `Ability` entries) as a `gadget`: its kind and numbers."""
    out = []
    for key, a in sorted(_typed(gp, "Ability").items()):
        variant = next((v for v in a.values() if isinstance(v, dict) and "consumableType" in v), {})
        numbers = {n: variant[k] for k, n in CONSUMABLE_NUMBERS.items()
                   if isinstance(variant.get(k), (int, float)) and not isinstance(variant.get(k), bool)}
        name = _text(texts, f"IDS_DOCK_CONSUME_TITLE_{key.upper()}", key.split("_", 1)[-1])
        out.append({
            "id": key, "key": name, "kind": "gadget", "name": name,
            "class": str(variant.get("consumableType", "")), "group": a["typeinfo"].get("nation", ""),
            "nation": "", "aliases": [a.get("index", ""), str(a.get("id", ""))], "model": "", "numbers": numbers,
        })
    return out


def _upgrades(gp: dict, texts: dict[str, str]) -> list[dict]:
    """Every upgrade (`Modernization`) as `equipment`: its slot, the tiers and ship classes it fits."""
    out = []
    for key, m in sorted(_typed(gp, "Modernization").items()):
        name = _text(texts, f"IDS_TITLE_{key.upper()}", key.split("_", 1)[-1].replace("_", " "))
        numbers = {"slot": m["slot"]} if isinstance(m.get("slot"), int) else {}
        out.append({
            "id": key, "key": name, "kind": "equipment", "name": name, "class": "upgrade",
            "group": ",".join(SPECIES.get(s, str(s).lower()) for s in (m.get("shiptype") or [])),
            "nation": "", "aliases": [m.get("index", ""), str(m.get("id", ""))], "model": "", "numbers": numbers,
            "tiers": [t for t in (m.get("shiplevel") or []) if isinstance(t, int)],
        })
    return out


def item_ids(catalog: dict) -> dict[str, list[str]]:
    """The catalogue's item ids by kind (`vehicle` = ship, `weapon` = shell/torpedo/bomb, `gadget`, `equipment`)."""
    out: dict[str, list[str]] = {}
    for it in catalog.get("items", []):
        out.setdefault(it.get("kind", ""), []).append(it["id"])
    return {k: sorted(v) for k, v in out.items()}


def install_catalog(game: Path, *, source: str = "") -> dict:
    """The catalogue the install holds now (not written)."""
    pk = gamefiles.Packages(game)
    return build_catalog(gamefiles.game_params(pk), gamefiles.messages(pk), game_build=pk.build.name, source=source)


def load_assets(pk: gamefiles.Packages) -> assetsbin.Assets | None:
    """The install's asset database (where each `.model` and `.visual` is), or None where it cannot be read."""
    try:
        return assetsbin.Assets(pk.read(ASSETS))
    except (KeyError, ValueError, OSError, struct.error):
        return None


def load_camouflages(pk: gamefiles.Packages) -> camouflage.Camouflages | None:
    """The install's camouflage table (`camouflages.xml`), or None where it cannot be read."""
    try:
        return camouflage.Camouflages(pk.read("camouflages.xml"))
    except (KeyError, ValueError, OSError, SyntaxError):
        return None


class _Geometries:
    """The `.geometry` files read so far (the modules many ships share stay, the oldest go first)."""

    def __init__(self, pk: gamefiles.Packages, keep: int = 160):
        self.pk, self.keep = pk, keep
        self.cache: OrderedDict[str, geometry.Geometry | None] = OrderedDict()

    def __call__(self, path: str) -> geometry.Geometry | None:
        if path in self.cache:
            self.cache.move_to_end(path)
            return self.cache[path]
        try:
            g = geometry.Geometry(self.pk.read(path)) if path in self.pk.files else None
        except (ValueError, struct.error):
            g = None
        self.cache[path] = g
        while len(self.cache) > self.keep:
            self.cache.popitem(last=False)
        return g


def built_from_levels(levels: list[shipvisual.Level], joints: dict, paint: textures.Paint | None = None) -> packglb.Built:
    """The pack's three levels from the game's: full = the finest whole, coarse = the game's next, far = the game's
    coarsest after it with `packglb.FAR_MIN` to `packglb.FAR_MAX` triangles (a light level for ships far away);
    where the game has none, its coarsest with at least `FAR_MIN` brought down to about `FAR_MAX` (`packglb.simplify_parts`). Only
    where the game has no further level at all is one simplified from the level before. With `paint`, every piece
    keeps its material and texture coordinates (a simplified one its material's colour)."""
    picks, far_budget = packglb.chain([lv.tris for lv in levels], packglb.FAR_MIN, packglb.FAR_MAX)
    lods: list[packglb.Lod] = []
    for k in range(len(BUDGETS)):
        if k < len(picks):
            lv = levels[picks[k]]
            pieces: dict[str, list] = {}
            for p in lv.pieces:
                if paint is None:
                    pieces.setdefault(p.part, []).append((p.v, p.f))
                else:
                    pieces.setdefault(p.part, []).append((p.v, p.f, paint.attrs(p.v, p.f, p.uv, p.mfm, k == 0)))
            if k == 2 and far_budget:
                pieces = packglb.simplify_parts(pieces, far_budget)
            attrs: dict = {}
            parts, cut = packglb.fit_parts(pieces, attrs=attrs)
            cut = cut or (k == 2 and bool(far_budget))
            lods.append(packglb.Lod(parts, sum(len(f) for _, f in parts.values()), cut, lv.source, attrs))
        else:
            prev = lods[-1]
            budget = min(packglb.FAR_MAX, max(packglb.FAR_MIN, prev.tris // 3))
            src = {n: _by_material(vf, prev.attrs[n]) if n in prev.attrs else [vf] for n, vf in prev.parts.items()}
            attrs = {}
            parts, _cut = packglb.fit_parts(packglb.simplify_parts(src, budget), attrs=attrs)
            lods.append(packglb.Lod(parts, sum(len(f) for _, f in parts.values()), True, prev.source, attrs))
    built = packglb.Built(lods, joints={k: v for k, v in joints.items() if k in lods[0].parts})
    if paint is not None:
        built.materials, built.images, paint.facts = paint.finish()
        built.variants = paint.facts.pop("variants", [])
    return built


def _by_material(vf: tuple[np.ndarray, np.ndarray], a: dict) -> list[tuple]:
    """A part with materials as one piece per material (for simplifying it further)."""
    v, f = vf
    out = []
    for m in np.unique(a["mat"]).tolist():
        sel = f[a["mat"] == m]
        used = np.unique(sel)
        out.append((v[used], np.searchsorted(used, sel), {"uv": None, "col": a["col"][used], "mat": m}))
    return out


def ship_model(pk: gamefiles.Packages, ship: dict, assets: assetsbin.Assets | None = None,
               geometries: Callable[[str], geometry.Geometry | None] | None = None,
               tex: textures.Textures | None = None, look: camouflage.Native | None = None,
               maps: bool = True) -> tuple[packglb.Built, dict] | None:
    """A ship's pack model and its facts, or None without one: the game's drawn model (hull sections, turrets, every
    mounted module, `shipvisual`) at the game's own levels of detail where the asset database has it, else the armour
    shell simplified; under `dm` the armour plates by thickness either way. The top configuration's hull. With
    `tex`, the drawn model keeps its materials, base-colour textures and (`maps`) normal and metal/roughness maps
    (`textures`). With the ship's native permoflage (`look`, `camouflage.native`) the model is drawn as the game
    draws it by default: the permoflage's own hull and mount models where it has them, its camouflage as the
    default material variant and the base paint as a second one."""
    facts: dict = {}
    if look is not None:
        facts["permoflage"] = look.key
        if look.geometry:
            ship = camouflage.with_models(ship, look.entry)
            facts["permoflageModels"] = True
    hull, comps = shipvisual.config(ship)
    if not hull or not hull.get("model"):
        return None
    geo = hull["model"].rsplit(".", 1)[0] + ".geometry"
    if geo not in pk.files:
        return None
    pieces = armour.armour_pieces(pk.read(geo))
    if not pieces:
        return None
    allt = np.concatenate([t for _, t in pieces])
    extent = float(allt[..., 2].max() - allt[..., 2].min())
    stated = (hull.get("size") or (0,))[0]
    scale = MODEL_SCALE
    if stated and extent and abs(stated / extent - MODEL_SCALE) / MODEL_SCALE < 0.15:
        scale = stated / extent
    facts.update({"scale": round(scale, 4), "plates": len(pieces), "geometry": geo})
    sm = None
    if assets is not None:
        sm = shipvisual.build(assets, geometries or _Geometries(pk), hull["model"], comps, scale)
    if sm is not None and sm.levels and sm.levels[0].tris:
        paint = None
        if tex is not None:
            looks = []
            if look is not None and look.camo is not None:
                looks.append(camouflage.Look(tex, look.camo, look.colours, look.key,
                                             {"label": look.label, "source": "permanent"}))
            paint = textures.Paint(tex, looks, maps)
        built = built_from_levels(sm.levels, sm.joints, paint)
        if built.variants and not paint.facts.get("repainted"):
            built.variants = []  # the camouflage repaints nothing on this model: one look only
            for mt in built.materials:
                mt.pop("alt", None)
        if built.variants:
            facts["variants"] = [{"name": v["name"], **v["extras"]} for v in built.variants]
        facts.update({"drawn": "visual", "mounts": sm.mounts, "gameLods": [lv.tris for lv in sm.levels]})
        if paint is not None:
            facts.update(paint.facts)
        if sm.left_out:
            facts["leftOut"] = sm.left_out
    else:
        tri = armour.to_figure(allt, scale)
        v = tri.reshape(-1, 3)
        f = np.arange(len(v)).reshape(-1, 3)
        built = packglb.build_lods({"hull": (v, f)}, BUDGETS)
        facts["drawn"] = "armour"
    table = hull.get("armor") or {}
    by_mm: dict[float, list[np.ndarray]] = {}
    for key, t in pieces:
        by_mm.setdefault(float(table.get(key, 0.0)), []).append(t)
    for mm in sorted(by_mm):
        t = armour.to_figure(np.concatenate(by_mm[mm]), scale)
        dv, df = packglb.weld(t.reshape(-1, 3), np.arange(t.shape[0] * 3).reshape(-1, 3))
        built.dm.append((f"armour_{mm:g}mm", dv.astype(np.float32), df,
                         {"part": "armour", "group": "armour", "class": "plate", "mm": mm}))
    return built, facts


def write_pack(game: Path, out_dir: Path, *, source: str, only: list[str] | None = None,
               say: Callable[[str], None] = print, textures_on: bool = True, permoflages: bool = True) -> dict:
    pk = gamefiles.Packages(game)
    gp = gamefiles.game_params(pk)
    texts = gamefiles.messages(pk)
    ships = _ships(gp)
    if only:
        ships = {k: v for k, v in ships.items() if any(o.lower() in k.lower() for o in only)}
    say(f"{len(ships)} ships in build {pk.build.name}")
    assets = load_assets(pk)
    if assets is None:
        say("the asset database could not be read: ships get their armour shell only")
    geometries = _Geometries(pk)
    tex = textures.Textures(pk, assets) if assets is not None and textures_on else None
    camos = load_camouflages(pk) if permoflages else None
    units, missing = {}, []
    for key, s in sorted(ships.items()):
        look = camouflage.native(gp, key, s, camos, texts) if permoflages else None
        got = ship_model(pk, s, assets, geometries, tex, look)
        if got is None:
            missing.append(key)
            continue
        built, facts = got
        uid = key.lower()
        index = s.get("index", "")
        name = _name(texts, index, key.split("_", 1)[-1].replace("_", " "))
        species = SPECIES.get(s["typeinfo"].get("species"), "ship")
        asset = {"source": source, "version": UNIT_VERSION, "game": GAME, "gameBuild": pk.build.name, "unit": uid,
                 "scale": 1}
        meta = {"unit": uid, "kind": "ship", "domain": "sea", "anchor": "ground", "pivots": {}}
        packglb.write_unit_glb(out_dir / f"{uid}.glb", built, meta, asset)
        units[uid] = packglb.unit_entry(
            uid, built, kind="ship", domain="sea", name=name, aliases=[index.lower(), key.replace("_", "-").lower(),
                                                                       str(s.get("id", ""))],
            type_word=species, source_key=f"{facts['geometry']}|{pk.build.name}|v{UNIT_VERSION}", nation=s["typeinfo"].get("nation", ""),
            tier=s.get("level"), dm=len(built.dm), **facts)
    if units:
        packglb.write_index(out_dir, GAME, pk.build.name, source, units)
    unreadable = dict(sorted(tex.failed.items())) if tex is not None else {}
    if unreadable:
        say(f"{len(unreadable)} textures could not be read (their materials keep their colour only):")
        for path, why in list(unreadable.items())[:20]:
            say(f"  {path}: {why}")
    return {"units": units, "missing": missing, "build": pk.build.name, "unreadableTextures": unreadable}


def write_catalog(game: Path, out: Path, *, source: str) -> dict:
    catalog = install_catalog(game, source=source)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(catalog, indent=1, ensure_ascii=False), encoding="utf-8")
    return catalog
