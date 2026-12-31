"""
Aim and dispersion of every main-battery volley: where the shooter aimed, how the shells spread around that aim,
which ship it was meant for, and whether a miss was the aim or the spread.

What the replay gives (checked on 30 replays, 75,000 shells, docs/aim.md):

- Each shell's target point (`receiveArtilleryShots` `tarPos`) is the aim point moved by that shell's dispersion,
  in an upright plane across the line of fire: along the range the shells of a volley lie within a few metres,
  sideways and up and down they spread by the game's dispersion. So the aim's **range** is known to metres for every
  shooter; its **height** is sea level (the shells' mean height is 0.006 of the ellipse); its **side** is the
  volley's centre, an estimate (`aimSideError`).
- The dispersion (`Disp`, the gun's parameters): half-width `H = (R (ideal - min) / idealDistance + min) * 30 m`
  at a range of `R` world units, half-height `V = H * coefficient`, the coefficient running from `radiusOnZero`
  at the gun to `radiusOnDelim` at `delim` of the gun's range and `radiusOnMax` at its end. A shell's offset,
  divided by those, lies inside the unit circle (99.4 % of shells); its distance from the centre is a half-normal
  of sigma `1 / sigmaCount` cut at the edge, its direction any (the data's spread matches this, not a 2-D normal).
  Under `CLOSE` world units (3 km) shells spread wider than this formula: those volleys are marked.
- The fall angle from the shell's own launch angle and speed (the server sends both) by the game's ballistics
  (`fall`): the ranges it gives agree with the shells' own within 1 % (median).

Distances here are world units; `UNIT_METRES` turns them into the metres the game's ranges and dispersion use. A ship
is placed at `SHIP_METRES` a unit, as the replay reader places hits.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

#: Metres per world unit in the game's ranges and dispersion; and on a ship's hull.
UNIT_METRES, SHIP_METRES = 30.0, 15.0
#: Closer than this (world units, 3 km) shells spread wider than the formula says.
CLOSE = 100.0
#: Shells fired within this many seconds of a volley's first, at the same range plane, are one volley.
VOLLEY_SECONDS = 2.0
#: Hit types of a shell that ended off any ship (water, land, a torpedo's run out; `events.OFF_SHIP`).
OFF_SHIP = frozenset({0, 8, 32, 34, 64, 72})
#: A shell that ended off any ship before this share of the aim's range was stopped on its way (an island, mostly).
STOPPED_SHARE = 0.8
#: A target that sank more than this many seconds before the shells came down was gone before they arrived.
SUNK_BEFORE = 1.0
#: World units beyond a ship's half-length within which a shell's end on an unnamed ship is that ship's.
REACH = 2.0
#: Monte Carlo draws per volley for the expected hits and the grouping.
DRAWS = 600
#: The target box against a ship's size from its parameters: hulls taper, the superstructure is narrower.
#: Fitted so that each shell's own path, through the box, gives as many hits as the game counted, in every band of
#: range, fall angle and ship length (70,000 shells of 30 replays, docs/aim.md): length and beam as factors, the
#: height by `box_height`.
BOX_LENGTH, BOX_BEAM = 0.8, 0.6
#: Ships shorter than this (destroyers, small cruisers) are hit more at a flat fall and less at a steep one than a
#: box of fixed height gives: their height factor falls with the angle.
SMALL_SHIP = 150.0
#: The spread as fired against the gun's own parameters: most players fit the upgrade that tightens it by 7 %, and
#: the shells' grouping over 30 replays matches 0.93 best (docs/aim.md). Used for the expected hits and the
#: grouping; the ellipse drawn stays the gun's own.
SPREAD = 0.93
#: How much the spread differs from volley to volley beyond chance (ships' upgrades and skills, turrets not yet on
#: the aim): the grouping compares a volley with volleys whose spread is SPREAD * exp(N(0, SPREAD_VARY)). With it
#: the grouping percentiles of 30 replays come out level (chi-square 9 on 10 bands, 112 without; docs/aim.md).
SPREAD_VARY = 0.2


def box_height(length_m: float, fall_angle: float) -> float:
    """The share of a ship's height above water the shells meet as a box (its length in metres, the fall angle)."""
    if length_m >= SMALL_SHIP:
        return 0.5
    return min(max(1.3 - 0.07 * math.degrees(fall_angle), 0.3), 1.3)


