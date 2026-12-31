"""Aim and dispersion of volleys (`aiming`), on volleys built here: synthetic ships, shells and ends."""

from __future__ import annotations

import math
import random
from types import SimpleNamespace

import pytest

from heat3d_ext_wows import aiming as am
from heat3d_ext_wows import stream as st

#: A battleship's gun as the game's parameters have it (made-up but in the usual range).
DISP = am.Disp(ideal=10.0, min=2.8, ideal_distance=1000.0, r_zero=0.2, r_delim=0.6, r_max=0.8, delim=0.5,
               max_dist=20770.0, sigma=2.0)
SHELL = {"bulletDiametr": 0.41, "bulletMass": 970.0, "bulletAirDrag": 0.378}


def test_dispersion_formula():
    # 15 km = 500 world units: (500 * 7.2 / 1000 + 2.8) * 30
    assert DISP.h(500) == pytest.approx((3.6 + 2.8) * 30)
    top = 20770 / 30
    # at the gun the coefficient is radiusOnZero, at delim radiusOnDelim, at the gun's range radiusOnMax
    assert DISP.v(0) == pytest.approx(DISP.h(0) * 0.2)
    assert DISP.v(top * 0.5) == pytest.approx(DISP.h(top * 0.5) * 0.6)
    assert DISP.v(top) == pytest.approx(DISP.h(top) * 0.8)


def test_disp_of_reads_the_parameters():
    art = {"sigmaCount": 2.0, "maxDist": 20770.0, "HP_JGM_1": {"idealRadius": 10.0, "minRadius": 2.8,
           "idealDistance": 1000.0, "radiusOnZero": 0.2, "radiusOnDelim": 0.6, "radiusOnMax": 0.8, "delim": 0.5}}
    assert am.disp_of(art) == DISP
    assert am.disp_of({"sigmaCount": 2.0}) is None


def test_offsets_follow_the_radial_model():
    rng = random.Random(3)
    pts = [am.draw_offset(rng, 2.0) for _ in range(40000)]
    assert all(x * x + y * y <= 1.0 + 1e-12 for x, y in pts)
    sd = math.sqrt(sum(x * x for x, _ in pts) / len(pts))
    assert sd == pytest.approx(0.311, abs=0.01)  # what 75,000 real shells give at sigma 2.0


def test_fall_angle():
    # Without drag a shell falls as steeply as it rose, and takes 2 v sin(a) / g on the ballistics' clock.
    ang, t = am.fall(800.0, 0.2, 0.41, 970.0, 0.0)
    assert ang == pytest.approx(0.2, abs=0.01)
    assert t * am.TIME_SCALE == pytest.approx(2 * 800 * math.sin(0.2) / 9.8, rel=0.01)
    # With drag it falls steeper than it rose.
    ang2, _ = am.fall(800.0, 0.2, **{"diameter": 0.41, "mass": 970.0, "drag": 0.378})
    assert ang2 > 0.2


def test_line_hits_box():
    box = am.Box(0.0, 0.0, 0.0, length=10.0, beam=2.0, height=1.0, draft=0.5)  # bow to the north
    assert am.line_hits_box((-5.0, 0.5, 0.0), (1.0, 0.0, 0.0), box, 10.0)  # across the beam, at half height
    assert not am.line_hits_box((-5.0, 1.5, 0.0), (1.0, 0.0, 0.0), box, 10.0)  # over it
    assert not am.line_hits_box((-5.0, 0.5, 6.0), (1.0, 0.0, 0.0), box, 10.0)  # past the bow
    assert not am.line_hits_box((-5.0, 0.5, 0.0), (1.0, 0.0, 0.0), box, 3.0)  # stops short


def _salvo(t: float, salvo: int, owner: int, to: list[tuple[float, float, float]], first_id: int = 0,
           params: int = 7) -> st.Salvo:
    items = [st.Shell((0.0, 1.0, 0.0), st.launched((0.0, 1.0, 0.0), 0.12, p), 800.0, p, first_id + k)
             for k, p in enumerate(to)]
    return st.Salvo(t, "shell", params, owner, salvo, items)


