"""
Every ship's ranges as the game has them: how far it is seen from ships and from planes, how far its main battery,
secondaries and torpedoes reach, its anti-aircraft auras, and the reach of its consumables (radar, hydro, spotter
plane, fighters, ...), plus when a consumable changes one of them during the battle.

Where each number comes from:

- **The ship as fitted** is in the replay: when a ship comes into view the server sends its whole state (an
  entity-create packet, type 5), and in it `shipConfig` - the ship, the modules mounted (hull, guns, fire control,
  torpedoes, engine, ...), the upgrade in each slot, the signals and camouflage, the consumable in each slot - and
  `crewModifiersCompactParams` - the commander and the skills learnt for each ship class.
- **The values** come from the game's parameter table (`GameParams`): the mounted hull's `visibilityFactor` (km),
  `visibilityFactorByPlane` (km), `visibilityCoefGKInSmoke` (km, seen while firing from smoke) and
  `visibilityCoefFire` (km added while burning); the main battery's `maxDist` (m) times the fire control's
  `maxDistCoef`; the secondaries' `maxDist` (m); each torpedo's `maxDist` (game units of 30 m); each AA aura's
  `minDistance` and `maxDistance` (m); each consumable's `distShip`, `distTorpedo`, `radius` (30 m units) and
  `hydrophoneWaveRadius` (m), `artilleryDistCoeff` for the spotter plane.
- **Modifiers** applied, all multiplied: the upgrades mounted, the commander's skills learnt for the ship's class,
  the signals (`GMMaxDist`, `GSMaxDist`, `visibilityDistCoeff`, `visibilityFactor`, `visibilityFactorByPlane`,
  `torpedoRangeCoefficient`).
- **When a consumable works**: `onConsumableUsed` on the ship, with the consumable's number and the seconds it works
  (`workTimeLeft`, every skill and upgrade already in it), cut short by `onConsumableInterrupted`. The consumable
  numbers are the game's own; which number is which consumable is worked out per replay from the ships' fitted
  consumables (`consumable_kinds`).

What the replay cannot tell is never filled in silently: a range that rests on something assumed says so in its
`assumed` text (a ship never seen up close has no fitting in the replay: top modules, no upgrades, no skills).
Camouflage is listed but changes nothing here: the parameter table holds no detectability bonus for it.

Distances are in metres; `units` gives them in the replay's coordinates (30 m to the unit).
"""

from __future__ import annotations

import io
import pickle
import struct
from dataclasses import dataclass, field
from typing import Any

#: Metres in one unit of the replay's coordinates (and of the game's ranges given in units).
UNIT = 30.0
#: The order of `learnedSkills`, one list per ship class.
CLASSES = ("AirCarrier", "Battleship", "Cruiser", "Destroyer", "Auxiliary", "Submarine")
#: Modifiers that change a range, and what they change.
RANGE_MODIFIERS = ("GMMaxDist", "GSMaxDist", "visibilityDistCoeff", "visibilityFactor", "visibilityFactorByPlane",
                   "torpedoRangeCoefficient")
#: The skill that lengthens the main battery only for guns up to this calibre (mm); the limit is the game's rule
#: from its skill text, not in the parameters.
SMALL_GUN_SKILL, SMALL_GUN_MM = 9, 139.0
#: Consumables whose reach the table gives: the game's consumable kind -> (name here, logic field, metres per value).
CONSUMABLE_REACH = {
    "rls": (("radar", "distShip", UNIT),),
    "sonar": (("hydro", "distShip", UNIT), ("hydroTorpedo", "distTorpedo", UNIT)),
    "submarineLocator": (("subLocator", "distShip", UNIT),),
    "hydrophone": (("hydrophone", "hydrophoneWaveRadius", 1.0),),
    "fighter": (("fighter", "radius", UNIT),),
    "callFighters": (("fighter", "radius", UNIT),),
    "smokeGenerator": (("smoke", "radius", UNIT),),
}
AURAS = {"near": "aaNear", "medium": "aaMedium", "far": "aaFar"}


@dataclass
class Range:
    metres: float
    source: str  # where in the parameter table
    applied: tuple[str, ...] = ()  # the modifiers in it, "name x factor"
    assumed: str = ""  # what it rests on that the replay does not say; empty when it is all read
    inner: float | None = None  # an AA aura's inner edge (m)
    seconds: float | None = None  # a consumable's working time from the table (before skills and upgrades)

    @property
    def units(self) -> float:
        return self.metres / UNIT


