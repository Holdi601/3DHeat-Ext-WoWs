"""
What the replay reader takes from the game's parameter table (`GameParams`, see `gamefiles`): per ship its guns
(traverse speed, arc, which ammunition each weapon fires), its fire and flood zones and its length; per shell,
torpedo or bomb its kind and calibre. Read from your install when the converter finds it; without it the columns
these fill stay empty. Nothing of it is written anywhere but into the converted rows.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

#: The game's weapon numbers in gun calls (`WEAPON_TYPE`): 0 the main battery, 1 the secondaries.
MAIN, SECONDARY = 0, 1
WEAPONS = {MAIN: "main_gun", SECONDARY: "secondary_gun"}
#: The game's ammunition kinds, as the neutral words the table uses (`CS`: semi-armour-piercing).
AMMO = {"AP": "AP", "HE": "HE", "CS": "SAP", "torpedo": "torpedo", "torpedo_deepwater": "torpedo",
        "torpedo_alternative": "torpedo", "torpedo_subtype": "torpedo", "bomb": "bomb", "skip": "bomb",
        "rocket": "rocket", "depthcharge": "depth_charge"}
SPECIES = {"Bomb": "bomb", "SkipBomb": "bomb", "Rocket": "rocket", "DepthCharge": "depth_charge", "Torpedo": "torpedo"}
_NUM = re.compile(r"_(\d+)$")


@dataclass
class Gun:
    hp: str  # hard point, HP_GGM_1
    speed: float  # traverse, rad/s
    arc: tuple[float, float]  # turret frame, rad
    #: The way the turret is built facing, from the bow (rad): pi for an after turret (the game's mount slot 3 or
    #: more along the hull, `position`), else 0.
    rest: float = 0.0


@dataclass
class Ship:
    guns: dict[int, list[Gun]] = field(default_factory=dict)  # weapon -> guns by game gun id
    ammo: dict[int, str] = field(default_factory=dict)  # ammo id -> weapon word
    fires: int = 4
    floods: int = 2
    fire_dps: list[float] = field(default_factory=list)  # share of max health a second, per zone
    flood_dps: list[float] = field(default_factory=list)
    length: float | None = None  # metres


@dataclass
class Ammo:
    kind: str  # neutral (AP, HE, SAP, torpedo, bomb, rocket, depth_charge)
    game: str  # the game's own word
    calibre: float | None  # mm
    alpha: float | None
    #: A torpedo's run in world units (the game's `maxDist`).
    reach: float | None = None


@dataclass
class Plane:
    kind: str  # the game's species: Fighter, Dive, Bomber (torpedoes), Skip, Scout, ...
    name: str


@dataclass
class Params:
    ships: dict[int, Ship] = field(default_factory=dict)
    ammo: dict[int, Ammo] = field(default_factory=dict)
    planes: dict[int, Plane] = field(default_factory=dict)
    #: The whole table, for `ranges`.
    table: dict = field(default_factory=dict, repr=False)


def _hp_key(name: str) -> tuple[int, str]:
    m = _NUM.search(name)
    return (int(m.group(1)) if m else 0, name)


def _ship(entry: dict, table: dict) -> Ship:
    s = Ship()
    comps = {k: v for k, v in entry.items() if isinstance(v, dict) and "_" in k}
    # Each kind of module the ship can mount: its last (top) variant for the guns, every variant for the ammunition.
    def variants(kind: str) -> list[dict]:
        return [comps[k] for k in sorted(comps) if k.split("_", 1)[1] == kind]

    for weapon, kind in ((MAIN, "Artillery"), (SECONDARY, "ATBA")):
        vs = variants(kind)
        for v in vs:
            for hp, g in v.items():
                if isinstance(g, dict) and hp.startswith("HP_"):
                    for a in g.get("ammoList") or ():
                        aid = (table.get(a) or {}).get("id") if isinstance(a, str) else None
                        if aid:
                            s.ammo[int(aid)] = WEAPONS[weapon]
        if vs:
            top = vs[-1]
            guns = []
            for hp in sorted((k for k, g in top.items() if isinstance(g, dict) and k.startswith("HP_")), key=_hp_key):
                g = top[hp]
                rot = g.get("rotationSpeed") or (0.0,)
                arc = g.get("horizSector") or (-180.0, 180.0)
                slot = (g.get("position") or (0.0,))[0]
                guns.append(Gun(hp, math.radians(float(rot[0])), (math.radians(float(arc[0])), math.radians(float(arc[1]))),
                                math.pi if float(slot) >= 3.0 else 0.0))
            s.guns[weapon] = guns
    for v in variants("Torpedoes"):
        for hp, g in v.items():
            if isinstance(g, dict) and hp.startswith("HP_"):
                for a in g.get("ammoList") or ():
                    aid = (table.get(a) or {}).get("id") if isinstance(a, str) else None
                    if aid:
                        s.ammo[int(aid)] = "torpedo"
    hulls = variants("Hull")
    if hulls:
        h = hulls[-1]
        burn, flood = h.get("burnNodes") or (), h.get("floodNodes") or ()
        s.fires, s.floods = (len(burn) or 4), (len(flood) or 2)
        s.fire_dps = [float(n[1]) / 100 for n in burn if len(n) > 1]
        s.flood_dps = [float(n[1]) / 100 for n in flood if len(n) > 1]
        size = h.get("size")
        s.length = float(size[0]) if size else None
    return s


def from_table(table: dict) -> Params:
    """The parameters the reader uses, from the game's whole table (`gamefiles.game_params`)."""
    p = Params(table=table)
    for v in table.values():
        if not isinstance(v, dict) or not v.get("id"):
            continue
        ti = v.get("typeinfo") or {}
        if ti.get("type") == "Aircraft":
            p.planes[int(v["id"])] = Plane(str(ti.get("species") or ""), str(v.get("name") or ""))
        if ti.get("type") == "Ship":
            p.ships[int(v["id"])] = _ship(v, table)
        elif ti.get("type") == "Projectile":
            game = str(v.get("ammoType") or ti.get("species") or "")
            species = str(ti.get("species") or "")
            # A plane's bomb or rocket is that, whatever its warhead (its `ammoType` says HE or AP).
            kind = SPECIES.get(species) or AMMO.get(game, game)
            d = v.get("bulletDiametr")
            p.ammo[int(v["id"])] = Ammo(kind, game if species in ("Artillery", "Torpedo") else f"{species} {game}",
                                        round(float(d) * 1000, 1) if d else None, v.get("alphaDamage") or v.get("damage"),
                                        float(v["maxDist"]) if species == "Torpedo" and v.get("maxDist") else None)
    return p


_cache: dict[str, Params | None] = {}


def from_install(game: Any) -> Params | None:
    """The install's parameters (cached for the run), or None where they cannot be read."""
    from pathlib import Path

    from . import gamefiles

    key = str(game)
    if key not in _cache:
        try:
            _cache[key] = from_table(gamefiles.game_params(gamefiles.Packages(Path(game))))
        except (FileNotFoundError, KeyError, OSError, ValueError, EOFError, Exception):  # noqa: BLE001
            _cache[key] = None
    return _cache[key]