def test_volleys_group_by_time_and_plane():
    a = _salvo(10.0, 1, 5, [(-1.0, 0.5, 400.0), (1.0, -0.5, 400.0)])
    b = _salvo(10.6, 2, 5, [(0.0, 0.2, 400.2)], first_id=2)
    c = _salvo(14.0, 3, 5, [(0.0, 0.0, 400.0)], first_id=3)  # too late
    d = _salvo(10.8, 4, 5, [(0.0, 0.0, 300.0)], first_id=4)  # another range: a new aim
    vs = am.volleys([a, b, c, d], lambda o, p: "main_gun")
    assert [len(v.shells) for v in vs] == [3, 1, 1]
    assert am.volleys([a], lambda o, p: "secondary_gun") == []


def test_two_shoot_calls_with_one_number_keep_their_own_shells():
    # the game may send two calls with one salvo number at one time, aimed at two ranges
    a = _salvo(10.0, 12, 5, [(0.0, 0.0, 400.0)] * 4, first_id=43)
    b = _salvo(10.0, 12, 5, [(0.0, 0.0, 300.0)] * 2, first_id=47)
    vs = am.volleys([a, b], lambda o, p: "main_gun")
    keys = [{s.key: s.shot_id for s in v.shells} for v in vs]
    assert keys == [{(0, 0): 43, (0, 1): 44, (0, 2): 45, (0, 3): 46}, {(1, 0): 47, (1, 1): 48}]


def _ship(team: str, x: float, z: float, vx: float = 0.0, vz: float = 0.0, turn_at: float | None = None,
          length: float = 240.0) -> am.Ship:
    def at(t: float):
        if turn_at is not None and t > turn_at:
            # turns hard to the east at turn_at
            x0, z0 = x + vx * turn_at, z + vz * turn_at
            sp = math.hypot(vx, vz)
            return (x0 + sp * (t - turn_at), z0, math.pi / 2)
        return (x + vx * t, z + vz * t, math.atan2(vx, vz) if vx or vz else 0.0)

    return am.Ship(team, length, 32.0, 30.0, 9.0, at)


def _volley(to: list[tuple[float, float, float]]) -> am.Volley:
    return am.volleys([_salvo(10.0, 1, 1, to)], lambda o, p: "main_gun")[0]


def test_analyse_a_volley_on_a_still_target():
    rng = random.Random(1)
    # 8 shells round a point 400 units north, the target lying there broadside (heading east)
    off = [(-1.5, 0.6), (1.2, -0.4), (0.3, 0.9), (-0.6, -1.0), (2.0, 0.2), (-2.2, -0.1), (0.8, 0.4), (-0.1, -0.6)]
    to = [(dx, dy, 400.0) for dx, dy in off]
    ships = {1: _ship("ally", 0.0, 0.0), 2: SimpleNamespace(**vars(_ship("enemy", 0.0, 400.0)))}
    ships[2].at = lambda t: (0.0, 400.0, math.pi / 2)
    ended = {(1, k): (17.0, 99 if k < 3 else 64, 2 if k < 3 else None) for k in range(8)}
    r = am.analyse(_volley(to), DISP, SHELL, ships, ended, rng)
    assert r["target"] == 2 and r["targetHow"] == "nearest"
    assert r["hits"] == 3 and r["shells"] == 8 and r["endsSeen"] == 8
    assert abs(r["aimSide"]) < 0.2 and abs(r["aimRange"]) < 0.01
    assert r["leadSide"] == pytest.approx(r["aimSide"], abs=1e-6) and r["turnRange"] == pytest.approx(0.0, abs=1e-6)
    assert r["targetTurned"] == 0
    assert 0 < r["hitsExpected"] <= r["hitsBest"] + 1e-9 <= 8
    assert 0.0 <= r["luckP"] <= 1.0 and 0.0 <= r["spreadP"] <= 1.0
    assert r["dispH"] == pytest.approx(DISP.h(400.0), rel=0.01)
    assert r["closeRange"] == 0 and r["seconds"] == pytest.approx(7.0)


def test_a_volley_stopped_by_an_island_is_cover_not_luck():
    # 4 shells aimed 400 units out all end 40 units out, off any ship, half a second after firing
    to = [(dx, 0.0, 400.0) for dx in (-1.0, -0.3, 0.3, 1.0)]
    ships = {1: _ship("ally", 0.0, 0.0), 2: SimpleNamespace(**vars(_ship("enemy", 0.0, 400.0)))}
    ships[2].at = lambda t: (0.0, 400.0, math.pi / 2)
    ended = {(1, k): (10.5, 64, None, (0.0, 1.0, 40.0)) for k in range(4)}
    r = am.analyse(_volley(to), DISP, SHELL, ships, ended, random.Random(4))
    assert r["stopped"] == 4 and r["hits"] == 0 and r["reason"] == "cover" and r["luckJudged"] == 0
    assert r["seconds"] > 3.0  # the flight to the aim, not the half second to the island
    # one shell stopped, the rest flew on and missed: not cover
    ended = {(1, 0): (10.5, 64, None, (0.0, 1.0, 40.0))}
    r = am.analyse(_volley(to), DISP, SHELL, ships, ended, random.Random(4))
    assert r["stopped"] == 1 and "reason" not in r


