"""
What a battle was fought over and what the ships were ordered to do, from the entity states `states` follows and the
ships' own properties: capture zones and who held them, the score, smoke screens, power-ups, the winner, rudder and
engine orders, who was detected, repairs and the quick commands.

Read only with the game's entity definitions for the replay's build. Teams are the recording player's (ally, enemy) in
the table; in the match document's `objectives` and the sidecar `<match>.objectives.parquet` they are 1 (ally) and 2
(enemy), as `ownerLabels` says, and a capture's progress runs -100..100, positive towards team 2 - the shape every
3DHeat converter shares.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from . import entitydefs as ed
from . import states as ss
from . import stream as st

#: `InteractiveZone.type`: a zone the teams capture; one that gives a power-up. (12 is local weather.)
CAPTURE_ZONE, POWER_UP = 9, 6
#: The entity's own way of saying nobody.
NOBODY = -1
OWNERS = {"ally": 1, "enemy": 2}
#: A smoke screen's layer: a ship whose smoke generator ran and that was no farther than this (world units).
SMOKE_NEAR = 40.0
LEAVE = 4


@dataclass
class Smoke:
    entity: int
    radius: float
    #: Each puff: [from, until (inf: to the end), x, y, z]
    puffs: list[list[float]] = field(default_factory=list)
    open: list[int] = field(default_factory=list)


@dataclass
class Zone:
    entity: int
    index: int | None
    position: tuple[float, float, float]
    radius: float
    owner: int
    seconds: float
    #: (time, owner, progress 0..1, invading team, both inside)
    steps: list[tuple[float, int, float, int, bool]] = field(default_factory=list)

    @property
    def letter(self) -> str:
        return chr(65 + self.index) if self.index is not None and 0 <= self.index < 26 else ""


@dataclass
class Battle:
    zones: dict[int, Zone] = field(default_factory=dict)
    smokes: dict[int, Smoke] = field(default_factory=dict)
    #: (time, {team id: score})
    scores: list[tuple[float, dict[int, int]]] = field(default_factory=list)
    #: power-up zones: entity -> [from, until, position, radius]
    spots: dict[int, list[Any]] = field(default_factory=dict)
    #: (time, parameter id, ships)
    picked: list[tuple[float, int, list[int]]] = field(default_factory=list)
    kinds: dict[int, int] = field(default_factory=dict)  # power-up zone -> parameter id
    result: tuple[int, int] | None = None
    result_time: float | None = None
    rules: dict[str, Any] = field(default_factory=dict)
    counts: dict[str, Any] = field(default_factory=dict)
    #: stream offsets of what was read -> its name
    read: dict[int, str] = field(default_factory=dict)


def read(stream: bytes, idx: Any, calls: list[Any], defs: Any) -> Battle:
    """The battle's zones, smoke, score, power-ups and result."""
    b = Battle()
    seen_drops: dict[int, tuple[int, int]] = {}

    def capture(props: dict[str, Any]) -> dict[str, Any]:
        return (props.get("componentsState") or {}).get("captureLogic") or {}

    def zone(t: float, e: int, what: str, props: dict[str, Any]) -> None:
        kind = props.get("type")
        if kind == POWER_UP:
            if what == "create":
                b.spots.setdefault(e, [t, math.inf, props["_position"], float(props.get("radius") or 0)])
            return
        logic = capture(props)
        if kind != CAPTURE_ZONE or not logic:
            return
        z = b.zones.get(e)
        owner = int(props.get("teamId", NOBODY))
        if z is None:
            point = (props.get("componentsState") or {}).get("controlPoint") or {}
            z = b.zones[e] = Zone(e, point.get("index"), props["_position"], float(props.get("radius") or 0), owner,
                                  float(logic.get("captureTime") or 0))
        step = (owner, round(float(logic.get("progress") or 0), 4), int(logic.get("invaderTeam", NOBODY)),
                bool(logic.get("bothInside")))
        # A capture ends with the last share of its progress still standing: with nobody capturing it is none.
        if step[2] == NOBODY:
            step = (owner, 0.0, NOBODY, step[3])
        if z.steps and z.steps[-1][0] == t:
            z.steps[-1] = (t, *step)
        elif not z.steps or z.steps[-1][1:] != step:
            z.steps.append((t, *step))

    def smoke(t: float, e: int, what: str, props: dict[str, Any], path: list[Any]) -> None:
        s = b.smokes.get(e)
        if s is None or what == "create":
            s = s or b.smokes.setdefault(e, Smoke(e, float(props.get("radius") or 0)))
            _close(s, t)  # seen again: what was there before is told anew
            _puffs(s, t, props.get("points") or [])
        elif what == "points":
            if path and isinstance(path[-1], tuple):
                first, last, n = path[-1]
                for i in s.open[first:last]:
                    s.puffs[i][1] = t
                new = []
                for p in props["points"][first : first + n]:
                    new.append(len(s.puffs))
                    s.puffs.append([t, math.inf, *map(float, p)])
                s.open[first:last] = new
            else:
                _close(s, t)
                _puffs(s, t, props["points"])
        elif what == "radius":
            s.radius = max(s.radius, float(props["radius"]))

    def logic(t: float, what: str, props: dict[str, Any], path: list[Any]) -> None:
        state = props.get("state") or {}
        if what == "create" or path[:2] == ["missions", "teamsScore"]:
            missions = state.get("missions") or {}
            now = {int(x["teamId"]): int(x["score"]) for x in missions.get("teamsScore") or []}
            if now and (not b.scores or b.scores[-1][1] != now):
                if b.scores and b.scores[-1][0] == t:
                    b.scores.pop()
                b.scores.append((t, now))
            b.rules = {k: missions[k] for k in ("teamWinScore", "teamLoseScore", "hold", "kill") if missions.get(k)}
        if what == "battleResult" or what == "create":
            r = props.get("battleResult") or {}
            if int(r.get("winnerTeamId", -2)) >= NOBODY and r.get("finishReason"):
                b.result, b.result_time = (int(r["winnerTeamId"]), int(r["finishReason"])), t
        if path[:1] == ["drop"] or what == "create":
            drop = state.get("drop") or {}
            here = {int(d["id"]): (int(d["zoneId"]), int(d["paramsId"])) for d in drop.get("data") or []}
            for z, kind in here.values():
                b.kinds[z] = kind
            if path[:2] == ["drop", "picked"] and isinstance(path[-1], tuple):
                first, _last, n = path[-1]
                for p in drop["picked"][first : first + n]:
                    b.picked.append((t, int(p["paramsId"]), [int(o) for o in p["owners"]]))
            for i, (z, _kind) in seen_drops.items():
                if i not in here and z in b.spots:
                    b.spots[z][1] = min(b.spots[z][1], t)
            seen_drops.clear()
            seen_drops.update(here)

    def told(t: float, e: int, kind: str, what: str, props: dict[str, Any], path: list[Any]) -> None:
        if kind == "InteractiveZone":
            zone(t, e, what, props)
        elif kind == "SmokeScreen":
            smoke(t, e, what, props, path)
        else:
            logic(t, what, props, path)

    got = ss.follow(stream, idx, calls, defs, {"InteractiveZone", "SmokeScreen", "BattleLogic"}, told, st.PROPERTY)
    # An entity that leaves takes its cloud with it.
    for r in idx[idx["type"] == LEAVE]:
        if int(r["size"]) == 4:
            (e,) = struct.unpack_from("<I", stream, int(r["at"]))
            if e in b.smokes:
                for p in b.smokes[e].puffs:
                    if p[0] <= float(r["time"]) < p[1]:
                        p[1] = float(r["time"])
    b.read = got["read"]
    b.counts = {"changes": got["changes"], "notRead": sum(got["failed"].values())}
    return b


