"""
What helped or hindered a ship's main battery, as `influence` rows (the shape every 3DHeat converter shares, see
`heat3d_influence`): the upgrades mounted, the signals flown, the commander's skills learnt for the ship's class, the
consumables while they work - and what a ship does to the shells fired at it (Concealment System Modification 1 makes
them spread 5 % wider: `shootShift`).

Where each part comes from:

- **What a ship carries** is in the replay (`ranges.Loadout`: `shipConfig` and `crewModifiersCompactParams` of the
  ship's entity-create packet). A ship never seen up close has none: it gets no rows, never a guess.
- **When a consumable works**: `ranges.consumable_uses` (`onConsumableUsed`, cut short by `onConsumableInterrupted`).
- **A main battery turret out of action or destroyed** (`events.modules`, the ship's module states): from then until
  it works again, or to the end where it never does. Checked on 30 replays: its guns fired in 4 of 81 such spans.
- **A map's or mode's buffs** (a captured point's, say): `buffs.read`, from the ship's `state.buffs`; their sizes from
  the buff's own entry in the table at the level the replay gives.
- **The sizes** are the game's own, from its parameter table: each item's `modifiers` (per ship class where the table
  gives one per class), a consumable's `logic` (`modifiers`, `artilleryDistCoeff`, `boostCoeff`, `reloadBoostCoeff`).

Only modifiers of the main battery's shooting become rows (`MODIFIERS`); a modifier of 1 changes nothing and is left
out. A skill's part that works only once it triggers (`LogicTrigger`) is written only where the replay settles when it
was on (`triggered_rows`): the ship's `triggeredSkillsData` is one number packing every trigger skill of its class, and
only for a ship whose class has exactly one such skill, of a kind that is either on or off, is that number the skill's
own (1 on, 0 off). Every other ship's triggered parts stay out (`NOT_RECORDED`).
"""

from __future__ import annotations

from typing import Any, Callable, Iterable

from . import heat3d_influence as hi
from . import ranges as rg

EVENT = hi.EVENT

#: Parameter-table modifier -> (what it changes, whose shells: own or incoming, whether more is better).
MODIFIERS: dict[str, tuple[str, str, bool]] = {
    "GMIdealRadius": ("spread", "own", False),
    "GMShotDelay": ("reload", "own", False),
    "allWeaponsReloadFactor": ("reload", "own", False),  # a buff's: every weapon, the main battery too
    "GMMaxDist": ("range", "own", True),
    "GMRotationSpeed": ("traverse", "own", True),
    "switchAmmoReloadCoef": ("ammoSwitch", "own", False),
    "shootShift": ("spread", "incoming", True),
}
#: A consumable's `logic` fields that change the main battery, by consumable kind ("" any kind).
LOGIC: dict[tuple[str, str], str] = {
    ("", "artilleryDistCoeff"): "GMMaxDist",
    ("artilleryBoosters", "boostCoeff"): "GMShotDelay",
    ("weaponReloadBooster", "reloadBoostCoeff"): "GMShotDelay",
}
#: What World of Warships has that this converter does not write (yet): `selfCheck.influences.notRecorded`.
NOT_RECORDED = ("triggered-skill", "combat-instruction")
#: Trigger kinds that are on or off (seen as 1 and 0 in replays); others count stacks, heat or time.
ON_OFF_TRIGGERS = {"entityIsVisibleTrigger", "entityIsInvisibleTrigger", "visibleEnemyWithinGsTrigger",
                   "enemyWithinVisibilityTrigger", "EnemiesNotLessThanAlliesWithinGMTrigger", "activeAirDefense"}
#: The module type of a main battery turret in `receiveHitLocationStateChange` ids (`events.MODULES`).
MAIN_TURRET = 1


def _factor(v: Any, cls: str) -> float | None:
    if isinstance(v, dict):
        v = v.get(cls)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return None if v == 1.0 else v


def changes(mods: dict[str, Any] | None, cls: str) -> list[tuple[str, str, float, int]]:
    """(modifier, own/incoming, factor, effect) for each main-battery modifier in `mods` that changes something."""
    out = []
    for key, v in (mods or {}).items():
        if key not in MODIFIERS:
            continue
        f = _factor(v, cls)
        if f is None:
            continue
        what, on, more_better = MODIFIERS[key]
        out.append((key, on, f, hi.HELPS if (f > 1.0) == more_better else hi.HINDERS))
    return out


def _kind_of(entry: dict[str, Any]) -> str:
    t = str((entry.get("typeinfo") or {}).get("type") or "")
    if t == "Modernization":
        return "upgrade"
    if t == "Exterior":
        species = str((entry.get("typeinfo") or {}).get("species") or "")
        return "signal" if species == "Flags" else "equipment"
    return "equipment"


