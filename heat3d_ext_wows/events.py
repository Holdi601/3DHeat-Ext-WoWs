"""
The rows the game's definitions make possible (`named`): turrets, gun fire, hits with their damage and kind,
fires, floods and modules. The words used are the game-neutral ones every 3DHeat converter writes
(docs/table.md): weapons `main_gun`, `secondary_gun`, `torpedo`, `aircraft`, `fire`, `flooding`, `unknown`;
damage kinds `penetration`, `overpen`, `nopen`, `ricochet`, `explosion`, `torpedo`, `impact`, `fire`, `flooding`,
`unknown`; ship parts `bow`, `midship`, `stern`, `citadel` and the modules in `MODULES`.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

from . import named as nm
from . import params as pm
from . import stream as st

#: A ship hit's kind by the game's hit type (`receiveShotKills`), checked against the recording player's own
#: per-shell reports: 96 penetrated, 97 ricochet (always sent with the shell's new velocity), 98 citadel,
#: 99 the common hit (HE exploded, SAP penetrated, AP shattered), 100 overpenetrated.
HIT_KINDS = {96: "penetration", 97: "ricochet", 98: "penetration", 100: "overpen"}
CITADEL = 98
#: Hit types of a shell, torpedo, bomb or depth charge that ended off any ship (30 test replays, by what ended):
#: 0 a torpedo's end of run, 64 water (shells, torpedoes), 32 and 34 bombs and depth charges going off in the
#: water, 8 and 72 rare (land, as far as can be told).
OFF_SHIP = {0: "ran_out", 64: "water", 32: "water", 34: "water", 8: "land", 72: "land"}

#: The module a hit location is, by its type (`id // 1000`): read from which ships have how many of each and from
#: the repair times the game sends (docs/how-it-reads.md). Types not listed are parts of the hull.
MODULES = {1: "main_turret", 2: "secondary_turret", 5: "engine", 8: "flight_deck", 9: "torpedo_tube",
           10: "magazine", 11: "hangar", 12: "aa_mount", 14: "steering", 15: "depth_charge", 21: "sonar"}
#: A turn smaller than this is no turn (the aim's bearing comes in steps of 1.4 degrees).
STILL = math.radians(1.5)
#: Metres per world unit on a ship (as `replay.SHIP_METRES`), and a middling ship's length when none is known.
SHIP_METRES, LENGTH = 15.0, 180.0


def hit_kind(hit_type: int, ammo: str | None, game: str | None = None) -> str:
    """A hit on a ship as a general damage kind, by the game's hit type and the ammunition."""
    if ammo == "torpedo":
        return "torpedo"
    if ammo in ("bomb", "rocket", "depth_charge") and hit_type != 97:
        return "penetration" if (game or "").endswith("AP") and hit_type in (96, 98, 100) else "explosion"
    if hit_type in HIT_KINDS:
        return HIT_KINDS[hit_type]
    if hit_type == 99:
        return {"HE": "explosion", "SAP": "penetration", "AP": "nopen", "torpedo": "torpedo", "bomb": "explosion",
                "rocket": "explosion", "depth_charge": "explosion"}.get(ammo or "", "impact")
    return "impact"


def section(x: float, length: float | None) -> str:
    """bow, midship or stern by the point's metres forward of the ship's middle: the outer 30 % at each end."""
    half = (length or LENGTH) / 2
    return "bow" if x > 0.4 * half else "stern" if x < -0.4 * half else "midship"


def wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


# ------------------------------------------------------------------------------------------------- turrets


@dataclass
class _Gun:
    weapon: int
    gid: int
    speed: float
    arc: tuple[float, float]
    rest: float
    yaw: float | None = None  # turret frame
    pitch: float = 0.0
    at: float = 0.0
    goal: float | None = None
    synced: float = -math.inf

    def now(self, t: float) -> float | None:
        """The turn at `t`, turning towards `goal` at `speed` since `at`."""
        if self.yaw is None:
            return None
        if self.goal is None or self.speed <= 0:
            return self.goal if self.goal is not None else self.yaw
        d = self.goal - self.yaw
        step = self.speed * max(0.0, t - self.at)
        return self.goal if abs(d) <= step else self.yaw + math.copysign(step, d)


