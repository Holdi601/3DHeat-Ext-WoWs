"""
Entity states followed through a battle (`states`) and what is made of them (`battle`): on definitions, packets and
numbers made up here.
"""

from __future__ import annotations

import struct

import numpy as np
import pytest

from heat3d_ext_wows import battle as bt
from heat3d_ext_wows import bigworld as bw
from heat3d_ext_wows import entitydefs as ed
from heat3d_ext_wows import kept
from heat3d_ext_wows import sidecar as sc
from heat3d_ext_wows import replay as rp
from heat3d_ext_wows import states as ss
from heat3d_ext_wows import stream as st

F, I32, U8, I8, V3 = {"k": "FLOAT"}, {"k": "INT32"}, {"k": "UINT8"}, {"k": "INT8"}, {"k": "VECTOR3"}


def d(*fields):
    return {"k": "dict", "f": [list(f) for f in fields]}


def arr(of):
    return {"k": "array", "of": of}


DEFS = ed.Loaded({"format": "heat3d-wows-entitydefs", "version": 1, "entities": {
    "Avatar": {"methods": [["receive_CommonCMD", [I32, {"k": "bytes"}]], ["uselessPing", [I32]]], "properties": []},
    "Vehicle": {"methods": [], "properties": [["teamId", I8], ["enginePower", U8], ["engineDir", I8], ["ruddersAngle", F],
                                              ["visibilityFlags", I32], ["paint", U8]]},
    "SmokeScreen": {"methods": [], "properties": [["radius", F], ["points", arr(V3)]]},
    "InteractiveZone": {"methods": [], "properties": [
        ["type", U8], ["teamId", I8], ["radius", F],
        ["componentsState", d(("controlPoint", d(("index", I32))),
                              ("captureLogic", d(("progress", F), ("invaderTeam", I8), ("bothInside", U8), ("captureTime", F))))]]},
    "BattleLogic": {"methods": [], "properties": [
        ["battleResult", d(("winnerTeamId", I8), ("finishReason", U8))],
        ["state", d(("missions", d(("teamsScore", arr(d(("teamId", U8), ("score", I32)))), ("teamWinScore", I32))),
                    ("drop", d(("data", arr(d(("id", U8), ("paramsId", I32), ("zoneId", I32)))),
                               ("picked", arr(d(("paramsId", I32), ("owners", arr(I32))))))))]]},
}})
KIND = {n: i + 1 for i, n in enumerate(DEFS.entities)}
AVATAR, SHIP, ENEMY, ZONE, SMOKE, LOGIC, SPOT = 99, 11, 12, 50, 60, 70, 51


