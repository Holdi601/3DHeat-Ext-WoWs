"""
Near misses of main-battery shells: for every shell of a volley and every enemy ship of the shooter it narrowly
missed (its target and bystanders), one `nearmiss` row (the schema all 3DHeat converters share, docs/aim.md).

- A shell's path near its end is a straight line coming down at the volley's fall angle (`aiming.fall`) along the
  line of fire through the shell's recorded target point (`tarPos`), ending on the ship it struck or where it meets
  the water. `missCalc` 0 where the replay holds the shell's end (`impact` with the shell's number), 1 where it
  does not (the end is carried down from the target point) or the shell was stopped before (`cover`).
- A ship is the box the aim analysis fitted to the game's own hit counts (`aiming.Box`: hulls taper, so 0.8 of the
  length and 0.6 of the beam, the height by the fall), where it was when the shell ended, turned by its heading.
- `short`: the shell came down before the ship and the path, carried on under the water, would have come closer:
  `missDistance` is the distance on the water from the hull's outline to the splash, `missPassUp` how far over (+)
  or under (-) the hull's middle the path would have passed. Otherwise the gap between the path and the hull at its
  closest: `over` where it passed above the hull more than off its side, else `beside`.
- `cover`: the shell stopped in its flight before it came by (an island; its recorded end lies off the path's last
  stretch): `missDistance` is the gap its path would have had (0: it would have hit), the impact where it stopped.
- A recorded end off any ship on the path's last stretch is the splash reported a tick early (`SPLASH_BACK`): the
  path ends where it meets the water.
- No row for the ship the shell struck, for a path that runs through a hull without a hit (counted), for friendly
  fire, for sunk ships, or beyond `FAR_M`.

Distances in the rows are metres; places are the data's world units (`aiming.UNIT_METRES` each).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from .aiming import BOX_BEAM, BOX_LENGTH, OFF_SHIP, REACH, SHIP_METRES, UNIT_METRES, Plane, Ship, ShellIn, box_height

#: "Near" by the game's meaning: 30 m from the hull (a shell that close is a shell the ship's captain sees land
#: alongside); rows are written out to `FAR_M`.
NEAR_M, FAR_M = 30.0, 150.0
#: The smallest gap the rows can honestly claim, metres (selfCheck.aim.nearAccuracy, docs/aim.md): the 90th
#: percentile of how far recorded hits lie off the struck ship's box (in 3D) over 30 local replays (13.7 m; on the
#: water 11.7 m).
NEAR_ACCURACY_M = 14.0


#: A recorded end off any ship on the last stretch of the path (within this many world units before where the path
#: meets the water, and this close to it sideways and in height) is the shell's splash, reported a server tick early:
#: over 30 replays such ends lie 5 units (median) before the water point. Ends elsewhere stopped the shell in its
#: flight (an island, mostly; hit type 64): the shell never reached the water point.
SPLASH_BACK, SPLASH_OFF = 40.0, (2.0, 1.0)


@dataclass
class End:
    """
    Where a shell's path ends (world units) and when: on the ship it struck, or where it meets the water. `stop`:
    where the shell really stopped before that (land), and how far back along the path (`stop_back`).
    """

    x: float
    y: float
    z: float
    time: float
    recorded: bool
    on_ship: bool
    struck: int | None
    stop: tuple[float, float, float] | None = None
    stop_back: float = 0.0


def shell_end(s: ShellIn, plane: Plane, tan_fall: float, ended: tuple | None, t_arrive: float) -> End:
    """The shell's end (see `End`) from the replay's (`ended`: time, hit type, ship, place) and its target point."""
    t = max(tan_fall, 0.02)
    along, side = plane.split(s.to[0], s.to[2])
    along += s.to[1] / t
    x, z = plane.world(along, side)
    if ended is None or len(ended) < 4 or ended[3] is None:
        return End(x, 0.0, z, t_arrive, False, False, None)
    p = ended[3]
    if ended[1] not in OFF_SHIP:
        return End(float(p[0]), float(p[1]), float(p[2]), float(ended[0]), True, True, ended[2])
    a_p, s_p = plane.split(p[0], p[2])
    back = along - a_p
    if 0.0 <= back <= SPLASH_BACK and abs(s_p - side) <= SPLASH_OFF[0] and abs(p[1] - back * t) <= SPLASH_OFF[1]:
        return End(x, 0.0, z, float(ended[0]), True, False, None)
    return End(x, 0.0, z, float(ended[0]), False, False, None, (float(p[0]), float(p[1]), float(p[2])), max(back, 0.0))


@dataclass
class Hull:
    """A ship's hull above the water, world units: centre, heading, half-length, half-beam, height."""

    x: float
    z: float
    yaw: float
    hl: float
    hb: float
    h: float

    @classmethod
    def of(cls, ship: Ship, at: tuple[float, float, float], fall: float) -> Hull:
        """The ship as the shells see it: the box the aim analysis fitted to the game's hit counts (`aiming.Box`)."""
        return cls(at[0], at[1], at[2], ship.length / SHIP_METRES * BOX_LENGTH / 2,
                   ship.beam / SHIP_METRES * BOX_BEAM / 2,
                   max(ship.height - ship.draft, 1.0) / SHIP_METRES * box_height(ship.length, fall))

    def local(self, x: float, y: float, z: float) -> tuple[float, float, float]:
        """A world point in the ship's frame: (ahead, up, right) from the hull's middle at the waterline."""
        s, c = math.sin(self.yaw), math.cos(self.yaw)
        rx, rz = x - self.x, z - self.z
        return rx * s + rz * c, y, rx * c - rz * s

    def gap(self, x: float, y: float, z: float) -> float:
        f, u, r = self.local(x, y, z)
        dx = max(abs(f) - self.hl, 0.0)
        dy = max(-u, u - self.h, 0.0)
        dz = max(abs(r) - self.hb, 0.0)
        return math.sqrt(dx * dx + dy * dy + dz * dz)

    def ground_gap(self, x: float, z: float) -> float:
        f, _u, r = self.local(x, 0.0, z)
        return math.hypot(max(abs(f) - self.hl, 0.0), max(abs(r) - self.hb, 0.0))