def turrets(n: nm.Named, ship_guns: dict[int, list[pm.Gun]], heading: Callable[[int, float], float | None],
            emit: Callable[..., None], ships: set[int],
            salvoes: list[tuple[float, int, float]] = ()) -> dict[str, Any]:
    """
    `turret` keyframes per main gun: exact where the game synchronises a gun (`sync`), on the target where the ship
    fires its main battery (`fire`: `salvoes` as time, ship, world bearing of the shells' aim point), else turning
    towards the ship's aim at the gun's traverse speed within its arc (`aim`); secondaries at their
    synchronisations only. `ship_guns` the main guns per ship entity (from the parameters; without them a ship's
    guns are those the synchronisations name, turning at once). Each gun's rest direction (fore or aft) is taken
    from the synchronisations where they come with a fresh aim, else from the parameters. Returns counts and how
    far the simulation was from the game's next synchronisation.
    """
    events: list[tuple[float, int, str, Any]] = []
    for t, e, weapon, gid, yaw, pitch, _alive in n.guns:
        events.append((t, 0, "sync", (e, weapon, gid, yaw, pitch)))
    for t, e, bearing in salvoes:
        events.append((t, 1, "fire", (e, bearing)))
    for e, aims in n.aims.items():
        for t, raw in aims:
            events.append((t, 2, "aim", (e, nm.aim(raw)[0])))
    events.sort(key=lambda x: (x[0], x[1]))
    guns: dict[tuple[int, int, int], _Gun] = {}
    votes: dict[tuple[int, int], list[int]] = defaultdict(lambda: [0, 0])

    def gun(e: int, weapon: int, gid: int) -> _Gun:
        k = (e, weapon, gid)
        if k not in guns:
            spec = ship_guns.get(e, []) if weapon == pm.MAIN else []
            g = spec[gid] if gid < len(spec) else None
            guns[k] = _Gun(weapon, gid, g.speed if g else 0.0, g.arc if g else (-math.pi, math.pi),
                           g.rest if g else 0.0)
        return guns[k]

    for e in ships:
        for gid, _ in enumerate(ship_guns.get(e, [])):
            gun(e, pm.MAIN, gid)
    counts: dict[str, Any] = {"sync": 0, "aim": 0, "fire": 0}
    errors: dict[str, list[float]] = {"all": [], "freshAim": []}
    last_aim: dict[int, tuple[float, float]] = {}

    def key(g: _Gun, e: int, t: float, how: str) -> None:
        y = g.now(t)
        if y is None:
            return
        emit(t, e, weapon=pm.WEAPONS.get(g.weapon, "unknown"), gunId=g.gid,
             gun=g.gid + 1 if g.weapon == pm.MAIN else None, turretYaw=round(wrap(y), 4),
             turretPitch=round(g.pitch, 4), how=how)
        counts[how] += 1

    def settle(g: _Gun, e: int, until: float) -> None:
        """The keyframe where a turn ends, when it ends before `until`."""
        if g.yaw is None or g.goal is None or g.speed <= 0:
            return
        end = g.at + abs(g.goal - g.yaw) / g.speed
        if end < until:
            g.yaw, g.at = g.goal, end
            g.goal = None
            key(g, e, end, "aim")

    def toward(g: _Gun, e: int, t: float, goal: float) -> None:
        """Turn `g` towards `goal` (turret frame) from `t`, with keyframes only where the motion changes."""
        if g.yaw is None:
            g.yaw, g.at = goal, t  # never seen before: starts on the aim
            key(g, e, t, "aim")
            return
        if g.speed <= 0:  # no traverse speed known: the turret is where the aim says
            if abs(goal - g.yaw) >= STILL:
                g.goal = None
                key(g, e, t, "aim")
                g.yaw, g.at = goal, t
                key(g, e, t, "aim")
            return
        moving = 0 if g.goal is None else math.copysign(1, g.goal - g.yaw)
        g.yaw, g.at = g.now(t), t
        if abs(goal - g.yaw) < STILL:
            if moving:  # stops here
                g.goal = None
                key(g, e, t, "aim")
            return
        if moving != math.copysign(1, goal - g.yaw):
            key(g, e, t, "aim")  # starts, or turns back: a keyframe; a turn that goes on needs none
        g.goal = goal

    for t, _, kind, data in events:
        if kind == "sync":
            e, weapon, gid, yaw, pitch = data
            g = gun(e, weapon, gid)
            settle(g, e, t)
            was = g.now(t)
            fresh = e in last_aim and t - last_aim[e][0] <= 3.0
            if weapon == pm.MAIN and fresh:
                h = heading(e, t)
                if h is not None:
                    v = votes[(e, gid)]
                    v[abs(wrap(last_aim[e][1] - h - wrap(yaw))) > math.pi / 2] += 1
                    g.rest = math.pi if v[1] > v[0] else 0.0
            if was is not None and weapon == pm.MAIN and t - g.synced > 5.0:
                errors["all"].append(abs(wrap(was - yaw)))
                if fresh:
                    errors["freshAim"].append(abs(wrap(was - yaw)))
            g.synced = t
            g.yaw, g.pitch, g.at, g.goal = wrap(yaw), -wrap(pitch), t, None
            key(g, e, t, "sync")
            continue
        e, bearing = data
        h = heading(e, t)
        if h is None:
            continue
        if kind == "aim":
            last_aim[e] = (t, bearing)
        for (ge, weapon, _gid), g in guns.items():
            if ge != e or weapon != pm.MAIN:
                continue
            settle(g, e, t)
            goal = min(max(wrap(bearing - h - g.rest), g.arc[0]), g.arc[1])
            if kind == "fire":
                # It fired: on its target now (a turn under way ends here).
                if g.yaw is not None and g.goal is None and abs(goal - g.yaw) < STILL:
                    continue
                if g.yaw is not None and g.goal is not None:
                    g.yaw, g.at = g.now(t), t
                    key(g, e, t, "aim")
                g.yaw, g.at, g.goal = goal, t, None
                key(g, e, t, "fire")
                continue
            toward(g, e, t, goal)
    for (e, _w, _gid), g in guns.items():
        settle(g, e, math.inf)
    for name, errs in errors.items():
        if errs:
            # How far the simulated main turrets were from the game's own value when it next synchronised them.
            errs.sort()
            counts[f"syncCheck{name[0].upper()}{name[1:]}"] = {
                "n": len(errs), "medianDeg": round(math.degrees(errs[len(errs) // 2]), 1),
                "p90Deg": round(math.degrees(errs[int(0.9 * (len(errs) - 1))]), 1)}
    return counts


def gunfire(n: nm.Named, emit: Callable[..., None]) -> int:
    count = 0
    for t, e, weapon, bits in n.gunfire:
        for gid in range(32):
            if bits >> gid & 1:
                emit(t, e, weapon=pm.WEAPONS.get(weapon, "unknown"), gunId=gid,
                     gun=gid + 1 if weapon == pm.MAIN else None)
                count += 1
    return count


# ------------------------------------------------------------------------------------------- hits and damage


@dataclass
class Impact:
    row: dict[str, Any]
    time: float
    owner: int
    ship: int | None
    hit_type: int
    weapon: str
    ammo: str | None
    kind: str | None
    local: tuple[float, float, float] | None
    done: bool = False
    place: tuple[float, float, float] | None = None  # where the shell ended (world)


@dataclass
class Burn:
    id: int
    ship: int
    zone: int
    flood: bool
    start: float
    end: float = math.inf
    attacker: int | None = None
    local: tuple[float, float, float] | None = None
    #: The impact that set it (weapon, ammunition), where one was found.
    cause: Impact | None = None
    #: Why it ended: burnt_out, repaired (the Damage Control Party), sunk, or battle_end (still burning).
    ended: str = "battle_end"
    #: The damage its ticks dealt (the game's bookings), and how many ticks.
    damage: float = 0.0
    ticks: int = 0
    #: Whether every tick was its own (False where ticks of several fires were booked as one and split).
    exact: bool = True
    #: Whether the start and end were seen as they happened (False: the ship was out of sight just before, so the
    #: change came when it was seen again - the real moment lies in that gap).
    start_seen: bool = True
    end_seen: bool = True

    @property
    def compartment(self) -> str:
        names = FLOOD_COMPARTMENTS if self.flood else FIRE_COMPARTMENTS
        return names[self.zone] if 0 <= self.zone < len(names) else f"zone_{self.zone + 1}"


#: The fire and flood compartments by the bit's place in `burningFlags` (fires first, then floods), read from where
#: the shells and torpedoes that set them struck (30 test replays, the hit's metres forward of the middle: fire
#: bits median +49, +17, -10, -45 m; flood bits +37, -32 m).
FIRE_COMPARTMENTS = ("bow", "amidships_fore", "amidships_aft", "stern")
FLOOD_COMPARTMENTS = ("fore", "aft")
#: Where on the hull each compartment's fire or flood is drawn when no hit placed it: share of the ship's length
#: forward of its middle (the medians above over a 200 m ship).
FIRE_AT = (0.25, 0.08, -0.05, -0.22)
FLOOD_AT = (0.19, -0.16)


def burn_place(b: Burn, length: float | None) -> tuple[tuple[float, float, float], str]:
    """Where on the hull to draw it (metres, ship frame) and how that was found: hit, or compartment."""
    if b.local is not None:
        return b.local, "hit"
    at = FLOOD_AT if b.flood else FIRE_AT
    share = at[b.zone] if 0 <= b.zone < len(at) else 0.0
    return (share * (length or LENGTH), 0.0 if b.flood else 5.0, 0.0), "compartment"


@dataclass
class Links:
    """What the damage bookings were matched with, for the match document's check."""

    counts: dict[str, int] = field(default_factory=lambda: defaultdict(int))


def burns(n: nm.Named, ship_params: Callable[[int], pm.Ship | None], impacts: list[Impact],
          repairs: dict[int, list[tuple[float, float]]] | None = None, deaths: dict[int, float] | None = None,
          unseen: Callable[[int, float], bool] | None = None) -> list[Burn]:
    """
    Each fire and flood from the ship's `burningFlags`: a bit per fire compartment, then per flood compartment,
    as the game sends them. The impact that set it: the ship's impact of at most a second before (an HE shell, bomb
    or rocket for a fire, a torpedo for a flood, where there is one). Why it ended: `repairs` - per ship the times
    the Damage Control Party worked (start, until) - a bit cleared then; `deaths` - per ship its sinking - cleared
    at or after it; else burnt out (cleared mid-battle), or still burning when the replay ends. `unseen(ship, t)`:
    whether the ship was out of sight just before `t` - a change then came when it was seen again (`start_seen`,
    `end_seen` False; such an end is `out_of_sight`, its moment unknown). Bits past the ship's fire and flood
    compartments are left out (`Named.counts["burnOtherBits"]`).
    """
    out: list[Burn] = []
    repairs = repairs or {}
    deaths = deaths or {}
    for e, flags in n.burning.items():
        sp = ship_params(e)
        fires = sp.fires if sp else 4
        floods = sp.floods if sp else 2
        open_: dict[int, Burn] = {}
        last = 0
        for t, v in flags:
            for b in range(16):
                was, now = last >> b & 1, v >> b & 1
                if b >= fires + floods:
                    if now and not was:
                        n.counts["burnOtherBits"] += 1
                    continue
                late = bool(unseen and unseen(e, t))
                if now and not was:
                    flood = b >= fires
                    # The flag comes with the hit or up to half a second before the hit's own packet.
                    # Only what sets one: an HE shell, bomb or rocket a fire, a torpedo or depth charge a flood; the
                    # flag comes up to half a second before the hit's own packet (a flood up to five after).
                    near = (-5.0, 1.0) if flood else (-0.6, 1.0)
                    cause = [] if late else [i for i in impacts if i.ship == e and near[0] <= t - i.time <= near[1]]
                    if flood:
                        cause = [i for i in cause if i.ammo in ("torpedo", "depth_charge") or i.weapon == "torpedo"]
                    else:
                        cause = [i for i in cause if i.ammo in ("HE", "bomb", "rocket")]
                    c = min(cause, key=lambda i: abs(i.time - t)) if cause else None
                    burn = Burn(len(out) + 1, e, b - fires if flood else b, flood, t,
                                attacker=c.owner if c else None, local=c.local if c else None, cause=c,
                                start_seen=not late)
                    out.append(burn)
                    open_[b] = burn
                elif was and not now and b in open_:
                    burn = open_.pop(b)
                    burn.end = t
                    if e in deaths and t >= deaths[e] - 0.5:
                        burn.ended = "sunk"
                    elif late:
                        burn.ended, burn.end_seen = "out_of_sight", False
                    elif any(a - 0.5 <= t <= u + 0.5 for a, u in repairs.get(e, ())):
                        burn.ended = "repaired"
                    else:
                        burn.ended = "burnt_out"
            last = v
        for burn in open_.values():
            if e in deaths:
                burn.end, burn.ended = deaths[e], "sunk"
    return out


def burn_damage(burning: list[Burn], parts: list[list[dict[str, Any]]]) -> None:
    """Each fire's and flood's damage from the booking parts `classify` gave it (`fireId`, `floodId`)."""
    by_id = {b.id: b for b in burning}
    for ps in parts:
        for p in ps:
            ids = p.get("burnIds") or ([p.get("fireId") or p.get("floodId")] if p.get("fireId") or p.get("floodId")
                                       else [])
            for i in ids:
                b = by_id.get(i)
                if b is not None:
                    b.damage += float(p.get("value") or 0.0) / len(ids)
                    b.ticks += 1
                    if len(ids) > 1:
                        b.exact = False


def classify(dec: st.Decoded, n: nm.Named, impacts: list[Impact], burning: list[Burn], own: int | None,
             ship_params: Callable[[int], pm.Ship | None], is_carrier: Callable[[int], bool]) -> list[list[dict[str, Any]]]:
    """
    Per damage booking (`dec.damage` order) its parts, each with its `value` and what it was: kind, weapon, ammo,
    part, and how it was matched. Sets the matched impacts' damage on their rows.

    The game books damage per attacker and moment: one number for the shells of a salvo that struck together, and
    with them that attacker's fire or flood tick of the same moment. The recording player's own shells come with
    the game's damage per shell, so their bookings are split exactly: the shells, and what is left (a fire or flood
    tick where one burns). Other bookings are not split.
    """
    by_pair: dict[tuple[int, int], list[Impact]] = defaultdict(list)
    for i in impacts:
        if i.ship is not None:
            by_pair[(i.owner, i.ship)].append(i)
    # The recording player's own hits: the game's per-shell damage, each with the own impact just before it.
    own_hits: dict[int, list[tuple[float, float, Impact | None]]] = defaultdict(list)
    for t, _ammo, _bits, victim, dmg in n.own_hits:
        cand = [i for i in by_pair.get((own, victim), []) if not i.done and -0.6 <= i.time - t <= 0.05]
        imp = cand[0] if cand else None
        if imp is not None:
            imp.done = True
            imp.row.update(value=dmg, matchedBy="exact")
        own_hits[victim].append((t, dmg, imp))
    groups = 0
    out: list[list[dict[str, Any]]] = []

    def over_time(t: float, victim: int, attacker: int, dmg: float) -> dict[str, Any] | None:
        active = [b for b in burning if b.ship == victim and b.start <= t <= b.end + 1.5
                  and b.attacker in (attacker, None)]
        if not active:
            return None
        fires = [b for b in active if not b.flood]
        floods = [b for b in active if b.flood]
        if not _tick_size(dmg, fires, floods, ship_params(victim), n.max_health.get(victim)):
            return None  # far more than a tick of what burns: a hit not matched
        pick = fires if fires and not floods else floods if floods and not fires else _closer(
            fires, floods, dmg, ship_params(victim), n.max_health.get(victim))
        b = pick[0]
        word = "flooding" if b.flood else "fire"
        row = {"value": dmg, "matchedBy": "flood" if b.flood else "fire", "damageKind": word, "weapon": word,
               "damagePart": b.compartment, "damagePartGame": f"{'flood' if b.flood else 'fire'} zone {b.zone + 1}",
               "fireId" if not b.flood else "floodId": b.id}
        if len(pick) > 1:
            # One booking for several of this attacker's fires (or floods) at once: the game's one number.
            row["burnIds"] = [x.id for x in pick]
            row["damagePart"] = None
        return row

    for t, victim, attacker, dmg in dec.damage:
        if attacker == own and own_hits.get(victim):
            got, total = [], 0.0
            for h in [h for h in own_hits[victim] if -1.0 <= h[0] - t <= 0.1]:
                if total + h[1] > dmg + 0.5:
                    break
                got.append(h)
                total += h[1]
            if got:
                for h in got:
                    own_hits[victim].remove(h)
                ims = [h[2] for h in got if h[2] is not None]
                kinds = {i.kind for i in ims}
                parts_ = {i.row.get("damagePart") for i in ims}
                parts = [{"value": total, "matchedBy": "exact", "damageKind": kinds.pop() if len(kinds) == 1 else "impact",
                          "weapon": ims[0].weapon if ims else "unknown", "ammoType": ims[0].ammo if ims else None,
                          "damagePart": parts_.pop() if len(parts_) == 1 else None, "groupShells": len(got)}]
                rest = dmg - total
                if rest > 0.5:
                    parts.append(over_time(t, victim, attacker, rest) or {"value": rest, "matchedBy": "none",
                                                                           "damageKind": "unknown", "weapon": "unknown"})
                out.append(parts)
                continue
        cand = [i for i in by_pair.get((attacker, victim), []) if not i.done and -1.0 <= i.time - t <= 0.05
                and i.hit_type != 97]
        if len(cand) == 1:
            i = cand[0]
            i.done = True
            i.row.update(value=dmg, matchedBy="time+attacker")
            out.append([{"value": dmg, "matchedBy": "time+attacker", "damageKind": i.kind, "weapon": i.weapon,
                         "ammoType": i.ammo, "damagePart": i.row.get("damagePart")}])
            continue
        if len(cand) > 1:
            groups += 1
            for i in cand:
                i.done = True
                i.row.update(matchedBy="group", damageGroup=groups, groupDamage=dmg, groupShells=len(cand))
            kinds = {i.kind for i in cand}
            parts_ = {i.row.get("damagePart") for i in cand}
            out.append([{"value": dmg, "matchedBy": "group", "damageKind": kinds.pop() if len(kinds) == 1 else "impact",
                         "weapon": cand[0].weapon, "ammoType": cand[0].ammo, "damageGroup": groups,
                         "groupShells": len(cand), "damagePart": parts_.pop() if len(parts_) == 1 else None}])
            continue
        tick = over_time(t, victim, attacker, dmg)
        if tick is not None:
            out.append([tick])
            continue
        out.append([{"value": dmg, "matchedBy": "none", "damageKind": "unknown",
                     "weapon": "aircraft" if is_carrier(attacker) else "unknown"}])
    return out


#: Seconds between fire and flood ticks (the game's bookings, 30 test replays), and how far a booking may exceed the
#: ticks of what burns (fire-damage skills and flags change it) before it is no tick.
TICK, TICK_SLACK = 1.15, 2.5


def _tick_size(dmg: float, fires: list[Burn], floods: list[Burn], sp: pm.Ship | None, full: float | None) -> bool:
    """Whether `dmg` can be one tick of these fires and floods (True where the ship's figures are not known)."""
    if not sp or not full or not sp.fire_dps or not sp.flood_dps:
        return True
    rate = sum(sp.fire_dps[min(b.zone, len(sp.fire_dps) - 1)] for b in fires) + sum(
        sp.flood_dps[min(b.zone, len(sp.flood_dps) - 1)] for b in floods)
    return dmg <= full * rate * TICK * TICK_SLACK + 1.0


def _closer(fires: list[Burn], floods: list[Burn], dmg: float, sp: pm.Ship | None, full: float | None) -> list[Burn]:
    """Both burn and flood: the one whose damage a second is nearer the booking."""
    if not sp or not full or not sp.fire_dps or not sp.flood_dps:
        return fires
    f = full * sum(sp.fire_dps[min(b.zone, len(sp.fire_dps) - 1)] for b in fires)
    w = full * sum(sp.flood_dps[min(b.zone, len(sp.flood_dps) - 1)] for b in floods)
    return fires if abs(dmg - f) <= abs(dmg - w) else floods


def modules(n: nm.Named) -> list[tuple[nm.Module, str]]:
    """Each module's changes of state: first damaged, out of action, destroyed, repaired."""
    last: dict[tuple[int, int], tuple[float, int]] = {}
    out = []
    for m in n.modules:
        k = (m.entity, m.id)
        hp, state = last.get(k, (1.0, 0))
        what = None
        if m.state == 3 or (m.health == 0 and state != 3):
            what = "destroyed" if state != 3 else None
        elif m.state == 2 and state != 2:
            what = "out"
        elif m.state == 0 and state in (2, 3):
            what = "repaired"
        elif m.state == 0 and m.health < 1.0 and hp >= 1.0:
            what = "damaged"
        last[k] = (m.health, 3 if m.state == 3 or m.health == 0 else m.state)
        if what:
            out.append((m, what))
    return out


def part_of_module(mid: int) -> str:
    return MODULES.get(mid // 1000, "hull_section")
