"""
Aircraft and torpedoes as units of their own: each with an id, an owner and a track, so they can be drawn as
figures that move, not only as events.

- **Aircraft**: a squadron is a unit (`plane:<id>`, the game's squadron id, whose low 32 bits are the ship it
  belongs to). Its track: where it appears (`receive_addSquadron`), then the waypoints the server sends
  (`receive_updateSquadron`, `receive_resetWaypoints`: each a place and the milliseconds until the squadron is
  there; a waypoint is kept until the next call replaces it), in 3D. A squadron this client does not get in 3D is
  on the minimap only (`receive_addMinimapSquadron`, `receive_updateMinimapSquadron`): x and z, no height (`how`
  minimap, `y` 0). Planes shot down (`receive_planeDeath`: which planes, the ship that shot them), and its end
  (`receive_removeSquadron`, or off the minimap).
- **Torpedoes**: each torpedo is a unit (`torpedo:<owner>:<number>`), launched with a place, direction and speed
  (`receiveTorpedoes`), turning where the game says (`receiveTorpedoDirection`: place and new heading - acoustic
  homing), put right now and then (`receiveTorpedoSynchronization`: place), and ending where the server says it
  ended (`receiveShotKills`: a ship, the water at the end of its run, ...) or, where it says nothing, where its
  run (the game's `maxDist`) ends.
- **Bombs, rockets, skip bombs, depth charges**: each drop a row (`drop`): where it falls, from which squadron or
  ship, how long it falls; where they ended is in the impacts (their numbers are the shells' numbers).
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Callable

from . import named as nm
from . import params as pm
from . import stream as st

#: The game's plane species as general words.
PLANE_KINDS = {"Fighter": "fighter", "Dive": "dive_bomber", "Bomber": "torpedo_bomber", "Skip": "skip_bomber",
               "Scout": "scout", "Airship": "airship", "Smoke": "smoke_plane", "Auxiliary": "auxiliary"}
#: How a torpedo's run ended, by the game's hit type (30 test replays: 0 is only ever a torpedo's end of run).
TORPEDO_ENDS = {0: "ran_out", 64: "water", 72: "land"}
#: A minimap sample this close to a 3D one is left out (the 3D one is better).
NEAR = 1.5


def owner_of(squadron: int) -> int:
    return squadron & 0xFFFFFFFF


def aircraft(n: nm.Named, planes: dict[int, pm.Plane], emit: Callable[..., None]) -> dict[str, int]:
    """Every squadron's rows: `unit_start`, `unit` (the track), `plane_lost`, `unit_end`. Returns counts."""
    by: dict[int, list[tuple[float, str, Any]]] = defaultdict(list)
    for t, what, sq, data in n.squadrons:
        by[sq].append((t, what, data))
    counts: dict[str, int] = defaultdict(int)
    for sq, evs in by.items():
        evs.sort(key=lambda e: e[0])
        params = next((d["params"] for _, w, d in evs if w in ("add", "minimap") and d and "params" in d), None)
        plane = planes.get(params) if params is not None else None
        planes_now = next((d["planes"] for _, w, d in evs if w == "add"), None)
        base = dict(unit=f"plane:{sq}", unitKind="aircraft", vehicle=plane.name if plane else str(params or ""),
                    unitType=PLANE_KINDS.get(plane.kind, plane.kind.lower()) if plane else "aircraft",
                    params=params)
        owner = owner_of(sq)
        samples: list[tuple[float, tuple[float, float, float], float | None, str]] = []
        calls = [(t, w, d) for t, w, d in evs if w in ("add", "path")]
        for k, (t, w, d) in enumerate(calls):
            if w == "add":
                samples.append((t, d["pos"], d["yaw"], "flight"))
                continue
            nxt = calls[k + 1][0] if k + 1 < len(calls) else math.inf
            ways = [p for p in d if p[0] < nxt] or d[:1]
            samples.extend((wt, pos, yaw, "flight") for wt, pos, yaw in ways)
        flown = sorted(s[0] for s in samples)
        for t, w, d in evs:
            if w == "minimap" and d:
                near = [f for f in flown if abs(f - t) <= NEAR]
                if not near:
                    samples.append((t, (d["xz"][0], 0.0, d["xz"][1]), None, "minimap"))
        samples.sort(key=lambda s: s[0])
        if not samples:
            continue
        lost = 0
        t0, p0, y0, h0 = samples[0]
        emit("unit_start", t0, owner, p0, how=h0, value=planes_now, **_dir(y0), **base)
        counts["squadrons"] += 1
        for t, p, yaw, how in samples:
            emit("unit", t, owner, p, how=how, **_dir(yaw), **base)
            counts["samples"] += 1
            counts[f"samples_{how}"] += 1
        last = samples[-1]
        for t, w, d in evs:
            if w == "death":
                lost += d["planes"]
                emit("plane_lost", t, owner, _at(samples, t), value=d["planes"], killer=d["killer"], **base)
                counts["planesLost"] += d["planes"]
        end = next((t for t, w, _ in evs if w == "remove"), None)
        if end is None:
            end = next((t for t, w, _ in reversed(evs) if w == "minimapRemove"), last[0])
        reason = "shot_down" if planes_now and lost >= planes_now else "removed"
        emit("unit_end", end, owner, _at(samples, end), reason=reason, value=lost, **base)
    return dict(counts)