def fitted(table: rg.Table, lo: rg.Loadout, cls: str) -> list[tuple[str, str, str, list[tuple[str, str, float, int]]]]:
    """(id, name, kind, changes) for every upgrade, signal and learnt skill of a fitted ship that changes its shooting."""
    out = []
    for ident in list(lo.upgrades) + list(lo.exteriors):
        e = table.get(ident)
        if not e:
            continue
        ch = changes(e.get("modifiers"), cls)
        if ch:
            name = table.name(ident)
            out.append((name, name, _kind_of(e), ch))
    crew = table.get(lo.crew) or {}
    skills = {int(s.get("skillType", -1)): (n, s) for n, s in (crew.get("Skills") or {}).items() if isinstance(s, dict)}
    learnt = lo.skills[rg.CLASSES.index(cls)] if cls in rg.CLASSES and rg.CLASSES.index(cls) < len(lo.skills) else []
    for st in learnt:
        if st not in skills:
            continue
        n, s = skills[st]
        ch = changes(s.get("modifiers"), cls)
        if n.endswith("GmRangeAaDamageBubbles") or st == rg.SMALL_GUN_SKILL:
            ch = []  # its range part counts only for small guns, which the table does not say: left out
        if ch:
            out.append((f"skill:{n}", n, "skill", ch))
    return out


def consumable(table: rg.Table, lo: rg.Loadout, kind: str, cls: str) -> list[tuple[str, str, float, int]]:
    """What a consumable of `kind` changes while it works on this ship."""
    for ctype, p in table.consumables(lo):
        if ctype != kind:
            continue
        logic = p.get("logic") or {}
        mods: dict[str, Any] = dict(logic.get("modifiers") or {})
        for (k, field), target in LOGIC.items():
            if (not k or k == kind) and field in logic and target not in mods:
                if kind == "weaponReloadBooster" and "artillery" not in (logic.get("weaponTypes") or ()):
                    continue
                mods[target] = logic[field]
        return changes(mods, cls)
    return []


def rows(table: rg.Table, fits: dict[int, rg.Loadout | None], cls_of: Callable[[int], str],
         uses: Iterable[tuple[float, int, str, float]], first: dict[int, float], start: float,
         add: Callable[..., None], buffs: Iterable[Any] = ()) -> int:
    """
    Writes the influence rows through `add(time, entity, **columns)`: fitted items once per ship, at the moment it was
    first seen, from the battle's start with no end; consumables while they work; buffs (`buffs.Buff`) while the ship
    had them. Returns how many.
    """
    n = 0
    for e, lo in fits.items():
        if lo is None or e not in first:
            continue
        cls = cls_of(e)
        for ident, name, kind, ch in fitted(table, lo, cls):
            for key, on, f, effect in ch:
                what = hi.Influence(ident, name, kind, effect, MODIFIERS[key][0], factor=round(f, 4),
                                    size_source="game-files", on=on)
                add(first[e], e, **hi.row(what, hi.Span(start, None)))
                n += 1
    for t, e, kind, until in uses:
        lo = fits.get(e)
        if lo is None or kind.startswith("#"):
            continue
        for key, on, f, effect in consumable(table, lo, kind, cls_of(e)):
            what = hi.Influence(f"consumable:{kind}", kind, "consumable", effect, MODIFIERS[key][0], factor=round(f, 4),
                                size_source="game-files", on=on)
            add(t, e, **hi.row(what, hi.Span(t, until)))
            n += 1
    from . import buffs as bf

    for b in buffs:
        name = table.name(b.params_id)
        for key, on, f, effect in changes(bf.modifiers(table.get(b.params_id), b.level), cls_of(b.entity)):
            what = hi.Influence(f"buff:{name}", name, "buff", effect, MODIFIERS[key][0], factor=round(f, 4),
                                size_source="game-files", on=on)
            add(b.time, b.entity, **hi.row(what, hi.Span(b.time, b.until)))
            n += 1
    return n


def trigger_skill(table: rg.Table, lo: rg.Loadout, cls: str) -> tuple[str, dict[str, Any]] | None:
    """The one trigger skill a ship's class has learnt, as (name, its `LogicTrigger`); None for none or several."""
    crew = table.get(lo.crew) or {}
    skills = {int(s.get("skillType", -1)): (n, s) for n, s in (crew.get("Skills") or {}).items() if isinstance(s, dict)}
    learnt = lo.skills[rg.CLASSES.index(cls)] if cls in rg.CLASSES and rg.CLASSES.index(cls) < len(lo.skills) else []
    found = [(skills[st][0], skills[st][1].get("LogicTrigger") or {}) for st in learnt if st in skills
             and str((skills[st][1].get("LogicTrigger") or {}).get("triggerType") or "")]
    return found[0] if len(found) == 1 else None