def _close(s: Smoke, t: float) -> None:
    for i in s.open:
        s.puffs[i][1] = min(s.puffs[i][1], t)
    s.open = []


def _puffs(s: Smoke, t: float, points: list[Any]) -> None:
    for p in points:
        s.open.append(len(s.puffs))
        s.puffs.append([t, math.inf, *map(float, p)])


def _spot(b: Battle, t: float, kind: int, ships: list[int], where: Callable[[int, float], Any], taken: set[int]) -> int | None:
    """The power-up zone of that kind that went when it was picked up; of several the one nearest to who took it."""
    best = None
    for e, (_t0, t1, at, _r) in b.spots.items():
        if b.kinds.get(e) != kind or abs(t1 - t) >= 0.5 or e in taken:
            continue
        d = min((math.hypot(p[0] - at[0], p[2] - at[2]) for p in (where(s, t) for s in ships) if p), default=math.inf)
        if best is None or d < best[0]:
            best = (d, e)
    return best[1] if best else None


# ------------------------------------------------------------------ into the match


def teams(creates: list[tuple[float, int, dict[str, Any]]], team_of: Callable[[int], str]) -> dict[int, str]:
    """The game's team numbers as ally and enemy, from the ships' own; empty when they do not agree."""
    found: dict[int, set[str]] = {}
    for _t, e, props in creates:
        side = team_of(e)
        if isinstance(props.get("teamId"), int) and side in OWNERS:
            found.setdefault(int(props["teamId"]), set()).add(side)
    if any(len(v) != 1 for v in found.values()) or len({next(iter(v)) for v in found.values()}) != len(found):
        return {}
    out = {k: next(iter(v)) for k, v in found.items()}
    if len(out) == 1 and next(iter(out)) in (0, 1):
        # Only one side was ever in view: the other number is the other side.
        (k, side), = out.items()
        out[1 - k] = "enemy" if side == "ally" else "ally"
    return out