def _dir(yaw: float | None) -> dict[str, float]:
    return {} if yaw is None else {"dirX": math.sin(yaw), "dirY": 0.0, "dirZ": math.cos(yaw)}


def _at(samples: list[tuple[float, tuple[float, float, float], Any, str]], t: float) -> tuple[float, float, float]:
    """The track's place at or before `t` (its first place before it starts)."""
    best = samples[0][1]
    for s in samples:
        if s[0] > t:
            break
        best = s[1]
    return best


def torpedoes(dec: st.Decoded, n: nm.Named, reach: Callable[[int], float | None], emit: Callable[..., None],
              about: Callable[[int, int], dict[str, Any]]) -> dict[str, int]:
    """
    Every torpedo's rows: `unit_start` (launch: place, direction, `value` speed in world units a second), `unit` at
    each turn or correction, `unit_end` (where and why it ended). `reach(params)` its run in world units; `about`
    its weapon and ammunition (owner, params).
    """
    ends: dict[tuple[int, int], tuple[float, tuple[float, float, float], int]] = {}
    for e in dec.ended:
        for k, p in enumerate(e.points):
            sid = e.shots[k] if k < len(e.shots) else None
            if sid is not None:
                ends.setdefault((e.owner, sid), (e.time, p, e.hit_type))
    turns: dict[tuple[int, int], list[tuple[float, tuple[float, float, float], float | None]]] = defaultdict(list)
    for t, owner, sid, pos, yaw in n.torpedo_turns:
        turns[(owner, sid)].append((t, pos, yaw))
    counts: dict[str, int] = defaultdict(int)
    for sv in dec.salvoes:
        if sv.kind != "torpedo":
            continue
        for sh in sv.items:
            if sh.shot_id is None or not sh.speed:
                continue
            key = (sv.owner, sh.shot_id)
            base = dict(unit=f"torpedo:{sv.owner}:{sh.shot_id}", unitKind="torpedo", params=sv.params,
                        **about(sv.owner, sv.params))
            emit("unit_start", sv.time, sv.owner, sh.pos, how="launch", value=sh.speed, dirX=sh.dir[0],
                 dirY=sh.dir[1], dirZ=sh.dir[2], **base)
            counts["torpedoes"] += 1
            t0, p0, d0 = sv.time, sh.pos, sh.dir
            run = 0.0
            end = ends.get(key)
            for t, pos, yaw in sorted(turns.get(key, ()), key=lambda x: x[0]):
                if t < t0 or (end is not None and t > end[0]):
                    continue
                run += math.dist((p0[0], p0[2]), (pos[0], pos[2]))
                d = (math.sin(yaw), 0.0, math.cos(yaw)) if yaw is not None else d0
                emit("unit", t, sv.owner, pos, how="turn" if yaw is not None else "sync", value=sh.speed,
                     dirX=d[0], dirY=d[1], dirZ=d[2], **base)
                counts["turns" if yaw is not None else "syncs"] += 1
                t0, p0, d0 = t, pos, d
            if end is not None:
                t, p, hit = end
                reason = TORPEDO_ENDS.get(hit, "hit")
                emit("unit_end", t, sv.owner, p, how="server", reason=reason, value=sh.speed, reasonGame=str(hit),
                     dirX=d0[0], dirY=d0[1], dirZ=d0[2], **base)
                counts[f"end_{reason}"] += 1
                continue
            r = reach(sv.params)
            if r is None:
                counts["end_unknown"] += 1
                continue
            left = max(0.0, r - run)
            t = t0 + left / sh.speed
            p = (p0[0] + d0[0] * left, p0[1], p0[2] + d0[2] * left)
            emit("unit_end", t, sv.owner, p, how="reach", reason="ran_out", value=sh.speed, dirX=d0[0], dirY=d0[1],
                 dirZ=d0[2], **base)
            counts["end_reach"] += 1
    return dict(counts)


def drops(n: nm.Named, emit: Callable[..., None], about: Callable[[int, int], dict[str, Any]]) -> int:
    """Each bomb, rocket, skip bomb and depth charge: a `drop` row where it falls, `seconds` its fall."""
    k = 0
    for t, owner, params, kind, items, fall in n.drops:
        for sid, p in items:
            emit("drop", t, owner, p, shotId=sid, params=params, seconds=fall or None, reason=kind,
                 **{**about(owner, params), "weapon": "aircraft" if kind != "depth_charge" else "depth_charge"})
            k += 1
    return k