class Stream:
    """A packet stream built item by item, with its index."""

    def __init__(self):
        self.buf, self.rows = bytearray(), []

    def packet(self, t: float, kind: int, payload: bytes) -> None:
        self.rows.append((len(self.buf), len(payload), kind, t))
        self.buf += payload

    def create(self, t, entity, kind, state: bytes, at=(0.0, 0.0, 0.0)) -> None:
        head = struct.pack("<iHii", entity, KIND[kind], 0, 0) + struct.pack("<6f", *at, 0, 0, 0)
        self.packet(t, ss.CREATE, head + struct.pack("<I", len(state)) + state)

    def prop(self, t, entity, number, value: bytes) -> None:
        self.packet(t, st.PROPERTY, struct.pack("<III", entity, number, len(value)) + value)

    def method(self, t, entity, number, value: bytes) -> None:
        self.packet(t, st.METHOD, struct.pack("<III", entity, number, len(value)) + value)

    def change(self, t, entity, bits: str, value: bytes = b"", is_slice=False) -> None:
        data = int(bits.ljust(-(-len(bits) // 8) * 8, "0"), 2).to_bytes(-(-len(bits) // 8), "big") + value
        self.packet(t, ss.CHANGE, struct.pack("<IBI", entity, is_slice, len(data)) + data)

    @property
    def idx(self):
        return np.array(self.rows, dtype=[("at", "i8"), ("size", "i8"), ("type", "i4"), ("time", "f8")])

    @property
    def calls(self):
        out = []
        for at, size, kind, t in self.rows:
            if kind in (st.PROPERTY, st.METHOD):
                e, m, n = struct.unpack_from("<III", self.buf, at)
                out.append(bw.Call(kind, t, e, m, bytes(self.buf[at + 12 : at + 12 + n]), at))
        return out


def zone(kind, team, radius, index, progress=0.0, invader=-1):
    return bytes([4, 0, kind, 1]) + struct.pack("<b", team) + bytes([2]) + struct.pack("<f", radius) + bytes([3]) + \
        struct.pack("<ifbBf", index, progress, invader, 0, 60.0)


def stream() -> Stream:
    s = Stream()
    s.create(0.0, ZONE, "InteractiveZone", zone(bt.CAPTURE_ZONE, -1, 110.0, 1), (100.0, 0.0, -20.0))
    s.create(1.0, SPOT, "InteractiveZone", zone(bt.POWER_UP, -1, 48.0, -1), (5.0, 0.0, 5.0))
    score = bytes([2, 0, 150, 0, 0, 0, 1, 150, 0, 0, 0]) + struct.pack("<i", 1000)
    drop = bytes([1, 3]) + struct.pack("<ii", 777, SPOT) + bytes([0])
    s.create(0.0, LOGIC, "BattleLogic", bytes([2, 0]) + struct.pack("<bB", -2, 0) + bytes([1]) + score + drop)
    # A capture: into the zone's state (11 of 4 properties, 1 of 2 fields), there progress (00) or invaderTeam (01).
    s.change(10.0, ZONE, "1" + "11" + "1" + "1" + "0" + "01", struct.pack("<b", 1))
    s.change(10.0, ZONE, "1" + "11" + "1" + "1" + "0" + "00", struct.pack("<f", 0.5))
    s.prop(20.0, ZONE, 1, struct.pack("<b", 1))
    s.change(20.0, ZONE, "1" + "11" + "1" + "1" + "0" + "01", struct.pack("<b", -1))
    # The score of team 1: state, missions, teamsScore, element 1, score.
    s.change(21.0, LOGIC, "1" + "1" + "1" + "0" + "1" + "0" + "1" + "1" + "0" + "1", struct.pack("<i", 180))
    # The power-up goes (data[0:1] by nothing) and is picked up.
    s.change(30.0, LOGIC, "1" + "1" + "1" + "1" + "1" + "0" + "0" + "0" + "1", b"", True)
    s.change(30.0, LOGIC, "1" + "1" + "1" + "1" + "1" + "1" + "0", struct.pack("<iBi", 777, 1, SHIP), True)
    # Smoke: one puff, a second, the first gone, then the screen leaves.
    s.create(5.0, SMOKE, "SmokeScreen", bytes([2, 0]) + struct.pack("<f", 15.0) + bytes([1, 1]) + struct.pack("<3f", 3, 0, 3))
    s.change(8.0, SMOKE, "1" + "1" + "0" + "1" + "1", struct.pack("<3f", 9, 0, 9), True)
    s.change(25.0, SMOKE, "1" + "1" + "0" + "00" + "01", b"", True)
    s.packet(40.0, bt.LEAVE, struct.pack("<I", SMOKE))
    s.prop(50.0, LOGIC, 0, struct.pack("<bB", 1, 13))
    return s


@pytest.fixture
def got():
    s = stream()
    b = bt.read(bytes(s.buf), s.idx, s.calls, DEFS)
    assert b.counts == {"changes": 10, "notRead": 0}
    return b


SIDES = {0: "ally", 1: "enemy"}


def test_a_zone_is_captured(got):
    docs, rows = bt.objectives(got, SIDES)
    assert [(z["letter"], z["radius"], z["ownerAtStart"], z["position"]) for z in docs] == [("B", 110.0, 0, [100.0, 0.0, -20.0])]
    assert [(r["time"], r["owner"], r["progress"], r["event"]) for r in rows] == [
        (0.0, 0, 0, "progress"), (10.0, 0, 50, "progress"), (20.0, 2, 0, "captured")]
    assert bt.objectives_table(rows).num_rows == 3


def test_score_and_result(got):
    assert bt.score(got, SIDES) == [{"time": 0.0, "ally": 150, "enemy": 150}, {"time": 21.0, "ally": 150, "enemy": 180}]
    assert bt.winner(got, SIDES, rp.END_REASONS) == {"winner": "enemy", "winnerTeam": 1, "endReason": "objective"}
    assert bt.winner(got, {}, rp.END_REASONS) is None


def test_the_battles_own_result_stands_in_for_missing_results():
    m = rp.Match("m", "x")
    for team in ("ally", "enemy", ""):
        m.add(team=team, event="position")
    out = rp.outcome(m, None, {"winner": "enemy", "winnerTeam": 1, "endReason": "objective"})
    assert out["winner"] == "enemy" and out["winnerFrom"] == "battle"
    assert m.rows["won"] == [0, 1, None] and m.rows["roundEndReason"] == ["objective"] * 3


def test_smoke_puffs_with_the_ship_that_laid_them(got):
    rows = []
    uses = [(4.0, SHIP, "smokeGenerator", 20.0), (4.0, ENEMY, "smokeGenerator", 20.0), (4.0, 13, "regenCrew", 20.0)]
    where = {SHIP: (0.0, 0.0, 0.0), ENEMY: (500.0, 0.0, 0.0), 13: (3.0, 0.0, 3.0)}
    counts = bt.smoke_rows(got, 60.0, uses, lambda e, t: where.get(e), lambda *a, **k: rows.append((a, k)))
    assert counts == {"screens": 1, "puffs": 2, "withShip": 1}
    assert [(a[1], a[2], a[3], k["seconds"], k["value"], k["how"]) for a, k in rows] == [
        (5.0, SHIP, (3.0, 0.0, 3.0), 20.0, 15.0, "seen"), (8.0, SHIP, (9.0, 0.0, 9.0), 32.0, 15.0, "seen")]


def test_a_power_up_and_who_took_it(got):
    rows = []
    names = bt.power_up_names({"x": {"id": 777, "typeinfo": {"species": "Drop"}, "markerNameActive": "health_active"},
                               "y": {"id": 5, "typeinfo": {"species": "Gun"}}})
    ups = bt.power_ups(got, names, lambda e: f"p{e}", lambda e, t: (0.0, 0.0, 0.0), lambda *a, **k: rows.append((a, k)))
    assert ups == [{"kind": "health", "time": 1.0, "gone": 30.0, "position": [5.0, 0.0, 5.0], "radius": 48.0, "by": ["p11"]}]
    assert rows == [(("power_up", 30.0, SHIP, (0.0, 0.0, 0.0)), {"reason": "health"})]


def test_team_numbers_from_the_ships():
    side = {SHIP: "ally", ENEMY: "enemy"}.get
    assert bt.teams([(0, SHIP, {"teamId": 1}), (0, ENEMY, {"teamId": 0})], side) == {1: "ally", 0: "enemy"}
    assert bt.teams([(0, SHIP, {"teamId": 1})], side) == {1: "ally", 0: "enemy"}
    assert bt.teams([(0, SHIP, {"teamId": 1}), (0, ENEMY, {"teamId": 1})], side) == {}


def test_rudder_engine_and_detection_on_the_position_rows():
    s = Stream()
    s.prop(1.0, SHIP, 1, bytes([10]))
    s.prop(1.0, SHIP, 2, struct.pack("<b", 1))
    s.prop(3.0, SHIP, 2, struct.pack("<b", -1))
    s.prop(3.0, SHIP, 3, struct.pack("<f", np.pi / 6))
    s.prop(4.0, SHIP, 4, struct.pack("<i", 257))
    read = {}
    states = bt.held(s.calls, {SHIP}, DEFS, [(0.0, SHIP, {"visibilityFlags": 0})], read)
    rows = {"event": ["position", "position", "shot", "position"], "entity": [SHIP] * 4, "time": [0.5, 2.0, 2.0, 5.0],
            "rudder": [None] * 4, "throttle": [None] * 4, "detected": [None] * 4}
    bt.fill(rows, states)
    assert rows["throttle"] == [None, 10.0, None, -10.0]
    assert rows["rudder"] == [None, None, None, 30.0]
    assert rows["detected"] == [0.0, 0.0, None, 1.0]
    assert len(read) == 5


def test_repairs_and_commands():
    rows = []
    health = {SHIP: (np.array([0.0, 10.0, 12.0, 13.0, 50.0]), np.array([100.0, 60.0, 65.0, 61.0, 90.0]))}
    assert bt.repairs(health, [(11.0, SHIP, "regenCrew", 20.0)], lambda e, t: (0, 0, 0), lambda *a, **k: rows.append(k)) == 1
    assert rows[0]["value"] == 5.0
    s = Stream()
    ping = bytes([bt.PING, 0, 0]) + struct.pack("<ff", 40.0, -8.0)
    s.method(1.0, AVATAR, 0, struct.pack("<iB", 5, len(ping)) + ping)
    at = bytes([2, 0, 0, 0, 0]) + struct.pack("<II", ENEMY, 0)
    s.method(2.0, AVATAR, 0, struct.pack("<iB", 5, len(at)) + at)
    rows.clear()
    n = bt.commands(s.calls, AVATAR, DEFS, lambda who: SHIP if who == 5 else None, {SHIP, ENEMY}, lambda e: f"p{e}",
                    lambda e, t: (0, 0, 0), lambda *a, **k: rows.append(k), {})
    assert n == 2
    assert rows == [{"value": bt.PING, "toX": 40.0, "toZ": -8.0}, {"value": 2, "other": "p12"}]


def test_a_change_that_does_not_fit_is_counted_and_leaves_the_rest():
    s = Stream()
    s.create(0.0, ZONE, "InteractiveZone", zone(bt.CAPTURE_ZONE, 0, 110.0, 0))
    s.change(1.0, ZONE, "0" + "10", b"\0\0")  # a radius of two bytes
    s.change(2.0, 4242, "0" + "10", b"\0\0\0\0")  # nobody's
    b = bt.read(bytes(s.buf), s.idx, s.calls, DEFS)
    assert b.counts == {"changes": 0, "notRead": 1}


def test_what_is_not_read_has_its_name_in_the_count():
    s = Stream()
    s.create(0.0, SHIP, "Vehicle", bytes([1, 0, 1]))
    s.prop(1.0, SHIP, 1, bytes([10]))
    s.prop(1.0, SHIP, 5, bytes([3]))
    rep = bw.Replay(blocks=[], stream=bytes(s.buf), truncated=False)
    led = sc.Ledger(rep, s.idx)
    calls = s.calls
    kept.by_name(led, calls, DEFS, {calls[0].at: "Vehicle.enginePower"}, {SHIP}, None)
    types = led.build("x")[1]["types"]
    k = KIND["Vehicle"]
    assert types[f"property {k}.1"]["partial"] == 1 and types[f"property {k}.1"]["name"] == "Vehicle.enginePower"
    assert types[f"property {k}.5"]["raw"] == 1 and types[f"property {k}.5"]["name"] == "Vehicle.paint"