def objectives(b: Battle, sides: dict[int, str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The match document's `objectives` and the rows of `<match>.objectives.parquet`."""
    def owner(team: int) -> int:
        return OWNERS.get(sides.get(team, ""), 0)

    docs, rows = [], []
    for z in sorted(b.zones.values(), key=lambda z: (z.index is None, z.index, z.entity)):
        name = z.letter or str(z.entity)
        docs.append({"type": "capture_zone", "name": name, "letter": z.letter, "zone": name, "zoneId": z.entity,
                     "shape": "cylinder", "position": [round(v, 2) for v in z.position], "radius": z.radius,
                     "height": 0, "ownerAtStart": owner(z.owner), "captureSeconds": z.seconds})
        last = owner(z.owner)
        for t, team, progress, invader, both in z.steps:
            now = owner(team)
            by = owner(invader)
            rows.append({"time": t, "zone": name, "zoneId": z.entity, "owner": now,
                         "event": ("captured" if now else "neutralised") if now != last else
                         "contested" if both else "progress",
                         "progress": round(progress * 100) * (1 if by == 2 else -1 if by == 1 else 0),
                         "x": z.position[0], "y": z.position[1], "z": z.position[2]})
            last = now
    rows.sort(key=lambda r: (r["time"], r["zone"]))
    return docs, rows


def objectives_table(rows: list[dict[str, Any]]) -> Any:
    """The capture zones over time: a row per change (3DHeat's docs/converters.md)."""
    import pyarrow as pa

    kinds = {"time": pa.float64(), "event": pa.string(), "zone": pa.string(), "zoneId": pa.int64(), "owner": pa.int32(),
             "progress": pa.int32(), "x": pa.float32(), "y": pa.float32(), "z": pa.float32()}
    return pa.table({k: pa.array([r.get(k) for r in rows], t) for k, t in kinds.items()})


def power_up_names(table: dict[str, Any] | None) -> dict[int, str]:
    """Each power-up's word (health, repair, damage, reload ...) by its parameter id, from the game's marker names."""
    out = {}
    for v in (table or {}).values():
        if isinstance(v, dict) and (v.get("typeinfo") or {}).get("species") == "Drop":
            out[int(v["id"])] = str(v.get("markerNameActive") or v.get("name") or "").removesuffix("_active")
    return out


def smoke_rows(b: Battle, end: float, uses: list[tuple[float, int, str, float]],
               where: Callable[[int, float], Any], add: Callable[..., None]) -> dict[str, int]:
    """
    One `smoke` row a puff: its place, `value` its radius, `seconds` how long it stood. The unit is the ship that laid
    it: the one whose smoke generator was running and that was nearest to the screen's first puff.
    """
    counts = {"screens": len(b.smokes), "puffs": 0, "withShip": 0}
    for s in b.smokes.values():
        if not s.puffs:
            continue
        t0, _u, x, _y, z = s.puffs[0]
        best = None
        for t, e, kind, until in uses:
            if kind != "smokeGenerator" or not t - 2 <= t0 <= until + 2:
                continue
            at = where(e, t0)
            if at is not None:
                d = math.hypot(at[0] - x, at[2] - z)
                if d <= SMOKE_NEAR and (best is None or d < best[0]):
                    best = (d, e)
        counts["withShip"] += best is not None
        for t, until, px, py, pz in s.puffs:
            add("smoke", t, best[1] if best else None, (px, py, pz), value=round(s.radius, 2),
                seconds=round(min(until, end) - t, 2), how="seen" if until < end else "end", smokeId=s.entity)
            counts["puffs"] += 1
    return counts


def power_ups(b: Battle, names: dict[int, str], label: Callable[[int], Any], where: Callable[[int, float], Any],
              add: Callable[..., None]) -> list[dict[str, Any]]:
    """The match document's `powerUps` (where each lay, from when, until when, who took it); a `power_up` row a taker."""
    out = {}
    for e, (t0, t1, at, radius) in b.spots.items():
        out[e] = {"kind": names.get(b.kinds.get(e, 0)) or str(b.kinds.get(e) or ""), "time": round(t0, 2),
                  "gone": round(t1, 2) if t1 < math.inf else None, "position": [round(v, 2) for v in at],
                  "radius": radius, "by": None}
    loose = []
    taken: set[int] = set()
    for t, kind, ships in b.picked:
        word = names.get(kind) or str(kind)
        spot = _spot(b, t, kind, ships, where, taken)
        if spot is not None:
            taken.add(spot)
            out[spot]["by"] = [label(s) for s in ships]
        else:
            loose.append({"kind": word, "time": None, "gone": round(t, 2), "position": None, "radius": None,
                          "by": [label(s) for s in ships]})
        for s in ships:
            add("power_up", t, s, where(s, t), reason=word)
    return sorted([*out.values(), *loose], key=lambda d: d["gone"] if d["gone"] is not None else d["time"])


def score(b: Battle, sides: dict[int, str]) -> list[dict[str, Any]]:
    """The score over the battle: a line a change."""
    return [{"time": round(t, 2), **{w: now[k] for w in OWNERS for k in now if sides.get(k) == w}}
            for t, now in b.scores]


#: The properties of a ship that go on its position rows as they stood at the moment.
HELD = {"rudder": "ruddersAngle", "throttle": "enginePower", "detected": "visibilityFlags"}


def held(calls: list[Any], ships: set[int], defs: Any, creates: list[tuple[float, int, dict[str, Any]]],
         read_at: dict[int, str]) -> dict[str, dict[int, tuple[np.ndarray, np.ndarray]]]:
    """
    A ship's rudder (degrees, right positive), engine (tenths of full power, astern negative: going back or braking) and whether it was
    detected (`visibilityFlags` not 0), each with the times it changed.
    """
    props = defs.entities["Vehicle"].properties
    number = {i: n for i, (n, _t) in enumerate(props) if n in (*HELD.values(), "engineDir")}
    steps: dict[str, dict[int, list[tuple[float, float]]]] = {n: {} for n in number.values()}
    for t, e, values in creates:
        for n in steps:
            if e in ships and isinstance(values.get(n), (int, float)):
                steps[n].setdefault(e, []).append((t, float(values[n])))
    for c in calls:
        if c.type != st.PROPERTY or c.entity not in ships or c.method not in number:
            continue
        try:
            v = float(ed.Reader(c.args).read(props[c.method][1]))
        except Exception:  # noqa: BLE001 - left raw
            continue
        steps[number[c.method]].setdefault(c.entity, []).append((float(c.time), v))
        read_at[c.at] = "Vehicle." + number[c.method]
    out: dict[str, dict[int, tuple[np.ndarray, np.ndarray]]] = {}
    for col, n in HELD.items():
        for e, v in steps.get(n, {}).items():
            v.sort(key=lambda x: x[0])
            t, x = np.array([a for a, _ in v]), np.array([b for _, b in v])
            if col == "rudder":
                x = np.round(np.degrees(x), 1)
            elif col == "detected":
                x = (x != 0).astype(float)
            else:
                d = sorted(steps.get("engineDir", {}).get(e, []), key=lambda a: a[0])
                if d:
                    dt = np.array([a for a, _ in d])
                    dv = np.array([b for _, b in d])
                    t2 = np.unique(np.concatenate([t, dt]))
                    way = dv[np.clip(np.searchsorted(dt, t2, "right") - 1, 0, None)]
                    x = np.where(np.searchsorted(t, t2, "right") > 0,
                                 x[np.clip(np.searchsorted(t, t2, "right") - 1, 0, None)] * np.where(way < 0, -1, 1), np.nan)
                    t = t2
            out.setdefault(col, {})[e] = (t, x)
    return out


def fill(rows: dict[str, list], states: dict[str, dict[int, tuple[np.ndarray, np.ndarray]]]) -> None:
    """`held` onto the position rows of the ships it knows."""
    where: dict[int, list[int]] = {}
    for i, (event, e) in enumerate(zip(rows["event"], rows["entity"])):
        if event == "position" and e is not None:
            where.setdefault(e, []).append(i)
    for col, by in states.items():
        out = rows[col]
        for e, (t, x) in by.items():
            at = where.get(e)
            if not at or not len(t):
                continue
            k = np.searchsorted(t, np.array([rows["time"][i] for i in at], dtype=float), "right") - 1
            for i, j in zip(at, k.tolist()):
                if j >= 0 and math.isfinite(x[j]):
                    out[i] = float(x[j])


def repairs(health: dict[int, tuple[np.ndarray, np.ndarray]], uses: list[tuple[float, int, str, float]],
            where: Callable[[int, float], Any], add: Callable[..., None]) -> int:
    """A `heal` row a repair party: the health the ship gained while it ran."""
    n = 0
    for t, e, kind, until in uses:
        if kind != "regenCrew" or e not in health:
            continue
        ht, hv = health[e]
        up = np.diff(hv)
        got = float(up[(ht[1:] >= t) & (ht[1:] <= until + 1) & (up > 0)].sum())
        if got > 0:
            add("heal", t, e, where(e, t), value=round(got, 1), seconds=round(until - t, 2), reason=kind)
            n += 1
    return n


#: `receive_CommonCMD`: a point on the map; what a command is aimed at, when it is a ship.
PING, AT_SHIP = 0x12, 0


def commands(calls: list[Any], avatar: int | None, defs: Any, sender: Callable[[int], int | None],
             ships: set[int], label: Callable[[int], Any], where: Callable[[int, float], Any],
             add: Callable[..., None], read_at: dict[int, str]) -> int:
    """
    The quick commands: a `command` row at the sender, `value` the command's number, `other` the ship it is about,
    `toX`/`toZ` the point marked on the map.
    """
    methods = defs.entities["Avatar"].methods
    n = 0
    for c in calls:
        if c.type != st.METHOD or c.entity != avatar or c.method >= len(methods):
            continue
        m = methods[c.method]
        if m.name != "receive_CommonCMD":
            continue
        try:
            who, data = ed.Reader(c.args).args(m)
            code = data[0]
        except Exception:  # noqa: BLE001 - left raw
            continue
        e = sender(int(who))
        about: dict[str, Any] = {}
        if code == PING and len(data) == 11:
            about["toX"], about["toZ"] = struct.unpack_from("<ff", data, 3)
        elif len(data) == 13 and struct.unpack_from("<H", data, 3)[0] == AT_SHIP:
            target = struct.unpack_from("<I", data, 5)[0]
            if target in ships:
                about["other"] = label(target)
        read_at[c.at] = "Avatar.receive_CommonCMD"
        if e is None:
            continue
        add("command", c.time, e, where(e, c.time), value=code, **about)
        n += 1
    return n


def winner(b: Battle, sides: dict[int, str], reasons: dict[int, str]) -> dict[str, Any] | None:
    """Who won, as the battle itself said at its end: the document's `winner`, `winnerTeam`, `endReason`."""
    if b.result is None:
        return None
    team, reason = b.result
    if team == NOBODY:
        return {"winner": "draw", "winnerTeam": None, "endReason": reasons.get(reason, "other")}
    if team not in sides:
        return None
    return {"winner": sides[team], "winnerTeam": team, "endReason": reasons.get(reason, "other")}