@dataclass
class Loadout:
    """A ship as fitted, from its `shipConfig` and `crewModifiersCompactParams`."""

    ship: int
    units: list[int] = field(default_factory=list)  # modules mounted (the game's ids)
    upgrades: list[int] = field(default_factory=list)  # one per slot, 0 for an empty one
    exteriors: list[int] = field(default_factory=list)  # signals and camouflage
    consumables: list[int] = field(default_factory=list)  # one per consumable slot, 0 for an empty one
    crew: int | None = None
    skills: list[list[int]] = field(default_factory=list)  # per ship class, `CLASSES` order
    retraining: bool = False


def ship_config(blob: bytes) -> Loadout:
    """
    `shipConfig`: 32-bit words - version, ship, the words that follow, the modules (count, ids), an empty list,
    the upgrade slots (count, then per slot: the upgrade mounted, the number of choices and the choices), the
    signals and camouflage (count, ids), a supply word, the camouflage schemes (count, pairs), a word, the
    consumable slots (count, ids), ensigns (count, ids), economic boosters (count, ids), then words not used here.
    """
    w = struct.unpack(f"<{len(blob) // 4}I", blob[: len(blob) // 4 * 4])
    try:
        return _ship_config(w)
    except IndexError:
        raise ValueError("shipConfig shorter than its counts") from None


def _ship_config(w: tuple[int, ...]) -> Loadout:
    at = 3

    def take() -> int:
        nonlocal at
        at += 1
        return w[at - 1]

    def items() -> list[int]:
        nonlocal at
        n = take()
        at += n
        return list(w[at - n : at])

    lo = Loadout(int(w[1]))
    lo.units = items()
    items()
    for _ in range(take()):
        lo.upgrades.append(take())
        items()
    lo.exteriors = items()
    take()
    schemes = take()
    at += 2 * schemes
    take()
    lo.consumables = items()
    if at > len(w):
        raise ValueError("shipConfig shorter than its counts")
    return lo


def loadout(props: dict[str, Any]) -> Loadout | None:
    """A ship's fitting from the properties of its entity-create packet, None without a readable `shipConfig`."""
    blob = props.get("shipConfig")
    if not isinstance(blob, (bytes, bytearray)) or len(blob) < 16:
        return None
    try:
        lo = ship_config(bytes(blob))
    except ValueError:
        return None
    crew = props.get("crewModifiersCompactParams")
    if isinstance(crew, dict):
        lo.crew = int(crew.get("paramsId") or 0) or None
        lo.skills = [[int(s) for s in c] for c in crew.get("learnedSkills") or []]
        lo.retraining = bool(crew.get("isInAdaptation"))
    return lo


def vehicle_creates(stream: bytes, idx: Any, defs: Any) -> list[tuple[float, int, dict[str, Any]]]:
    """
    Every `Vehicle` entity-create packet (type 5): entity, entity type (1-based in the defs' order), vehicle,
    space, position and direction (6 floats), then the state - its length, the number of properties and each one's
    number and value.
    """
    from . import entitydefs as ed

    order = list(getattr(defs, "order", None) or defs.entities)
    if "Vehicle" not in order:
        return []
    kind, vehicle = order.index("Vehicle") + 1, defs.entities["Vehicle"]
    out = []
    for r in idx[idx["type"] == 5]:
        at = int(r["at"])
        if int(r["size"]) < 43:
            continue
        entity, etype = struct.unpack_from("<iH", stream, at)
        if etype != kind:
            continue
        (n,) = struct.unpack_from("<I", stream, at + 38)
        state = bytes(stream[at + 42 : at + 42 + n])
        props: dict[str, Any] = {}
        try:
            rd = ed.Reader(state, 1)
            for _ in range(state[0]):
                i = state[rd.at]
                rd.at += 1
                name, t = vehicle.properties[i]
                props[name] = rd.read(t)
        except (ValueError, IndexError, struct.error):
            pass  # what was read so far is kept
        out.append((float(r["time"]), int(entity), props))
    return out


def _restricted(data: bytes) -> Any:
    class Plain(pickle.Unpickler):
        def find_class(self, module: str, name: str) -> Any:
            raise pickle.UnpicklingError(f"{module}.{name} not allowed")

    return Plain(io.BytesIO(data), encoding="bytes").load()


def fitted_consumables(blob: bytes) -> set[int]:
    """The consumable numbers in a `setConsumables` call (a pickled dict, read without building any class)."""
    try:
        d = _restricted(blob)
        return {int(k) for k, _ in d.get(b"consumablesDict") or ()}
    except Exception:  # noqa: BLE001 - not this layout: nothing
        return set()


class Table:
    """The parameter table with entries by number, and the ranges of a fitted ship from it."""

    def __init__(self, table: dict[str, Any]):
        self.table = table
        self.by_id = {int(v["id"]): k for k, v in table.items() if isinstance(v, dict) and v.get("id")}

    def get(self, ident: int | None) -> dict[str, Any] | None:
        name = self.by_id.get(int(ident)) if ident else None
        return self.table.get(name) if name else None

    def name(self, ident: int | None) -> str:
        return self.by_id.get(int(ident), "") if ident else ""

    # what a fitted ship carries -------------------------------------------------------------------------------
    def kinds_of(self, lo: Loadout) -> set[str]:
        """The game's consumable kinds (`consumableType`) in the ship's consumable slots."""
        return {c for c, _ in self.consumables(lo)}

    def consumables(self, lo: Loadout) -> list[tuple[str, dict[str, Any]]]:
        """Each fitted consumable: its kind and its parameters for this ship (the variant the ship's slot names)."""
        ship = self.get(lo.ship) or {}
        slots = [s for s in (ship.get("ShipAbilities") or {}).values() if isinstance(s, dict)]
        out = []
        for ident in lo.consumables:
            name = self.name(ident)
            if not name:
                continue
            ab = self.table.get(name) or {}
            variant = next((v for s in slots for a, v in s.get("abils") or () if a == name), None)
            p = ab.get(variant) if variant else None
            if isinstance(p, dict) and p.get("consumableType"):
                out.append((str(p["consumableType"]), p))
        return out

    def components(self, lo: Loadout) -> tuple[dict[str, str], list[str]]:
        """
        The ship's mounted part per kind (`artillery`: `AB1_Artillery`, ...): what the mounted hull allows, narrowed
        by the module of that kind mounted. Where the hull allows several and none is named, the first, said so.
        """
        ship = self.get(lo.ship) or {}
        info = ship.get("ShipUpgradeInfo") or {}
        mounted = [info.get(self.name(u)) for u in lo.units if u]
        mounted = [m for m in mounted if isinstance(m, dict)]
        hulls = [m.get("components") or {} for m in mounted if m.get("ucType") == "_Hull"]
        hull = hulls[-1] if hulls else {}
        named: dict[str, list[str]] = {}
        for m in mounted:
            if m.get("ucType") != "_Hull":
                for k, v in (m.get("components") or {}).items():
                    if v:
                        named[k] = list(v)
        out, notes = {}, []
        for k in set(hull) | set(named):
            allowed = list(hull.get(k) or [])
            pick = [c for c in named.get(k, allowed) if not allowed or c in allowed] or named.get(k) or allowed
            if pick:
                out[k] = pick[0]
                if len(pick) > 1:
                    notes.append(f"{k}: first of {len(pick)} the hull allows")
        return out, notes

    def modifiers(self, lo: Loadout, cls: str) -> dict[str, list[tuple[str, float]]]:
        """The range modifiers of the ship's upgrades, signals and the commander's skills for its class."""
        out: dict[str, list[tuple[str, float]]] = {k: [] for k in RANGE_MODIFIERS}

        def add(source: str, mods: Any) -> None:
            for k, v in (mods or {}).items():
                if k in out:
                    if isinstance(v, dict):
                        v = v.get(cls)
                    if isinstance(v, (int, float)) and float(v) != 1.0:
                        out[k].append((source, float(v)))

        for ident in list(lo.upgrades) + list(lo.exteriors):
            e = self.get(ident)
            if e:
                add(self.name(ident), e.get("modifiers"))
        crew = self.get(lo.crew) or {}
        skills = {int(s.get("skillType", -1)): (n, s) for n, s in (crew.get("Skills") or {}).items()
                  if isinstance(s, dict)}
        learnt = lo.skills[CLASSES.index(cls)] if cls in CLASSES and CLASSES.index(cls) < len(lo.skills) else []
        for st in learnt:
            if st in skills:
                n, s = skills[st]
                add(f"skill {n}" + (" (small guns)" if st == SMALL_GUN_SKILL else ""), s.get("modifiers"))
        return out


def _times(mods: list[tuple[str, float]]) -> tuple[float, tuple[str, ...]]:
    f = 1.0
    for _, v in mods:
        f *= v
    return f, tuple(f"{n} x{v:g}" for n, v in mods)


def ship_ranges(table: Table, lo: Loadout | None, ship: int | None = None) -> dict[str, Range]:
    """
    A ship's ranges. `lo` is its fitting from the replay; None where the replay has none (then the ship `ship` with
    its top modules, no upgrades, no skills, no signals - every range says so in `assumed`).
    """
    base_note = ""
    if lo is None:
        if not ship or not table.get(ship):
            return {}
        entry = table.get(ship) or {}
        info = entry.get("ShipUpgradeInfo") or {}
        lo = Loadout(int(ship), units=[int(v["id"]) for k, v in sorted(info.items())
                                       if isinstance(v, dict) and v.get("id") and table.get(int(v["id"]))])
        base_note = "no fitting in the replay: top modules, no upgrades, skills or signals"
    entry = table.get(lo.ship)
    if not entry:
        return {}
    cls = str((entry.get("typeinfo") or {}).get("species") or "")
    comps, comp_notes = table.components(lo)
    mods = table.modifiers(lo, cls)

    def note(*more: str) -> str:
        return "; ".join(x for x in (base_note, *more) if x)

    def part(kind: str) -> dict[str, Any]:
        return entry.get(comps.get(kind, "")) or {}

    out: dict[str, Range] = {}
    hull = part("hull")
    hull_name = comps.get("hull", "")
    if hull.get("visibilityFactor"):
        f, ap = _times(mods["visibilityDistCoeff"] + mods["visibilityFactor"])
        out["concealSurface"] = Range(float(hull["visibilityFactor"]) * 1000 * f, f"{hull_name}.visibilityFactor km",
                                      ap, note())
        if hull.get("visibilityCoefFire"):
            out["concealBurning"] = Range(out["concealSurface"].metres + float(hull["visibilityCoefFire"]) * 1000,
                                          f"concealSurface + {hull_name}.visibilityCoefFire km", ap,
                                          note("burning adds the fire's km unchanged by modifiers (the game's rule)"))
    if hull.get("visibilityFactorByPlane"):
        f, ap = _times(mods["visibilityDistCoeff"] + mods["visibilityFactorByPlane"])
        out["concealAir"] = Range(float(hull["visibilityFactorByPlane"]) * 1000 * f,
                                  f"{hull_name}.visibilityFactorByPlane km", ap, note())
    if float(hull.get("visibilityCoefGKInSmoke") or 0) > 0.01:
        out["concealSmokeFiring"] = Range(float(hull["visibilityCoefGKInSmoke"]) * 1000,
                                          f"{hull_name}.visibilityCoefGKInSmoke km", (), note())

    art = part("artillery")
    if art.get("maxDist"):
        fc = float(part("fireControl").get("maxDistCoef") or 1.0)
        gm = list(mods["GMMaxDist"])
        calibres = [float(g.get("barrelDiameter") or 0) * 1000 for g in art.values() if isinstance(g, dict)
                    and str(g.get("name", "")).startswith("P") and g.get("barrelDiameter")]
        big = max(calibres) if calibres else None
        extra = ""
        if any(n.endswith("(small guns)") for n, _ in gm):
            if big is not None and big > SMALL_GUN_MM:
                gm = [(n, v) for n, v in gm if not n.endswith("(small guns)")]
            extra = f"the small-gun skill counts only up to {SMALL_GUN_MM:g} mm (the game's rule, not in the table)"
        f, ap = _times(gm)
        src = f"{comps['artillery']}.maxDist m" + (f" x {comps['fireControl']}.maxDistCoef {fc:g}"
                                                   if "fireControl" in comps else "")
        out["mainBattery"] = Range(float(art["maxDist"]) * fc * f, src, ap, note(extra))
    atba = part("atba")
    if atba.get("maxDist"):
        f, ap = _times(mods["GSMaxDist"])
        out["secondary"] = Range(float(atba["maxDist"]) * f, f"{comps['atba']}.maxDist m", ap, note())
    torps = part("torpedoes")
    seen = set()
    for hp, g in sorted(torps.items()):
        if not (isinstance(g, dict) and hp.startswith("HP_")):
            continue
        for a in g.get("ammoList") or ():
            ammo = table.table.get(a) if isinstance(a, str) else None
            if a in seen or not isinstance(ammo, dict) or not ammo.get("maxDist"):
                continue
            seen.add(a)
            f, ap = _times(mods["torpedoRangeCoefficient"])
            out[f"torpedo:{a}"] = Range(float(ammo["maxDist"]) * UNIT * f, f"{a}.maxDist x {UNIT:g} m", ap,
                                        note())

    for kind in ("airDefense", "atba", "artillery"):
        for k, a in part(kind).items():
            if isinstance(a, dict) and a.get("type") in AURAS and a.get("maxDistance"):
                key = AURAS[a["type"]]
                r = Range(float(a["maxDistance"]), f"{comps[kind]}.{k}.maxDistance m", (), note(),
                          inner=float(a.get("minDistance") or 0.0))
                if key not in out or r.metres > out[key].metres:
                    out[key] = r

    for ctype, p in table.consumables(lo):
        logic = p.get("logic") or {}
        for key, field_, scale in CONSUMABLE_REACH.get(ctype, ()):
            if logic.get(field_):
                out[key] = Range(float(logic[field_]) * scale, f"{ctype}.logic.{field_}"
                                 + (f" x {scale:g} m" if scale != 1.0 else " m"), (), note(),
                                 seconds=float(p.get("workTime") or 0) or None)
        if ctype == "scout" and logic.get("artilleryDistCoeff") and "mainBattery" in out:
            mb = out["mainBattery"]
            c = float(logic["artilleryDistCoeff"])
            out["mainBatterySpotter"] = Range(mb.metres * c, f"mainBattery x scout.logic.artilleryDistCoeff {c:g}",
                                              mb.applied, mb.assumed, seconds=float(p.get("workTime") or 0) or None)
    if comp_notes:
        for r in out.values():
            r.assumed = "; ".join(x for x in (r.assumed, *comp_notes) if x)
    return out


def consumable_kinds(fitted: list[tuple[set[int], set[str]]]) -> dict[int, str]:
    """
    Which consumable number is which kind, from the ships of one replay: per ship the numbers in its
    `setConsumables` and the kinds its fitted slots hold. A number takes the kind every ship with it has, once the
    kinds already placed are struck out; or, on one ship, the last number not placed takes the last kind not placed.
    A number still left with more than one kind is not placed.
    """
    seen: dict[int, set[str]] = {}
    for ids, kinds in fitted:
        for i in ids:
            seen[i] = set(kinds) if i not in seen else seen[i] & kinds
    placed: dict[int, str] = {}
    changed = True
    while changed:
        changed = False
        for i, kinds in seen.items():
            left = kinds - set(placed.values())
            if i not in placed and len(left) == 1:
                placed[i] = next(iter(left))
                changed = True
        for ids, kinds in fitted:
            ids_left = [i for i in ids if i not in placed]
            kinds_left = kinds - set(placed.values())
            if len(ids_left) == 1 and len(kinds_left) == 1:
                placed[ids_left[0]] = next(iter(kinds_left))
                changed = True
    return placed


def consumable_uses(calls: list[tuple[float, int, str, list[Any]]], kinds: dict[int, str]
                    ) -> list[tuple[float, int, str, float]]:
    """
    Each consumable used: (time, ship, kind, until). `calls` are a ship's decoded calls (time, entity, name, args):
    `onConsumableUsed` (usage bytes - a 1, then the consumable number - and the seconds it works) and
    `onConsumableInterrupted` (the number), which ends it early. Unknown numbers keep the number as `#n`.
    """
    out: list[list[Any]] = []
    for t, e, name, args in calls:
        if name == "onConsumableUsed":
            raw = args[0]
            if isinstance(raw, (bytes, bytearray)) and len(raw) >= 2:
                n = raw[1]
                out.append([t, e, kinds.get(n, f"#{n}"), t + float(args[1]), n])
        elif name == "onConsumableInterrupted":
            n = int(args[0])
            for u in reversed(out):
                if u[1] == e and u[4] == n and u[0] <= t < u[3]:
                    u[3] = t
                    break
    return [(t, e, k, until) for t, e, k, until, _ in out]


#: A consumable kind -> the ranges it switches on while it works.
WHILE_WORKING = {"rls": ("radar",), "sonar": ("hydro", "hydroTorpedo"), "submarineLocator": ("subLocator",),
                 "hydrophone": ("hydrophone",), "scout": ("mainBatterySpotter",), "fighter": ("fighter",),
                 "callFighters": ("fighter",)}


def range_changes(uses: list[tuple[float, int, str, float]], ranges: dict[int, dict[str, Range]]
                  ) -> list[tuple[float, int, str, float, float]]:
    """(time, ship, range name, metres, until) for every range a consumable switches on while it works."""
    out = []
    for t, e, kind, until in uses:
        for key in WHILE_WORKING.get(kind, ()):
            r = ranges.get(e, {}).get(key)
            if r is not None:
                out.append((t, e, key, r.metres, until))
    return out