def _closest(g: Callable[[float], float], a: float, b: float, steps: int = 48) -> tuple[float, float]:
    """The minimum of a convex function on [a, b] (a point's distance to a box along a line), and where."""
    for _ in range(steps):
        m1, m2 = a + (b - a) / 3, b - (b - a) / 3
        if g(m1) <= g(m2):
            b = m2
        else:
            a = m1
    s = (a + b) / 2
    return s, g(s)


def near_miss(e: End, f: tuple[float, float], tan_fall: float, hull: Hull, back: float) -> dict[str, Any] | None:
    """
    How the shell ending at `e` missed `hull` (see `_pass`); a shell the map stopped before it came by (`e.stop`) is
    `cover`, with the gap its path would have had (0: it would have hit).
    """
    r = _pass(e, f, tan_fall, hull, back)
    if e.stop is None or r is None:
        return r
    # The closest approach lay past where the shell stopped (nearer the water than the stop): it never came by.
    if r["missKind"] in ("short", "through") or r["s"] < e.stop_back:
        r["missKind"] = "cover"
        r.pop("missPassUp", None)
    r.pop("s", None)
    return r


def _pass(e: End, f: tuple[float, float], tan_fall: float, hull: Hull, back: float) -> dict[str, Any] | None:
    """
    How the shell ending at `e`, flying along `f` (level, unit) and coming down at `tan_fall`, missed `hull`: the
    row's miss columns, or None where it did not pass within `FAR_M` (or ran through the hull). `back`: how far
    back along its path (world units) the shell came from.
    """
    t = max(tan_fall, 0.02)
    far = FAR_M / UNIT_METRES

    def at(s: float) -> tuple[float, float, float]:
        return e.x - s * f[0], e.y + s * t, e.z - s * f[1]

    def g(s: float) -> float:
        return hull.gap(*at(s))

    # Where the path is higher than the hull plus the far limit, nothing nearer is to be found.
    top = min(back, (hull.h + far + abs(e.y)) / t)
    # Cheap test first: the ship's middle against the path's line on the water.
    span = math.hypot(hull.hl, hull.hb) + far
    dx, dz = hull.x - e.x, hull.z - e.z
    along = -(dx * f[0] + dz * f[1])  # how far back along the path the ship's middle lies
    side = abs(dx * f[1] - dz * f[0])
    if side > span or along > top + span or along < -span:
        return None
    s0, d0 = _closest(g, 0.0, max(top, 1e-6))
    # Carried on along the line of fire (a splash before the ship): would it have come closer on the water?
    ahead = max(-along + span, 0.0)
    here = hull.ground_gap(e.x, e.z)
    _s1, d1 = _closest(lambda s: hull.ground_gap(*at(s)[::2]), -ahead, 0.0) if ahead > 0 else (0.0, here)
    m = UNIT_METRES
    if s0 < 1e-3 and d1 < here - 1e-6 and not e.on_ship:
        dist = here * m
        if dist <= 1e-6 or dist > FAR_M:
            return None
        fwd, up, right = hull.local(e.x, e.y, e.z)
        # The path carried on to the ship's middle (along the line of fire), against the hull's middle height.
        pass_up = (e.y - max(-along, 0.0) * t - hull.h / 2) * m
        return dict(missKind="short", missDistance=dist, missRight=right * m, missUp=(up - hull.h / 2) * m,
                    missFwd=fwd * m, missPassUp=pass_up, s=0.0)
    if d0 <= 1e-6:
        q = at(s0)
        fwd, up, right = hull.local(*q)
        return dict(missKind="through", missDistance=0.0, missRight=right * m, missUp=(up - hull.h / 2) * m,
                    missFwd=fwd * m, s=s0)
    dist = d0 * m
    if dist > FAR_M:
        return None
    q = at(s0)
    fwd, up, right = hull.local(*q)
    over_up = up - hull.h
    over_side = max(abs(fwd) - hull.hl, abs(right) - hull.hb)
    kind = "over" if over_up > 0 and over_up >= over_side else "beside"
    return dict(missKind=kind, missDistance=dist, missRight=right * m, missUp=(up - hull.h / 2) * m, missFwd=fwd * m,
                s=s0)