@dataclass
class Disp:
    """A gun's dispersion parameters (GameParams `<x>_Artillery` and its guns)."""

    ideal: float
    min: float
    ideal_distance: float
    r_zero: float
    r_delim: float
    r_max: float
    delim: float
    max_dist: float  # metres
    sigma: float

    def h(self, r: float) -> float:
        """Half-width in metres at `r` world units."""
        return (r * (self.ideal - self.min) / self.ideal_distance + self.min) * UNIT_METRES

    def v(self, r: float) -> float:
        """Half-height (upright, across the line of fire) in metres at `r` world units."""
        top = self.max_dist / UNIT_METRES
        cut = top * self.delim
        if cut > 0 and r < cut:
            c = self.r_zero + (self.r_delim - self.r_zero) * r / cut
        else:
            c = self.r_delim + (self.r_max - self.r_delim) * (r - cut) / max(top - cut, 1e-6)
        return self.h(r) * c


def disp_of(artillery: dict) -> Disp | None:
    """The dispersion of a ship's main battery from its `_Artillery` component (None without one)."""
    gun = next((g for k, g in artillery.items() if k.startswith("HP_") and isinstance(g, dict)
                and "idealRadius" in g), None)
    if gun is None or not artillery.get("sigmaCount"):
        return None
    try:
        return Disp(float(gun["idealRadius"]), float(gun["minRadius"]), float(gun["idealDistance"]),
                    float(gun["radiusOnZero"]), float(gun["radiusOnDelim"]), float(gun["radiusOnMax"]),
                    float(gun["delim"]), float(artillery["maxDist"]), float(artillery["sigmaCount"]))
    except (KeyError, TypeError, ValueError):
        return None


# ----------------------------------------------------------------------------------------------- ballistics

_G, _T0, _LAPSE, _P0, _GAS, _AIR = 9.8, 288.15, 0.0065, 101325.0, 8.31447, 0.0289644


#: The game's shells fly this many times faster than the ballistics' own clock (their flight times in 30 replays,
#: median, against the time the model takes over the same range).
TIME_SCALE = 2.95


def fall(speed: float, pitch: float, diameter: float, mass: float, drag: float,
         drop: float = 0.0) -> tuple[float, float] | None:
    """
    The angle (rad, below level) a shell falls at, and the seconds of the game's clock it takes (`TIME_SCALE`),
    when it has come down `drop` metres below its gun, launched at
    `speed` m/s and `pitch` rad: drag `0.5 cD (d/2)^2 pi / m` against air thinning with height, a square and a linear
    term (the model the game's shells are known by; its ranges match the shells' own). None if it never gets there.
    """
    if speed <= 0 or mass <= 0:
        return None
    k = 0.5 * drag * (diameter / 2) ** 2 * math.pi / mass
    lin = 100 + 1000 / 3 * diameter
    x = y = 0.0
    vx, vy = speed * math.cos(pitch), speed * math.sin(pitch)
    dt, t = 0.02, 0.0
    while t < 200.0:
        h = max(y, 0.0)
        temp = _T0 - _LAPSE * h
        rho = _P0 * (1 - _LAPSE * h / _T0) ** (_G * _AIR / (_GAS * _LAPSE)) * _AIR / (_GAS * temp)
        x += vx * dt
        y += vy * dt
        vx -= dt * k * rho * (vx * vx + lin * vx)
        vy -= dt * (_G + k * rho * (vy * abs(vy) + lin * vy))
        t += dt
        if vy < 0 and y <= -drop:
            return math.atan2(-vy, vx), t / TIME_SCALE
    return None


# ------------------------------------------------------------------------------------------ the spread model

def draw_offset(rng: random.Random, sigma: float) -> tuple[float, float]:
    """One shell's offset in ellipse units: distance a half-normal of `1/sigma` cut at 1, in any direction."""
    s = 1.0 / sigma
    while True:
        r = abs(rng.gauss(0.0, s))
        if r <= 1.0:
            break
    a = rng.uniform(0.0, 2 * math.pi)
    return r * math.cos(a), r * math.sin(a)