def triggered_rows(table: rg.Table, fits: dict[int, rg.Loadout | None], cls_of: Callable[[int], str],
                   values: dict[int, list[tuple[float, int]]], add: Callable[..., None]) -> int:
    """
    A row per span in which a ship's one on-or-off trigger skill was on, where it changes the main battery: `values`
    are each ship's `triggeredSkillsData` changes (time, number). A ship whose number is ever more than 1 gets none.
    """
    n = 0
    for e, changes_ in values.items():
        lo = fits.get(e)
        if lo is None or not changes_ or any(v not in (0, 1) for _, v in changes_):
            continue
        cls = cls_of(e)
        found = trigger_skill(table, lo, cls)
        if found is None or found[1].get("triggerType") not in ON_OFF_TRIGGERS:
            continue
        name, logic = found
        for key, on, f, effect in changes(logic.get("modifiers"), cls):
            what = hi.Influence(f"skill:{name}:triggered", name, "skill", effect, MODIFIERS[key][0], factor=round(f, 4),
                                size_source="game-files", on=on)
            for sp in hi.on_off(changes_):
                add(sp.start, e, **hi.row(what, sp))
                n += 1
    return n


def trigger_values(creates: list[tuple[float, int, dict[str, Any]]], updates: list[Any], prop: int | None,
                   kind: Any) -> dict[int, list[tuple[float, int]]]:
    """Each ship's `triggeredSkillsData` (a pickled number) as (time, number), from its create packets and updates."""
    from . import bigworld as bw
    from . import entitydefs as ed

    out: dict[int, list[tuple[float, int]]] = {}

    def put(t: float, e: int, blob: Any) -> None:
        try:
            v = bw.unpickle(blob) if isinstance(blob, (bytes, bytearray)) else None
        except Exception:  # noqa: BLE001 - a blob that is no pickle says nothing
            return
        if isinstance(v, int) and not isinstance(v, bool):
            out.setdefault(e, []).append((t, v))

    for t, e, props in creates:
        if "triggeredSkillsData" in props:
            put(t, e, props["triggeredSkillsData"])
    if prop is not None and kind is not None:
        for c in updates:
            if c.method == prop:
                try:
                    put(c.time, c.entity, ed.Reader(c.args).read(kind))
                except (ValueError, IndexError):
                    continue
    for v in out.values():
        v.sort(key=lambda x: x[0])
    return out


def turret_spans(changes: Iterable[tuple[Any, str]], end: float | None = None) -> list[tuple[int, int, str, float, float | None]]:
    """
    (entity, turret index, "out" or "destroyed", from, until) of each main battery turret from `events.modules`' changes;
    until None where it never worked again in the file.
    """
    out, open_ = [], {}
    for m, what in changes:
        if m.id // 1000 != MAIN_TURRET:
            continue
        k = (m.entity, m.id % 1000)
        if what in ("out", "destroyed"):
            if k in open_ and open_[k][0] == "out" and what == "destroyed":
                out.append((*k, "out", open_[k][1], m.time))
                del open_[k]
            if k not in open_:
                open_[k] = (what, m.time)
        elif what == "repaired" and k in open_:
            w, t0 = open_.pop(k)
            out.append((*k, w, t0, m.time))
    out += [(*k, w, t0, None) for k, (w, t0) in open_.items()]
    return sorted(out, key=lambda x: (x[3], x[0], x[1]))


def turret_rows(changes: Iterable[tuple[Any, str]], add: Callable[..., None]) -> int:
    """An influence row per main battery turret out of action or destroyed, while it was (`turret_spans`)."""
    n = 0
    for e, i, what, t0, t1 in turret_spans(changes):
        word = "out of action" if what == "out" else "destroyed"
        inf = hi.Influence(f"turret-{what}:{i + 1}", f"Main turret {i + 1} {word}", "damage", hi.HINDERS, "",
                           source="recorded")
        add(t0, e, **hi.row(inf, hi.Span(t0, t1)))
        n += 1
    return n


#: The parquet key the row format's version is written under, and the version (influence-rows draft 4).
FORMAT_KEY = b"heat3d.influences.version"
FORMAT = b"4"
#: The side file's key columns, as the main table has them: the same time base and unit keys.
KEYS = {"match": "s", "map": "s", "time": "d", "battleTime": "f", "event": "s", "entity": "l", "player": "s",
        "team": "s", "vehicle": "s"}


def table_of(rows: list[dict[str, Any]]) -> Any:
    """
    The side file `<match>.influences.parquet` (role `influences` in the match's .3dheat): one row per influence, never
    rows of the main table, so they count in no heat, event list or row count of the viewer.
    """
    import pyarrow as pa

    kinds = {"s": pa.string(), "d": pa.float64(), "f": pa.float64(), "i": pa.int32(), "l": pa.int64()}
    cols = {**KEYS, **{k: ("d" if v == "f" else v) for k, v in hi.COLUMNS.items()}}
    t = pa.table({k: pa.array([r.get(k) for r in rows], kinds[v]) for k, v in cols.items()})
    return t.replace_schema_metadata({FORMAT_KEY: FORMAT})