def volley_rows(shells: Sequence[ShellIn], plane: Plane, tan_fall: float, ends: Sequence[tuple | None],
                t_arrive: float, owner: int, ships: dict[int, Ship], target: int | None,
                dead_at: dict[int, float], splash_m: float | None, tally: dict[str, int]) -> list[dict[str, Any]]:
    """The near-miss rows of one volley (see the module's note). `tally` counts what was found, for selfCheck."""
    shooter = ships.get(owner)
    out: list[dict[str, Any]] = []
    for s, ended in zip(shells, ends):
        e = shell_end(s, plane, tan_fall, ended, t_arrive)
        tally["shells"] = tally.get("shells", 0) + 1
        back = math.hypot(e.x - s.pos[0], e.z - s.pos[2])
        for k, ship in ships.items():
            if k == owner or (shooter is not None and ship.team == shooter.team) or k == e.struck:
                continue
            if dead_at.get(k, math.inf) <= e.time:
                continue
            p = ship.at(e.time)
            if p is None:
                continue
            hull = Hull.of(ship, p, math.atan(tan_fall))
            # A shell on a ship the reader could not name: the enemy whose hull reaches its end is that ship.
            if e.on_ship and e.struck is None and hull.ground_gap(e.x, e.z) <= REACH:
                continue
            r = near_miss(e, plane.f, tan_fall, hull, back)
            if r is None:
                continue
            r.pop("s", None)
            if r["missKind"] == "through":
                tally["through"] = tally.get("through", 0) + 1
                continue
            cover = r["missKind"] == "cover" and e.stop is not None
            imp = e.stop if cover else (e.x, e.y, e.z)
            r.update(victim=k, time=e.time, at=(p[0], 0.0, p[1]), fromX=s.pos[0], fromY=s.pos[1], fromZ=s.pos[2],
                     impactX=imp[0], impactY=imp[1], impactZ=imp[2], missCalc=0 if e.recorded and not cover else 1,
                     missRole="target" if k == target else "bystander",
                     missNear=min(1.0, r["missDistance"] / NEAR_M))
            if splash_m:
                r["missSplash"] = 1 if r["missDistance"] <= splash_m else 0
            tally[r["missKind"]] = tally.get(r["missKind"], 0) + 1
            tally["near"] = tally.get("near", 0) + (r["missDistance"] <= NEAR_M)
            out.append(r)
    return out


def splash_of(shell: dict | None) -> float | None:
    """An HE shell's splash radius, metres (half the game's `splashCubeSize`); None for other shells."""
    if not shell or shell.get("ammoType") != "HE":
        return None
    try:
        return float(shell["splashCubeSize"]) / 2
    except (KeyError, TypeError, ValueError):
        return None
