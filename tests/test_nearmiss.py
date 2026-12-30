"""Near-miss rows (`nearmiss`): synthetic ships and shells only."""

import math

import pytest

from heat3d_ext_wows import nearmiss as nm
from heat3d_ext_wows.aiming import Plane, ShellIn, Ship

# Fired north (+z) from the origin; the shell's target point on the water 300 units out, coming down at 0.1.
PLANE = Plane((0.0, 0.0), (0.0, 1.0), (1.0, 0.0), 300.0)
TAN = 0.1
EAST, NORTH = math.pi / 2, 0.0


def ship(x, z, yaw=EAST, team="b"):
    """A big ship (300 m long, 30 m beam, 30 m over the water): a box 8 x 1.2 x 1 world units as the shells see it."""
    return Ship(team, 150.0, 30.0, 30.0, 0.0, lambda t, x=x, z=z, yaw=yaw: (x, z, yaw))


def shell(to=(0.0, 0.0, 300.0), sid=7):
    return ShellIn(0.0, 1, sid, (0.0, 1.0, 0.0), to, 800.0, 0.1)


def hull(x, z, yaw=EAST):
    return nm.Hull.of(ship(x, z, yaw), (x, z, yaw), math.atan(TAN))


def end(**kw):
    return nm.shell_end(shell(**kw), PLANE, TAN, None, 10.0)


def test_the_box_as_the_shells_see_it():
    h = hull(0, 300)
    assert (h.hl, h.hb, h.h) == pytest.approx((4.0, 0.6, 1.0))
    assert h.gap(0, 0.5, 300) == 0
    assert h.gap(0, 2.0, 300) == pytest.approx(1.0)
    assert h.ground_gap(6.0, 301.6) == pytest.approx(math.hypot(2.0, 1.0))


def test_the_end_carried_to_the_water_or_the_replays_own():
    # No end in the replay: the target point carried down the fall (1 unit up: 10 units further).
    e = end(to=(0.0, 1.0, 300.0))
    assert (e.x, e.z, e.recorded, e.stop) == (pytest.approx(0.0), pytest.approx(310.0), False, None)
    # The splash reported a tick early, on the path's last stretch: the path ends on the water, recorded.
    e = nm.shell_end(shell(), PLANE, TAN, (9.0, 64, None, (0.0, 0.4, 296.0)), 10.0)
    assert (e.z, e.recorded, e.stop, e.time) == (pytest.approx(300.0), True, None, 9.0)
    # Stopped far before (an island): the path still ends on the water, the stop is kept.
    e = nm.shell_end(shell(), PLANE, TAN, (5.0, 64, None, (0.0, 2.5, 150.0)), 10.0)
    assert e.stop == (0.0, 2.5, 150.0) and e.stop_back == pytest.approx(150.0) and not e.recorded
    # On a ship: its place.
    e = nm.shell_end(shell(), PLANE, TAN, (9.0, 99, 4, (1.0, 0.5, 299.0)), 10.0)
    assert (e.x, e.on_ship, e.struck, e.recorded) == (1.0, True, 4, True)


def test_short_before_the_ship():
    r = nm.near_miss(end(), PLANE.f, TAN, hull(0, 302), 300.0)
    assert r["missKind"] == "short"
    # From the hull's edge (1.4 units) on the water; the path carried on would have passed 21 m under its middle.
    assert r["missDistance"] == pytest.approx(42.0)
    assert r["missPassUp"] == pytest.approx(-21.0)
    # In the ship's frame (bow east, its right hand south): the splash 2 units to its right.
    assert r["missRight"] == pytest.approx(60.0)
    assert r["missFwd"] == pytest.approx(0.0, abs=1e-9)


def test_over_the_ship():
    r = nm.near_miss(end(), PLANE.f, TAN, hull(0, 280), 300.0)
    assert r["missKind"] == "over"
    assert r["missDistance"] == pytest.approx(28.2, abs=0.2)
    assert "missPassUp" not in r


def test_beside_the_ship():
    r = nm.near_miss(end(), PLANE.f, TAN, hull(3, 300, NORTH), 300.0)
    assert r["missKind"] == "beside"
    assert r["missDistance"] == pytest.approx(72.0)
    assert r["missRight"] == pytest.approx(-90.0)


def test_through_far_and_cover():
    assert nm.near_miss(end(), PLANE.f, TAN, hull(0, 300), 300.0)["missKind"] == "through"
    assert nm.near_miss(end(), PLANE.f, TAN, hull(100, 300), 300.0) is None
    # Stopped 150 units out by an island: the ship 20 back from the splash never saw it come by.
    e = nm.shell_end(shell(), PLANE, TAN, (5.0, 64, None, (0.0, 2.5, 150.0)), 10.0)
    r = nm.near_miss(e, PLANE.f, TAN, hull(0, 280), 300.0)
    assert r["missKind"] == "cover" and r["missDistance"] == pytest.approx(28.2, abs=0.2)
    # Would have hit: cover at 0.
    assert nm.near_miss(e, PLANE.f, TAN, hull(0, 300), 300.0)["missDistance"] == 0.0
    # Passed a ship before it struck land 10 units short of the water: an ordinary near miss.
    e = nm.shell_end(shell(), PLANE, TAN, (5.0, 64, None, (0.0, 3.0, 290.0)), 10.0)
    assert e.stop_back == pytest.approx(10.0)
    assert nm.near_miss(e, PLANE.f, TAN, hull(0, 280), 300.0)["missKind"] == "over"


def test_the_rows_of_a_volley():
    ships = {
        1: ship(0, 0, team="a"),  # the shooter
        2: ship(0, 280),  # the target: over
        3: ship(0, 302, team="a"),  # a friend ahead: no row
        4: ship(3, 300, NORTH),  # a bystander: beside, struck by the second shell
        5: ship(0, 302),  # sunk before
    }
    tally: dict = {}
    rows = nm.volley_rows([shell(sid=7), shell(sid=8)], PLANE, TAN, [None, (9.0, 99, 4, (3.0, 0.5, 300.0))], 10.0, 1,
                          ships, 2, {5: 1.0}, 0.8, tally)
    got = sorted((r["victim"], r["missKind"], r["missRole"], r["missCalc"]) for r in rows)
    assert got == [(2, "over", "target", 0), (2, "over", "target", 1), (4, "beside", "bystander", 1)]
    for r in rows:
        assert r["missNear"] == pytest.approx(min(1.0, r["missDistance"] / nm.NEAR_M))
        assert r["missSplash"] == 0
        assert (r["fromX"], r["fromY"], r["fromZ"]) == (0.0, 1.0, 0.0)
    assert tally["shells"] == 2 and tally["over"] == 2 and tally["beside"] == 1


def test_splash_of_he_only():
    assert nm.splash_of({"ammoType": "HE", "splashCubeSize": 1.6}) == pytest.approx(0.8)
    assert nm.splash_of({"ammoType": "AP", "splashCubeSize": 1.6}) is None
    assert nm.splash_of(None) is None