def grouping_percentile(h: Sequence[float], v: Sequence[float], sigma: float, rng: random.Random,
                        draws: int = DRAWS, vary: float = 0.0) -> float | None:
    """
    How tight the shells lay, against chance: the share of volleys of the same size the model spreads tighter
    (mean squared offset, the sideways offsets about their own centre as the data's are). 0.1: tighter than 90 %
    of volleys; 0.9: wider than 90 %. `vary`: the spread of each volley drawn scaled by exp(N(0, vary)).
    """
    n = len(h)
    if n < 2:
        return None

    def stat(hh: Sequence[float], vv: Sequence[float]) -> float:
        c = sum(hh) / len(hh)
        return sum((x - c) ** 2 for x in hh) + sum(y * y for y in vv)

    mine = stat(h, v)
    below = 0
    for _ in range(draws):
        k = math.exp(rng.gauss(0.0, vary)) if vary else 1.0
        hh, vv = zip(*((a * k, b * k) for a, b in (draw_offset(rng, sigma) for _ in range(n))))
        below += stat(hh, vv) < mine
    return below / draws


#: How much a volley's hits vary beyond independent shells: the hit chance worked out for a volley is itself only
#: roughly known (the aim's side is the volley's centre, the target a box at an interpolated place). As the
#: correlation of a beta-binomial it makes the luck percentiles of 18,650 volleys of 30 replays level (docs/aim.md).
LUCK_RHO = 0.4
#: Nearer than this (metres) the hits vary more, and less like independent shells, than any spread can tell apart
#: from luck: between 8 and 10 km by LUCK_RHO_MID, under 8 km luck is not judged (`luckJudged` 0). Fitted on half of
#: 30 replays' matches and checked on the other half, both ways (docs/aim.md).
LUCK_MID, LUCK_FROM = 10_000.0, 8_000.0
LUCK_RHO_MID = 0.75
#: Nearer than RANGE_BIAS_TO (metres) shells hit more often than their recorded target points say: the hit chance
#: is raised by up to RANGE_BIAS (at 1.5 km), falling to nothing at RANGE_BIAS_TO. Under 3 km the recorded points are
#: not where the shells go (the spread there is also wider than the formula); the measured excess, fitted on half of
#: the matches, holds on the other half within 3 % from 3 km out.
RANGE_BIAS, RANGE_BIAS_TO = 0.3, 10_000.0


def range_bias(distance_m: float) -> float:
    """The factor on a shell's hit chance at this aim distance (1 from RANGE_BIAS_TO out)."""
    return 1.0 + RANGE_BIAS * min(max((RANGE_BIAS_TO - distance_m) / (RANGE_BIAS_TO - 1_500.0), 0.0), 1.0)


def luck_rho(distance_m: float) -> float:
    """How much a volley's hits vary beyond independent shells, by aim distance (luck judged from LUCK_FROM)."""
    return LUCK_RHO if distance_m >= LUCK_MID else LUCK_RHO_MID


def luck_of(k: int, n: int, p: float, rho: float = LUCK_RHO) -> tuple[float, float]:
    """(P(X < k), P(X = k)) for X ~ BetaBinomial(n, mean p, correlation rho): where `k` hits sit among chance."""
    p = min(max(p, 1e-6), 1 - 1e-6)
    a, b = p * (1 - rho) / rho, (1 - p) * (1 - rho) / rho

    def pmf(i: int) -> float:
        return math.exp(math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
                        + math.lgamma(i + a) + math.lgamma(n - i + b) - math.lgamma(n + a + b)
                        - math.lgamma(a) - math.lgamma(b) + math.lgamma(a + b))

    if k > n:
        return 1.0, 0.0
    return sum(pmf(i) for i in range(max(k, 0))), pmf(k)


def binomial_midp(k: int, n: int, p: float) -> float:
    """P(X < k) + P(X = k) / 2 for X ~ Binomial(n, p): where `k` hits sit among chance outcomes."""
    p = min(max(p, 0.0), 1.0)
    pmf = [math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(n + 1)]
    return sum(pmf[:k]) + pmf[k] / 2 if 0 <= k <= n else (1.0 if k > n else 0.0)


# ------------------------------------------------------------------------------------------------ the target

@dataclass
class Box:
    """A ship as the shells see it: centre on the water (world), heading, and its size in world units."""

    x: float
    z: float
    yaw: float
    length: float
    beam: float
    height: float
    draft: float