def test_a_target_sunk_while_the_shells_flew_is_no_miss_of_the_aim():
    to = [(dx, 0.0, 400.0) for dx in (-1.0, -0.3, 0.3, 1.0)]
    ships = {1: _ship("ally", 0.0, 0.0), 2: SimpleNamespace(**vars(_ship("enemy", 0.0, 400.0)))}
    ships[2].at = lambda t: (0.0, 400.0, math.pi / 2)
    r = am.analyse(_volley(to), DISP, SHELL, ships, {}, random.Random(5), {2: 11.0})  # fired at 10, lands ~17
    assert r["target"] == 2 and r["hits"] == 0 and r["reason"] == "sunk" and r["luckJudged"] == 0
    # sunk the moment the shells came down (they may have sunk it): an ordinary volley
    r = am.analyse(_volley(to), DISP, SHELL, ships, {}, random.Random(5), {2: 10.0 + r["seconds"] - 0.2})
    assert "reason" not in r
    # sunk before the guns fired: no target at all
    r = am.analyse(_volley(to), DISP, SHELL, ships, {}, random.Random(5), {2: 9.0})
    assert "target" not in r


def test_lead_and_manoeuvre_are_told_apart():
    rng = random.Random(2)
    # Aimed where a target running north at 1 unit/s would be 7 s on; it turned east at 12 s instead.
    to = [(0.5, 0.3, 417.0), (-0.5, -0.3, 417.0)]
    ships = {1: _ship("ally", 0.0, 0.0), 2: _ship("enemy", 0.0, 400.0 - 0.0, 0.0, 1.0, turn_at=12.0)}
    ended = {(1, 0): (17.0, 64, None), (1, 1): (17.0, 64, None)}
    r = am.analyse(_volley(to), DISP, SHELL, ships, ended, rng)
    assert r["target"] == 2
    assert abs(r["leadRange"]) < 0.5 and abs(r["leadSide"]) < 0.5  # right for its course
    assert r["turnSide"] == pytest.approx(5.0, abs=0.5)  # it went 5 units east of where it was heading
    assert r["targetTurned"] == 1 and r["turnDegrees"] > 45
    assert r["targetSideSpeed"] == pytest.approx(0.0, abs=1e-6)  # it ran straight away from the guns when they fired
    assert r["hits"] == 0


def test_no_end_seen_is_a_miss_and_ambiguous_target():
    rng = random.Random(4)
    to = [(0.0, 0.0, 400.0), (0.4, 0.1, 400.0)]
    ships = {1: _ship("ally", 0.0, 0.0), 2: _ship("enemy", -1.0, 400.0), 3: _ship("enemy", 1.5, 400.0),
             4: _ship("ally", 0.0, 400.0)}  # an ally there is never the target
    r = am.analyse(_volley(to), DISP, SHELL, ships, {}, rng)
    assert r["target"] == 2 and r["alsoNear"] == 3 and r["targetHow"] == "nearest+ambiguous"
    # Hits always reach the replay, misses only near the recording player: no end seen is a miss. Left out as
    # unknown until 2026-12-23, which kept only volleys that hit and put the hits 13 % over the expected.
    assert r["hits"] == 0 and r["endsSeen"] == 0 and 0.0 <= r["luckP"] <= 0.5
    assert r["hitsExpected"] >= 0


def test_close_range_is_marked():
    r = am.analyse(_volley([(0.0, 0.0, 60.0), (0.2, 0.1, 60.0)]), DISP, SHELL, {1: _ship("ally", 0, 0)}, {},
                   random.Random(5))
    assert r["closeRange"] == 1 and r["targetHow"] == "none"