def line_hits_box(p: tuple[float, float, float], d: tuple[float, float, float], box: Box, reach: float) -> bool:
    """Whether the segment from `p` along `d` (any length) for `reach` world units passes through `box`."""
    s, c = math.sin(box.yaw), math.cos(box.yaw)
    rx, rz = p[0] - box.x, p[2] - box.z
    # the ship's frame: f forward, r right, y up
    o = (rx * s + rz * c, p[1], rx * c - rz * s)
    v = (d[0] * s + d[2] * c, d[1], d[0] * c - d[2] * s)
    lo = (-box.length / 2, -box.draft, -box.beam / 2)
    hi = (box.length / 2, box.height, box.beam / 2)
    t0, t1 = 0.0, reach
    for i in range(3):
        if abs(v[i]) < 1e-12:
            if o[i] < lo[i] or o[i] > hi[i]:
                return False
            continue
        a, b = (lo[i] - o[i]) / v[i], (hi[i] - o[i]) / v[i]
        if a > b:
            a, b = b, a
        t0, t1 = max(t0, a), min(t1, b)
        if t0 > t1:
            return False
    return True


@dataclass
class Plane:
    """The volley's frame: from the guns `o` forward `f` (level, unit) and right `r`; the aim plane at range `R`."""

    o: tuple[float, float]
    f: tuple[float, float]
    r: tuple[float, float]
    R: float

    def split(self, x: float, z: float) -> tuple[float, float]:
        """A point as (along the line of fire from the guns, to its right)."""
        dx, dz = x - self.o[0], z - self.o[1]
        return dx * self.f[0] + dz * self.f[1], dx * self.r[0] + dz * self.r[1]

    def world(self, along: float, side: float) -> tuple[float, float]:
        return (self.o[0] + along * self.f[0] + side * self.r[0], self.o[1] + along * self.f[1] + side * self.r[1])


def shell_hits(plane: Plane, side: float, height: float, tan_fall: float, box: Box) -> bool:
    """Whether a shell through the aim plane at (`side`, `height`) world units, coming down at `tan_fall`, hits `box`."""
    # Come in from well before the plane, along the line of fire, descending; go on past it.
    back = max(box.length, 4 * box.height / max(tan_fall, 0.05), 10.0)
    ax, az = plane.world(plane.R - back, side)
    n = math.sqrt(1 + tan_fall * tan_fall)
    d = (plane.f[0] / n, -tan_fall / n, plane.f[1] / n)
    return line_hits_box((ax, height + back * tan_fall, az), d, box, 2 * back * n)