def test_luck_of_a_volley():
    # A plain binomial made the luck histogram U-shaped over 30 replays: a volley's hit chance is only roughly
    # known. The beta-binomial's percentiles are spread wider and sum to one.
    below, at = am.luck_of(0, 6, 0.3)
    assert below == 0.0 and 0.0 < at < 1.0
    assert sum(am.luck_of(k, 6, 0.3)[1] for k in range(7)) == pytest.approx(1.0)
    # Fewer hits than the mean count as less unlucky than a binomial says.
    assert below + at / 2 > am.binomial_midp(0, 6, 0.3)
    b, a = am.luck_of(6, 6, 0.3)
    assert b + a == pytest.approx(1.0)


def test_binomial_midp():
    assert am.binomial_midp(0, 4, 0.0) == pytest.approx(0.5)
    assert am.binomial_midp(4, 4, 0.5) == pytest.approx(1 - 0.5 ** 4 / 2)
    assert am.binomial_midp(0, 10, 0.5) < 0.01


def test_the_readers_glue_rows_for_shots_and_the_volley():
    """`replay._Aim`: the game's table in, each shell's volley and ellipse offset, then the volley's row."""
    import numpy as np

    from heat3d_ext_wows.replay import _Aim

    art = {"sigmaCount": 2.0, "maxDist": 20770.0, "HP_A_1": {"idealRadius": 10.0, "minRadius": 2.8,
           "idealDistance": 1000.0, "radiusOnZero": 0.2, "radiusOnDelim": 0.6, "radiusOnMax": 0.8, "delim": 0.5}}
    hull = {"size": (240.0, 32.0, 30.0), "draft": 9.0}
    table = {"PXSB001_Test": {"id": 11, "A_Artillery": art, "A_Hull": hull},
             "PXSB002_Other": {"id": 12, "A_Hull": hull}, "PXPA001_Shell": {"id": 7, **SHELL}}
    aim = _Aim(SimpleNamespace(table=table), {1: 11, 2: 12})
    sv = _salvo(10.0, 1, 1, [(-1.0, 0.5, 400.0), (1.0, -0.5, 400.0)])
    place = aim.group([sv], lambda o, p: "main_gun")
    assert set(place) == {(0, 0), (0, 1)}
    h = DISP.h(400.0) / 30
    assert place[(0, 0)]["aimH"] == pytest.approx(-1.0 / h, rel=0.02)
    assert place[(0, 1)]["aimV"] == pytest.approx(-0.5 / (DISP.v(400.0) / 30), rel=0.02)
    track = SimpleNamespace(time=np.arange(0.0, 30.0, 0.5), x=np.zeros(60), z=np.full(60, 400.0),
                            yaw=np.full(60, 1.5))
    ships = {2: aim.ship(2, "enemy", track), 1: aim.ship(1, "ally", SimpleNamespace(
        time=np.arange(0.0, 30.0, 0.5), x=np.zeros(60), z=np.zeros(60), yaw=np.zeros(60)))}
    # a ship the reader has no position for at the arrival is not the target, whatever the shells hit
    gone = aim.ship(2, "enemy", SimpleNamespace(time=np.array([0.0]), x=np.zeros(1), z=np.full(1, 400.0),
                                                yaw=np.zeros(1)))
    r0 = aim.analyse(aim.volleys[0], {**ships, 2: gone}, {(1, 0): (17.0, 99, 2)})
    assert "target" not in r0 and r0["targetHow"] == "none"
    r = aim.analyse(aim.volleys[0], ships, {(1, 0): (17.0, 99, 2), (1, 1): (17.0, 64, None)})
    assert r["target"] == 2 and r["hits"] == 1 and "shellSide" not in r and r["aimDistance"] == pytest.approx(12000, rel=0.01)


def test_a_hit_on_an_unnamed_ship_counts_for_the_ship_whose_hull_reaches_there():
    # The reader names no ship for a hit 7 units from a 16-unit ship's middle (its bow): still a hit on it.
    rng = random.Random(6)
    to = [(0.0, 0.0, 400.0), (0.5, 0.2, 400.0)]
    ships = {1: _ship("ally", 0.0, 0.0), 2: _ship("enemy", 0.0, 400.0)}  # bow to the north, 16 units long
    ended = {(1, 0): (17.0, 97, None, (0.0, 1.0, 407.0)), (1, 1): (17.0, 99, None, (30.0, 1.0, 400.0))}
    r = am.analyse(_volley(to), DISP, SHELL, ships, ended, rng)
    assert r["target"] == 2 and r["hits"] == 1 and r["hitShots"] == [0]