def hit_chance(plane: Plane, aim_side: float, H: float, V: float, sigma: float, tan_fall: float, box: Box,
               rng: random.Random, draws: int = DRAWS, shells: int = 1) -> float:
    """
    The share of shells aimed at (`aim_side`, sea level) on `plane` that hit `box` (H, V: world units). With
    `shells` > 1 they are drawn as whole volleys of that many whose sideways offsets are centred on `aim_side`, as
    the aim's side is found (the volley's centre): the shells lie closer to it than to the true aim, by
    sqrt((n - 1) / n) sideways, and drawn singly the hits came out 12 % low over 30 replays.
    """
    n = max(int(shells), 1)
    rounds = max(draws // n, 1)
    hit = 0
    for _ in range(rounds):
        offs = [draw_offset(rng, sigma) for _ in range(n)]
        mid = sum(a for a, _ in offs) / n if n > 1 else 0.0
        for a, b in offs:
            hit += shell_hits(plane, aim_side + (a - mid) * H, b * V, tan_fall, box)
    return hit / (rounds * n)


# ------------------------------------------------------------------------------------------------- volleys

@dataclass
class ShellIn:
    time: float
    salvo: int
    shot_id: int | None
    pos: tuple[float, float, float]
    to: tuple[float, float, float]
    speed: float
    pitch: float
    #: (place of its salvo in the list given to `volleys`, index in the salvo): the shell's row. The game may send
    #: two shoot calls with one salvo number at one time, so number and time alone do not name a shell.
    key: tuple[int, int] | None = None


@dataclass
class Volley:
    owner: int
    params: int
    shells: list[ShellIn] = field(default_factory=list)

    @property
    def time(self) -> float:
        return self.shells[0].time


def volleys(salvoes: Sequence[Any], weapon_of: Callable[[int, int], str | None]) -> list[Volley]:
    """
    The main-battery shells (with a target point) as volleys: one shooter, one shell type, fired within
    `VOLLEY_SECONDS` of the first, their target points on one range plane (within 2 % or 3 units).
    """
    out: list[Volley] = []
    open_: dict[tuple[int, int], Volley] = {}
    for j, sv in sorted(enumerate(salvoes), key=lambda p: p[1].time):
        if sv.kind != "shell" or weapon_of(sv.owner, sv.params) != "main_gun":
            continue
        ins = [ShellIn(sv.time, sv.salvo, sh.shot_id, sh.pos, sh.to, sh.speed, math.asin(max(-1.0, min(1.0, sh.dir[1]))),
                       (j, k))
               for k, sh in enumerate(sv.items) if sh.to is not None]
        if not ins:
            continue
        key = (sv.owner, sv.params)
        cur = open_.get(key)
        if cur is not None:
            r0 = _range(cur.shells)
            r1 = _range(ins)
            if sv.time - cur.time > VOLLEY_SECONDS or abs(r1 - r0) > max(3.0, 0.02 * r0):
                cur = None
        if cur is None:
            cur = Volley(sv.owner, sv.params)
            open_[key] = cur
            out.append(cur)
        cur.shells.extend(ins)
    return out


def _range(shells: Sequence[ShellIn]) -> float:
    ox = sum(s.pos[0] for s in shells) / len(shells)
    oz = sum(s.pos[2] for s in shells) / len(shells)
    cx = sum(s.to[0] for s in shells) / len(shells)
    cz = sum(s.to[2] for s in shells) / len(shells)
    return math.hypot(cx - ox, cz - oz)


def plane_of(shells: Sequence[ShellIn]) -> Plane | None:
    n = len(shells)
    ox = sum(s.pos[0] for s in shells) / n
    oz = sum(s.pos[2] for s in shells) / n
    cx = sum(s.to[0] for s in shells) / n
    cz = sum(s.to[2] for s in shells) / n
    R = math.hypot(cx - ox, cz - oz)
    if R < 1.0:
        return None
    f = ((cx - ox) / R, (cz - oz) / R)
    return Plane((ox, oz), f, (f[1], -f[0]), R)


@dataclass
class Ship:
    """What the analysis needs of a ship: its team, size (metres) and where it was."""

    team: str
    length: float
    beam: float
    height: float
    draft: float
    #: (x, z, yaw) at a time, interpolated; None where unknown.
    at: Callable[[float], tuple[float, float, float] | None]


def _speed_heading(ship: Ship, t: float) -> tuple[float, float, float, float] | None:
    """(vx, vz, speed, heading of travel) per second at `t`, from a second either side."""
    a, b = ship.at(t - 1.0), ship.at(t + 1.0)
    if a is None or b is None:
        return None
    vx, vz = (b[0] - a[0]) / 2.0, (b[1] - a[1]) / 2.0
    return vx, vz, math.hypot(vx, vz), math.atan2(vx, vz)


def _wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


def analyse(v: Volley, disp: Disp, shell: dict | None, ships: dict[int, Ship],
            ended: dict[tuple[int, int], tuple[float, int, int | None]], rng: random.Random,
            dead_at: dict[int, float] | None = None) -> dict[str, Any] | None:
    """
    One volley's aim, spread and outcome, as the `salvo` row's columns. `ended` maps (shooter, shot number) to
    (time, hit type, ship struck or None, place or None); `ships` every ship by entity; `shell` the shell's
    parameters; `dead_at` when each sunk ship sank. `hitShots` (popped by the reader): the shot numbers that struck
    the target. A ship sunk before the guns fired is no target; one sunk while the shells flew, none hitting, gives
    `reason` `sunk`: the miss says nothing of the aim.
    """
    dead_at = dead_at or {}
    sh = v.shells
    plane = plane_of(sh)
    if plane is None:
        return None
    n = len(sh)
    R = plane.R
    H, V = disp.h(R) / UNIT_METRES, disp.v(R) / UNIT_METRES
    sides = [plane.split(s.to[0], s.to[2])[1] for s in sh]
    aim_side = sum(sides) / n
    hn = [(x - aim_side) / H for x in sides]
    vn = [s.to[1] / V for s in sh]
    ax, az = plane.world(R, aim_side)
    pitch = sorted(s.pitch for s in sh)[n // 2]
    speed = sorted(s.speed for s in sh)[n // 2]
    gun_y = sum(s.pos[1] for s in sh) / n
    ang = flight = None
    if shell:
        try:
            ang, flight = fall(speed, pitch, float(shell["bulletDiametr"]), float(shell["bulletMass"]),
                       float(shell["bulletAirDrag"]), gun_y * UNIT_METRES) or (None, None)
        except (KeyError, TypeError, ValueError):
            ang = flight = None
    if ang is None:
        ang = max(pitch, 0.02) * 1.6  # roughly: shells fall steeper than they rise
    tan_fall = math.tan(ang)
    ends = [ended.get((v.owner, s.shot_id)) if s.shot_id is not None else None for s in sh]
    ends = [e if e is not None and v.time <= e[0] <= v.time + 120 else None for e in ends]
    # A shell that ended on a ship the reader could not name (a big ship struck far from its middle, or a ship
    # whose last position was a few seconds old): the enemy whose hull reaches that place then.
    struck: list[int | None] = []
    for e in ends:
        if e is None or e[1] in OFF_SHIP:
            struck.append(None)
            continue
        if e[2] is not None or len(e) < 4 or e[3] is None:
            struck.append(e[2])
            continue
        best_d, best_e = math.inf, None
        for k, s_ in ships.items():
            if k == v.owner or (k in ships and ships.get(v.owner) is not None and s_.team == ships[v.owner].team):
                continue
            q = s_.at(e[0])
            if q is None:
                continue
            d = math.hypot(q[0] - e[3][0], q[1] - e[3][2]) - s_.length / SHIP_METRES / 2
            if d < best_d:
                best_d, best_e = d, k
        struck.append(best_e if best_d <= REACH else None)
    # Shells stopped on their way (an island) did not fly the range: their ends say nothing of the flight time.
    stopped = [e is not None and e[1] in OFF_SHIP and len(e) >= 4 and e[3] is not None
               and plane.split(e[3][0], e[3][2])[0] < STOPPED_SHARE * R for e in ends]
    times = sorted(e[0] for e, st_ in zip(ends, stopped) if e is not None and not st_)
    arrive = times[len(times) // 2] if times else None
    row: dict[str, Any] = dict(
        x=ax, y=0.0, z=az, dirX=plane.f[0], dirY=0.0, dirZ=plane.f[1], shells=n, aimDistance=R * UNIT_METRES,
        dispH=disp.h(R), dispV=disp.v(R), sigma=disp.sigma, fall=ang, unitMetres=UNIT_METRES,
        ellipseSide=H, ellipseAlong=V / max(tan_fall, 0.02), aimSideError=0.31 * disp.h(R) / math.sqrt(n),
        closeRange=1 if R < CLOSE else 0, seconds=(arrive - v.time) if arrive is not None else flight,
        shellSide=hn, shellUp=vn, endsSeen=sum(1 for e in ends if e is not None), stopped=sum(stopped))
    shooter = ships.get(v.owner)
    hit_ships = [k for k in struck if k is not None]
    # Which ship it was meant for: the one the shells hit most, else the enemy nearest the aim on the water
    # (sideways against the ellipse's half-width plus half a ship, along the range against its length there).
    t_arr = arrive if arrive is not None else v.time + (flight if flight else R * UNIT_METRES / max(speed, 1.0) / 2.0)
    cands: list[tuple[float, int, tuple[float, float, float]]] = []
    for e, s in ships.items():
        if e == v.owner or (shooter is not None and s.team == shooter.team) or dead_at.get(e, math.inf) < v.time:
            continue
        p = s.at(t_arr)
        if p is None:
            continue
        along, side = plane.split(p[0], p[1])
        half = s.length / SHIP_METRES / 2
        d = math.hypot((side - aim_side) / (H + half), (along - R) / (row["ellipseAlong"] + half))
        cands.append((d, e, p))
    cands.sort()
    # By the aim alone, so the hits counted are not what chose the target (hits chosen would count only volleys
    # that hit and lift the hits above the expected); by the hits only where no enemy is near the aim.
    target = how = None
    if cands and cands[0][0] < 3.0:
        target, how = cands[0][1], "nearest"
    elif hit_ships:
        best = max(set(hit_ships), key=hit_ships.count)
        if best in ships and (shooter is None or ships[best].team != shooter.team) and ships[best].at(t_arr):
            target, how = best, "hit"
    near = [c for c in cands if c[1] != target and c[0] < 3.0]
    if target is not None and near:
        mine = next((c[0] for c in cands if c[1] == target), None)
        if mine is not None and near[0][0] < 1.5 * max(mine, 0.2):
            row["alsoNear"] = near[0][1]
            how = how + "+ambiguous" if how else "ambiguous"
    row["targetHow"] = how or "none"
    row["hitsOther"] = sum(1 for e in hit_ships if e != target)
    if target is None:
        return row
    tg = ships[target]
    p = tg.at(t_arr)
    if p is None:
        return row
    along, side = plane.split(p[0], p[1])
    row.update(target=target, toX=p[0], toY=0.0, toZ=p[1], targetYaw=p[2], targetLength=tg.length / SHIP_METRES,
               aimSide=aim_side - side, aimRange=R - along)
    # What the shooter could know: the target's course and speed when the guns fired, carried to the arrival.
    p0, mv0 = tg.at(v.time), _speed_heading(tg, v.time)
    if p0 is not None and mv0 is not None:
        ex, ez = p0[0] + mv0[0] * (t_arr - v.time), p0[1] + mv0[1] * (t_arr - v.time)
        e_along, e_side = plane.split(ex, ez)
        row.update(leadX=ex, leadZ=ez, leadSide=aim_side - e_side, leadRange=R - e_along,
                   turnSide=side - e_side, turnRange=along - e_along,
                   targetSideSpeed=mv0[0] * plane.r[0] + mv0[1] * plane.r[1])
        mv1 = _speed_heading(tg, t_arr)
        if mv1 is not None:
            turned = abs(_wrap(mv1[3] - mv0[3])) if min(mv0[2], mv1[2]) > 0.05 else 0.0
            sped = abs(mv1[2] - mv0[2]) / max(mv0[2], mv1[2], 0.05)
            row["targetTurned"] = 1 if turned > math.radians(10) or sped > 0.15 else 0
            row["turnDegrees"] = math.degrees(turned)
            row["speedChange"] = sped
    box = Box(p[0], p[1], p[2], tg.length / SHIP_METRES * BOX_LENGTH, tg.beam / SHIP_METRES * BOX_BEAM,
              max(tg.height - tg.draft, 1.0) / SHIP_METRES * box_height(tg.length, ang), tg.draft / SHIP_METRES)
    row.update(targetHeight=box.height, targetBeam=box.beam)
    # As aimed; and aimed at the target's middle on the water (its range, its side), with the same spread.
    bias = range_bias(R * UNIT_METRES)
    p_aim_true = min(hit_chance(plane, aim_side, H * SPREAD, V * SPREAD, disp.sigma, tan_fall, box, rng,
                                shells=n) * bias, 1.0)
    p_best = min(hit_chance(Plane(plane.o, plane.f, plane.r, along), side, H * SPREAD, V * SPREAD, disp.sigma,
                            tan_fall, box, rng, shells=n) * bias, 1.0)
    row.update(hitsExpected=n * p_aim_true, hitsBest=n * max(p_best, p_aim_true),
               spreadP=grouping_percentile([x / SPREAD for x in hn], [y / SPREAD for y in vn], disp.sigma, rng,
                                          vary=SPREAD_VARY))
    # The server tells a client of every hit on a ship, near or far, and of misses only near it: a volley none of
    # whose ends reached the replay missed (`endsSeen` 0). Leaving those out as unknown kept only the volleys that
    # hit, far away, and the hits stood 13 % over the expected (30 replays; with them, 3.6 %).
    mine = [s.shot_id for s, k in zip(sh, struck) if k == target]
    hits = len(mine)
    rho = luck_rho(R * UNIT_METRES)
    below, at = luck_of(hits, n, p_aim_true, rho)
    # Most shells stopped on the way and none hit: cover took the volley (`reason` "cover"), not the aim or luck.
    covered = hits == 0 and sum(stopped) * 2 >= n
    # Sunk by someone else while the shells flew (a second before they came down counts: these shells may have
    # sunk it): nothing was left to hit.
    sunk = hits == 0 and not covered and dead_at.get(target, math.inf) < t_arr - SUNK_BEFORE
    row.update(hits=hits, luckP=below + at / 2, luckBelow=below, luckAt=at, luckRho=rho,
               luckJudged=1 if R * UNIT_METRES >= LUCK_FROM and not covered and not sunk else 0, hitShots=mine)
    if covered:
        row["reason"] = "cover"
    elif sunk:
        row["reason"] = "sunk"
    return row