def test_target_by_the_aim_not_by_the_hits():
    # Hits chose the target until 2026-12-23: only volleys that hit were judged against their target, so the hits
    # stood above the expected. Now the enemy nearest the aim is the target; hits on another ship are hitsOther.
    rng = random.Random(4)
    off = [(-1.5, 0.6), (1.2, -0.4), (0.3, 0.9), (-0.6, -1.0), (2.0, 0.2), (-2.2, -0.1)]
    to = [(dx, dy, 400.0) for dx, dy in off]
    near, far = _ship("enemy", 0.0, 400.0), _ship("enemy", 60.0, 400.0)
    ships = {1: _ship("ally", 0.0, 0.0), 2: near, 3: far}
    ended = {(1, k): (17.0, 99 if k < 2 else 64, 3 if k < 2 else None) for k in range(6)}
    r = am.analyse(_volley(to), DISP, SHELL, ships, ended, rng)
    assert r["target"] == 2 and r["targetHow"] == "nearest"
    assert r["hits"] == 0 and r["hitsOther"] == 2


def test_the_box_height_by_ship_and_fall():
    assert am.box_height(240.0, math.radians(3)) == am.box_height(240.0, math.radians(30)) == 0.5
    small = [am.box_height(110.0, math.radians(a)) for a in (1, 5, 10, 20, 40)]
    assert small == sorted(small, reverse=True) and small[0] > 1.0 and small[-1] == 0.3


def test_grouping_allows_for_spreads_that_differ():
    # Without it the grouping percentiles of 30 replays piled up at both ends: a volley as wide as 1.4 times the
    # usual spread is rare against one spread, less so against spreads that differ from volley to volley.
    h = [x * 1.4 for x in (-0.5, -0.2, 0.0, 0.3, 0.4)]
    v = [y * 1.4 for y in (0.3, -0.4, 0.1, -0.2, 0.2)]
    fixed = am.grouping_percentile(h, v, 2.0, random.Random(1), draws=2000)
    varied = am.grouping_percentile(h, v, 2.0, random.Random(1), draws=2000, vary=am.SPREAD_VARY)
    assert varied < fixed


def test_short_range_bias_and_luck_judged_from_8_km():
    # Over 30 replays shells hit 25 % more often under 3 km than their recorded points say, and under 8 km the hits
    # vary too much to tell luck apart (split by match, both ways): the chance is raised there, luck not judged.
    assert am.range_bias(1_000.0) == pytest.approx(1.3) and am.range_bias(12_000.0) == 1.0
    assert 1.0 < am.range_bias(6_000.0) < 1.3
    assert am.luck_rho(9_000.0) > am.luck_rho(12_000.0) == am.LUCK_RHO
    rng = random.Random(4)
    off = [(-1.5, 0.6), (1.2, -0.4), (0.3, 0.9), (-0.6, -1.0), (2.0, 0.2), (-2.2, -0.1)]
    near = am.analyse(_volley([(dx, dy, 100.0) for dx, dy in off]), DISP, SHELL,
                      {1: _ship("ally", 0.0, 0.0), 2: _ship("enemy", 0.0, 100.0)}, {}, rng)
    far = am.analyse(_volley([(dx, dy, 400.0) for dx, dy in off]), DISP, SHELL,
                     {1: _ship("ally", 0.0, 0.0), 2: _ship("enemy", 0.0, 400.0)}, {}, rng)
    assert near["luckJudged"] == 0 and far["luckJudged"] == 1


def test_a_volley_hit_the_reader_could_not_place_names_the_target():
    from heat3d_ext_wows import events as ev
    from heat3d_ext_wows.replay import _volley_hit

    who = lambda e: {"vehicle": f"PXSC00{e}_Test", "type": "cruiser"}  # noqa: E731
    label = lambda e: f"p{e}"  # noqa: E731
    loose = ev.Impact({"shotId": 42, "ammoType": "AP", "ammoGame": "AP"}, 10.0, 1, None, 100, "main_gun", "AP", None, None)
    _volley_hit(loose, 2, label, who)
    assert loose.row["salvoHit"] == 1 and loose.row["otherVehicle"] == "PXSC002_Test" and loose.row["other"] == "p2"
    assert loose.row["damageKind"] == ev.hit_kind(100, "AP", "AP")
    named = ev.Impact({"shotId": 43, "otherVehicle": "PXSC003_Test"}, 10.0, 1, 3, 97, "main_gun", "AP", None, None)
    _volley_hit(named, 2, label, who)
    assert named.row["otherVehicle"] == "PXSC003_Test"
