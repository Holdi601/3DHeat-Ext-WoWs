"""
The stream read by name (`entitydefs`, `named`), and what is made of it (`events`, `units`): on definitions and
calls built here. Every number is made up.
"""

from __future__ import annotations

import math
import struct

import numpy as np

from heat3d_ext_wows import bigworld as bw
from heat3d_ext_wows import entitydefs as ed
from heat3d_ext_wows import events as ev
from heat3d_ext_wows import named as nm
from heat3d_ext_wows import params as pm
from heat3d_ext_wows import stream as st
from heat3d_ext_wows import units as un

SHIP, OTHER, AVATAR = 11, 12, 99

FILES = {
    "scripts/entities.xml": "<root><ClientServerEntities><Avatar/><Vehicle/></ClientServerEntities></root>",
    "scripts/entity_defs/alias.xml": """<root>
        <VEC>VECTOR3</VEC>
        <SHOT>FIXED_DICT<Properties>
            <pos><Type>VECTOR3</Type></pos><pitch><Type>FLOAT</Type></pitch><speed><Type>FLOAT</Type></speed>
            <tarPos><Type>VECTOR3</Type></tarPos><shotID><Type>UINT16</Type></shotID>
            <gunBarrelID><Type>UINT16</Type></gunBarrelID><serverTimeLeft><Type>FLOAT</Type></serverTimeLeft>
            <shooterHeight><Type>FLOAT</Type></shooterHeight><hitDistance><Type>FLOAT</Type></hitDistance>
        </Properties></SHOT>
        <SHOTS>FIXED_DICT<Properties>
            <paramsID><Type>UINT32</Type></paramsID><ownerID><Type>INT32</Type></ownerID>
            <salvoID><Type>INT32</Type></salvoID><shots><Type>ARRAY<of>SHOT</of></Type></shots>
        </Properties></SHOTS>
        <KILL>FIXED_DICT<Properties><pos><Type>VECTOR3</Type></pos><shotID><Type>UINT16</Type></shotID>
        </Properties></KILL>
        <KILLS>FIXED_DICT<Properties><ownerID><Type>INT32</Type></ownerID><hitType><Type>UINT8</Type></hitType>
            <kills><Type>ARRAY<of>KILL</of></Type></kills></Properties></KILLS>
        <DMG>FIXED_DICT<Properties><vehicleID><Type>INT32</Type></vehicleID><damage><Type>FLOAT</Type></damage>
        </Properties></DMG>
        <MM>FIXED_DICT<Properties><vehicleID><Type>UINT32</Type></vehicleID>
            <packedData><Type>UINT32</Type></packedData></Properties></MM>
        <SQ>FIXED_DICT<Properties><planeID><Type>INT64</Type></planeID><numPlanes><Type>UINT8</Type></numPlanes>
            <position><Type>VECTOR3</Type></position><yaw><Type>FLOAT</Type></yaw></Properties></SQ>
        <WP>FIXED_DICT<Properties><position><Type>VECTOR3</Type></position><yaw><Type>FLOAT</Type></yaw>
            <time><Type>UINT16</Type></time></Properties></WP>
        <BLOBBY>USER_TYPE<Type>BLOB</Type></BLOBBY>
    </root>""",
    "scripts/entity_defs/interfaces/Hittable.def": """<root><ClientMethods>
        <receiveHitLocationStateChange><Arg>UINT32</Arg><Arg>UINT32</Arg></receiveHitLocationStateChange>
    </ClientMethods></root>""",
    "scripts/entity_defs/Vehicle.def": """<root>
        <Implements><Interface>Hittable</Interface></Implements>
        <Properties>
            <health><Type>FLOAT</Type><Flags>ALL_CLIENTS</Flags></health>
            <secret><Type>FLOAT</Type><Flags>CELL_PRIVATE</Flags></secret>
            <burningFlags><Type>UINT8</Type><Flags>ALL_CLIENTS</Flags></burningFlags>
            <targetLocalPos><Type>UINT16</Type><Flags>ALL_CLIENTS</Flags></targetLocalPos>
            <maxHealth><Type>FLOAT</Type><Flags>ALL_CLIENTS</Flags></maxHealth>
        </Properties>
        <ClientMethods>
            <receiveDamagesOnShip><Arg>ARRAY<of>DMG</of></Arg></receiveDamagesOnShip>
            <onConsumableUsed><Arg>BLOBBY</Arg><Arg>FLOAT32</Arg>
                <VariableLengthHeaderSize>2</VariableLengthHeaderSize></onConsumableUsed>
            <syncGun><Arg>UINT8</Arg><Arg>UINT8</Arg><Arg>FLOAT</Arg><Arg>FLOAT</Arg><Arg>BOOL</Arg></syncGun>
            <shootOnClient><Arg>UINT8</Arg><Arg>UINT32</Arg></shootOnClient>
        </ClientMethods></root>""",
    "scripts/entity_defs/Avatar.def": """<root><ClientMethods>
        <receiveArtilleryShots><Arg>ARRAY<of>SHOTS</of></Arg></receiveArtilleryShots>
        <receiveShotKills><Arg>ARRAY<of>KILLS</of></Arg></receiveShotKills>
        <updateMinimapVisionInfo><Arg>ARRAY<of>MM</of></Arg><Arg>ARRAY<of>MM</of></Arg></updateMinimapVisionInfo>
        <receive_addSquadron><Arg>UINT32</Arg><Arg>UINT8</Arg><Arg>SQ</Arg></receive_addSquadron>
        <receive_updateSquadron><Arg>INT64</Arg><Arg>FLOAT</Arg><Arg>ARRAY<of>WP</of></Arg></receive_updateSquadron>
        <receive_planeDeath><Arg>INT64</Arg><Arg>ARRAY<of>UINT8</of></Arg><Arg>UINT8</Arg><Arg>INT64</Arg>
        </receive_planeDeath>
        <receive_removeSquadron><Arg>INT64</Arg></receive_removeSquadron>
    </ClientMethods></root>""",
}


def defs() -> ed.Defs:
    def read(path: str) -> bytes:
        if path not in FILES:
            raise KeyError(path)
        return FILES[path].encode()

    return ed.Defs(read)


def test_methods_are_numbered_interfaces_first_then_by_size_variable_last():
    d = defs()
    v = d.entities["Vehicle"]
    # Fixed sizes sorted (interface first among equals is kept by the stable sort), then the variable ones, the
    # two-byte-header one after the one-byte ones.
    assert [m.name for m in v.methods] == ["shootOnClient", "receiveHitLocationStateChange", "syncGun",
                                          "receiveDamagesOnShip", "onConsumableUsed"]
    assert [n for n, _ in v.properties] == ["burningFlags", "targetLocalPos", "health", "maxHealth"]
    assert d.order == ["Avatar", "Vehicle"]


def test_kept_definitions_read_back_the_same():
    d = defs()
    back = ed.Loaded(ed.to_json(d))
    assert [m.name for m in back.entities["Vehicle"].methods] == [m.name for m in d.entities["Vehicle"].methods]
    assert ed.build_of({"clientVersionFromExe": "1,2,0,4242"}) == "4242"


def shot(pos, pitch, speed, to, sid) -> bytes:
    return struct.pack("<3fff3fHHfff", *pos, pitch, speed, *to, sid, 0, 1.0, 0.0, 0.0)


def call(d, entity, kind, name, payload) -> bw.Call:
    e = d.entities["Avatar" if entity == AVATAR else "Vehicle"]
    if kind == st.METHOD:
        return bw.Call(st.METHOD, 0.0, entity, e.method(name), payload)
    return bw.Call(st.PROPERTY, 0.0, entity, e.prop(name), payload)


def at(c: bw.Call, t: float) -> bw.Call:
    c.time = t
    return c


def calls(d) -> list[bw.Call]:
    out = []
    salvo = struct.pack("<Iii", 7, SHIP, 3) + bytes([1]) + shot((0, 5, 0), 0.2, 800.0, (100, 0, 0), 41)
    out.append(at(call(d, AVATAR, st.METHOD, "receiveArtilleryShots", bytes([1]) + salvo), 10.0))
    kill = struct.pack("<iB", SHIP, 99) + bytes([1]) + struct.pack("<3fH", 100, 1, 0, 41)
    out.append(at(call(d, AVATAR, st.METHOD, "receiveShotKills", bytes([1]) + kill), 11.0))
    out.append(at(call(d, OTHER, st.METHOD, "receiveDamagesOnShip", bytes([1]) + struct.pack("<if", SHIP, 1200.0)),
                  11.3))
    out.append(at(call(d, OTHER, st.PROPERTY, "targetLocalPos", struct.pack("<H", (10 << 8) | 64)), 12.0))
    out.append(at(call(d, OTHER, st.PROPERTY, "burningFlags", bytes([1])), 11.0))
    out.append(at(call(d, OTHER, st.PROPERTY, "burningFlags", bytes([0])), 40.0))
    out.append(at(call(d, OTHER, st.METHOD, "receiveHitLocationStateChange",
                       struct.pack("<II", 1001, (150 << 16) | (2 << 10) | 0)), 13.0))
    out.append(at(call(d, OTHER, st.METHOD, "onConsumableUsed", bytes([2, 1, 0]) + struct.pack("<f", 5.0)), 39.8))
    mm = struct.pack("<II", OTHER, (128 << 22) | (1024 << 11) | 1024)
    out.append(at(call(d, AVATAR, st.METHOD, "updateMinimapVisionInfo", bytes([1]) + mm + bytes([0])), 14.0))
    plane = (5 << 32) | SHIP
    out.append(at(call(d, AVATAR, st.METHOD, "receive_addSquadron",
                       struct.pack("<IB", 77, 0) + struct.pack("<qB3ff", plane, 4, 0, 50, 0, 0.0)), 20.0))
    wps = bytes([2]) + struct.pack("<3ffH", 0, 50, 10, 0.0, 0) + struct.pack("<3ffH", 0, 50, 20, 0.0, 1000)
    out.append(at(call(d, AVATAR, st.METHOD, "receive_updateSquadron", struct.pack("<qf", plane, 0.1) + wps), 21.0))
    out.append(at(call(d, AVATAR, st.METHOD, "receive_planeDeath",
                       struct.pack("<q", plane) + bytes([2, 0, 1]) + bytes([1]) + struct.pack("<q", OTHER)), 22.5))
    out.append(at(call(d, AVATAR, st.METHOD, "receive_removeSquadron", struct.pack("<q", plane)), 30.0))
    return out


def decoded() -> nm.Named:
    n = nm.decode(calls(defs()), {SHIP, OTHER}, AVATAR, defs())
    assert n is not None and not n.failed
    return n


def test_shells_keep_their_launch_angle_speed_and_aim_point():
    n = decoded()
    (sv,) = n.dec.salvoes
    (sh,) = sv.items
    # The launch angle is up from the horizontal, towards the aim point (+x here): not the old (pitch, speed, x).
    assert math.isclose(sh.dir[1], math.sin(0.2), rel_tol=1e-6)
    assert sh.dir[0] > 0.9 and abs(sh.dir[2]) < 1e-6
    assert sh.speed == 800.0 and sh.to == (100.0, 0.0, 0.0) and sh.shot_id == 41
    (e,) = n.dec.ended
    assert e.hit_type == 99 and e.shots == [41]


def test_the_old_shell_layout_is_still_read_by_shape():
    # Position, then a velocity; nothing a launch angle and speed would be.
    raw = struct.pack("<3f3f", 0, 0, 0, 0.0, 5.0, 40.0) + bytes(24)
    sh = st.shell_item(raw, "shell")
    assert sh is not None and sh.speed > 40 and sh.to is None


def test_aim_bearing_and_distance():
    bearing, dist = nm.aim((10 << 8) | 64)
    assert math.isclose(bearing, (64 / 256 * 2 * math.pi + math.pi) % (2 * math.pi))
    assert math.isclose(dist, 10 * nm.AIM_STEP)


def test_module_state_bits():
    hp, state, repair = nm.module_state((150 << 16) | (2 << 10) | 1023)
    assert hp == 1.0 and state == 2 and repair == 15.0


def test_minimap_entries():
    x, z, yaw = nm.minimap((128 << 22) | (1024 << 11) | 1024)
    assert abs(x) < 2.5 and abs(z) < 2.5 and abs(yaw) < 1e-6  # half a turn + half a turn: facing north
    assert nm.minimap(5 << 22) is None
    n = decoded()
    assert n.minimap == [(14.0, OTHER, (128 << 22) | (1024 << 11) | 1024)]


def test_squadrons_and_consumables_are_kept():
    n = decoded()
    whats = [w for _, w, _, _ in n.squadrons]
    assert whats == ["add", "path", "death", "remove"]
    assert un.owner_of(n.squadrons[0][2]) == SHIP
    (_, _, _, path) = n.squadrons[1]
    assert [round(t, 3) for t, _, _ in path] == [21.0, 22.0]
    assert n.consumables[0][2] == "onConsumableUsed" and n.consumables[0][3][1] == 5.0


def ship_params(_e):
    s = pm.Ship()
    s.fires, s.floods, s.fire_dps, s.flood_dps, s.length = 4, 2, [0.003] * 4, [0.0025] * 2, 200.0
    return s


def test_fires_by_compartment_their_cause_and_why_they_ended():
    n = decoded()
    hit = ev.Impact({}, 10.8, SHIP, OTHER, 99, "main_gun", "HE", "explosion", (60.0, 5.0, 0.0))
    # Repaired: the bit clears while the Damage Control Party works.
    (b,) = ev.burns(n, ship_params, [hit], repairs={OTHER: [(39.8, 44.8)]})
    assert b.compartment == "bow" and not b.flood and b.cause is hit and b.attacker == SHIP
    assert b.ended == "repaired" and b.end == 40.0
    # Sunk: cleared at the sinking.
    (b,) = ev.burns(n, ship_params, [hit], deaths={OTHER: 40.0})
    assert b.ended == "sunk"
    # Burnt out, and an AP shell sets no fire.
    ap = ev.Impact({}, 10.8, SHIP, OTHER, 96, "main_gun", "AP", "penetration", (60.0, 5.0, 0.0))
    (b,) = ev.burns(n, ship_params, [ap])
    assert b.ended == "burnt_out" and b.cause is None
    # Out of sight: the change came when the ship was seen again.
    (b,) = ev.burns(n, ship_params, [hit], unseen=lambda e, t: t > 30)
    assert b.ended == "out_of_sight" and not b.end_seen
    # Where to draw it without a hit: the compartment's share of the length.
    place, how = ev.burn_place(ev.Burn(1, OTHER, 3, False, 0.0), 200.0)
    assert how == "compartment" and place[0] < -40


def test_flood_bits_come_after_the_fire_bits_and_other_bits_are_left_out():
    n = nm.Named(st.Decoded())
    n.burning[OTHER] = [(5.0, 1 << 4 | 1 << 7), (9.0, 0)]
    torp = ev.Impact({}, 5.3, SHIP, OTHER, 99, "torpedo", "torpedo", "torpedo", (-50.0, -3.0, 0.0))
    (b,) = ev.burns(n, ship_params, [torp])
    assert b.flood and b.compartment == "fore" and b.cause is torp
    assert n.counts["burnOtherBits"] == 1


def test_fire_ticks_split_and_a_hit_too_big_for_a_tick_is_not_one():
    n = decoded()
    n.max_health[OTHER] = 50000.0
    burning = ev.burns(n, ship_params, [])
    burning[0].attacker = SHIP
    dec = st.Decoded()
    dec.damage = [(20.0, OTHER, SHIP, 170.0), (21.0, OTHER, SHIP, 9000.0)]
    parts = ev.classify(dec, n, [], burning, None, ship_params, lambda e: False)
    assert parts[0][0]["matchedBy"] == "fire" and parts[0][0]["damageKind"] == "fire"
    assert parts[1][0]["matchedBy"] == "none"
    ev.burn_damage(burning, parts)
    assert burning[0].damage == 170.0 and burning[0].ticks == 1 and burning[0].exact


def test_own_bookings_split_into_shells_and_the_fire_tick():
    n = decoded()
    n.max_health[OTHER] = 50000.0
    burning = ev.burns(n, ship_params, [])
    burning[0].attacker = SHIP
    imp = ev.Impact({"damagePart": "bow"}, 11.0, SHIP, OTHER, 99, "main_gun", "HE", "explosion", (60.0, 0, 0))
    n.own_hits = [(11.1, 7, 0, OTHER, 957.0)]
    dec = st.Decoded()
    dec.damage = [(11.3, OTHER, SHIP, 957.0 + 150.0)]
    (parts,) = ev.classify(dec, n, [imp], burning, SHIP, ship_params, lambda e: False)
    assert parts[0]["matchedBy"] == "exact" and parts[0]["value"] == 957.0
    assert parts[1]["matchedBy"] == "fire" and math.isclose(parts[1]["value"], 150.0)
    assert imp.row["value"] == 957.0 and imp.row["matchedBy"] == "exact"


def test_hit_kinds_are_game_neutral():
    assert ev.hit_kind(98, "AP") == "penetration"
    assert ev.hit_kind(99, "HE") == "explosion" and ev.hit_kind(99, "AP") == "nopen"
    assert ev.hit_kind(99, "torpedo") == "torpedo" and ev.hit_kind(96, "torpedo") == "torpedo"
    assert ev.hit_kind(96, "bomb", "Bomb HE") == "explosion" and ev.hit_kind(96, "bomb", "Bomb AP") == "penetration"
    assert ev.OFF_SHIP[0] == "ran_out" and 32 in ev.OFF_SHIP


def test_module_changes():
    n = nm.Named(st.Decoded())
    n.modules = [nm.Module(1.0, OTHER, 1001, 0.5, 0, 0.0), nm.Module(2.0, OTHER, 1001, 0.4, 2, 15.0),
                 nm.Module(17.0, OTHER, 1001, 0.4, 0, 0.0), nm.Module(30.0, OTHER, 1001, 0.0, 3, 0.0)]
    assert [w for _, w in ev.modules(n)] == ["damaged", "out", "repaired", "destroyed"]
    assert ev.part_of_module(1001) == "main_turret" and ev.part_of_module(4002) == "hull_section"


def test_squadrons_are_units_with_tracks_and_losses():
    n = decoded()
    rows = []
    counts = un.aircraft(n, {77: pm.Plane("Dive", "PLANE_X")}, lambda *a, **kw: rows.append((a, kw)))
    events = [a[0] for a, _ in rows]
    assert events[0] == "unit_start" and events[-1] == "unit_end" and "plane_lost" in events
    start = rows[0][1]
    assert start["unit"] == f"plane:{(5 << 32) | SHIP}" and start["unitType"] == "dive_bomber"
    assert start["value"] == 4
    # The add, then both waypoints (the path is not replaced before its end).
    assert counts["samples"] == 3 and counts["planesLost"] == 2
    lost = next(kw for a, kw in rows if a[0] == "plane_lost")
    assert lost["killer"] == OTHER and lost["value"] == 2
    end = rows[-1][1]
    assert end["reason"] == "removed" and end["value"] == 2


def test_torpedoes_are_units_ending_where_the_server_says_or_at_their_reach():
    n = nm.Named(st.Decoded())
    dec = n.dec
    dec.salvoes = [st.Salvo(0.0, "torpedo", 5, SHIP, 1, [st.Shell((0, 0, 0), (1, 0, 0), 2.0, None, 1),
                                                          st.Shell((0, 0, 5), (1, 0, 0), 2.0, None, 2)])]
    n.torpedo_turns = [(5.0, SHIP, 2, (10.0, 0.0, 5.0), 0.0)]  # number 2 turns north at x 10
    dec.ended = [st.Ended(8.0, SHIP, 99, [(16.0, 0.0, 0.0)], [1])]
    rows = []
    counts = un.torpedoes(dec, n, lambda p: 30.0, lambda *a, **kw: rows.append((a, kw)),
                          lambda o, p: {"weapon": "torpedo"})
    assert counts["torpedoes"] == 2 and counts["end_hit"] == 1 and counts["turns"] == 1 and counts["end_reach"] == 1
    end2 = [(a, kw) for a, kw in rows if a[0] == "unit_end" and kw["unit"] == f"torpedo:{SHIP}:2"][0]
    # 10 units run to the turn, 20 left northwards at 2 a second.
    (_, t, _, p), kw = end2
    assert math.isclose(t, 15.0) and math.isclose(p[2], 25.0) and kw["reason"] == "ran_out"


# ---- every gun's turret, main and secondary


def _guns(**secondary):
    """A main gun fore and one on the side without stops, and two secondaries, one a side."""
    d = math.radians
    main = [pm.Gun("HP_1", d(10), (d(-140), d(140)), 0.0, 1, True), pm.Gun("HP_2", d(30), pm.ALL_ROUND, d(-90), 2, True)]
    second = [pm.Gun("HP_S_1", d(20), (d(-150), 0.0), 0.0, 3, True), pm.Gun("HP_S_2", d(20), (0.0, d(150)), 0.0, 4, True)]
    return {SHIP: {pm.MAIN: main, pm.SECONDARY: second}}


def _turret_rows(n, fired, guns=None, bow=0.0):
    rows = []
    ev.turrets(n, guns or _guns(), lambda e, t: bow, lambda t, e, **kw: rows.append({"time": t, **kw}), {SHIP}, fired)
    return rows


def _at(rows, weapon, gid, t):
    """A gun's yaw at `t`, linear between its keyframes, degrees."""
    k = [(r["time"], r["turretYaw"]) for r in rows if r["weapon"] == weapon and r["gunId"] == gid]
    assert [x[0] for x in k] == sorted(x[0] for x in k)
    return math.degrees(float(np.interp(t, [x[0] for x in k], [x[1] for x in k]))) if k else None


def test_barrel_numbers_name_the_gun():
    def gun(barrel):
        return st.Shell((0, 0, 0), (1, 0, 0), 1.0, None, 1, barrel).gun

    assert gun(2) == (0, 2) and gun(2 << 5 | 3) == (0, 3)
    assert gun(0x8000 | 13) == (1, 13) and gun(0x8000 | 1 << 5 | 4) == (1, 4)
    assert gun(0x7FFF) is None and gun(None) is None and gun(-1) is None


def test_a_secondary_turns_to_its_shell_and_only_the_one_that_fired():
    d = math.radians
    rows = _turret_rows(nm.Named(st.Decoded()), [ev.Fired(100.0, SHIP, pm.SECONDARY, 1, d(60), d(4))])
    # At rest until the turn there starts, 60 degrees at 20 a second before the shot; there from then on.
    assert abs(_at(rows, "secondary_gun", 1, 50.0)) < 0.1
    assert abs(_at(rows, "secondary_gun", 1, 98.5) - 30) < 0.1
    assert abs(_at(rows, "secondary_gun", 1, 100.0) - 60) < 0.1 and abs(_at(rows, "secondary_gun", 1, 500.0) - 60) < 0.1
    assert abs(rows[-1]["turretPitch"] - d(4)) < 1e-3 and rows[-1]["how"] == "fire"
    assert {r["gun"] for r in rows} == {4} and _at(rows, "secondary_gun", 0, 100.0) is None


def test_a_secondary_without_a_shell_takes_its_batterys_aim_where_it_reaches():
    n = nm.Named(st.Decoded())
    n.gunfire = [(100.2, SHIP, pm.SECONDARY, 0b11)]
    rows = _turret_rows(n, [ev.Fired(100.0, SHIP, pm.SECONDARY, None, 0.0), ev.Fired(100.1, SHIP, pm.SECONDARY, 1, math.radians(60))])
    assert abs(_at(rows, "secondary_gun", 1, 101.0) - 60) < 0.1
    assert _at(rows, "secondary_gun", 0, 101.0) is None  # the port gun cannot bear to starboard: nothing claimed


def test_main_guns_by_their_own_rest_and_stops():
    d = math.radians
    # Only the gun that fired is set on its target; the wing turret's yaw counts from its own rest, abeam.
    rows = _turret_rows(nm.Named(st.Decoded()), [ev.Fired(10.0, SHIP, pm.MAIN, 1, d(-60))])
    assert abs(_at(rows, "main_gun", 1, 10.0) - 30) < 0.1 and _at(rows, "main_gun", 0, 10.0) is None
    # Without stops it goes the short way round, past half a turn: 170 to 190, never back through 0.
    rows = _turret_rows(nm.Named(st.Decoded()), [ev.Fired(10.0, SHIP, pm.MAIN, 1, d(80)), ev.Fired(20.0, SHIP, pm.MAIN, 1, d(100))])
    assert abs(_at(rows, "main_gun", 1, 10.0) - 170) < 0.1 and abs(_at(rows, "main_gun", 1, 20.0) - 190) < 0.1
    # One with stops waits at the nearer stop.
    rows = _turret_rows(nm.Named(st.Decoded()), [ev.Fired(10.0, SHIP, pm.MAIN, 0, d(-170))])
    assert abs(_at(rows, "main_gun", 0, 10.0) + 140) < 0.1


def test_arcs_from_the_table_0_to_0_is_all_round():
    gun = {"rotationSpeed": (10.0,), "horizSector": (0.0, 0.0), "ammoList": ()}
    ship = pm._ship({"A_Artillery": {"HP_XGM_1": gun, "HP_XGM_2": {**gun, "horizSector": (-90.0, 45.0)}}}, {})
    a, b = ship.guns[pm.MAIN]
    assert a.arc == pm.ALL_ROUND and b.arc == (math.radians(-90), math.radians(45))


def test_gunfire_names_the_turret_of_every_gun():
    n = nm.Named(st.Decoded())
    n.gunfire = [(1.0, SHIP, pm.MAIN, 0b10), (2.0, SHIP, pm.SECONDARY, 0b11), (3.0, OTHER, pm.MAIN, 0b1), (4.0, OTHER, pm.SECONDARY, 0b1)]
    rows = []
    assert ev.gunfire(n, lambda t, e, **kw: rows.append((e, kw["weapon"], kw["gunId"], kw["gun"])), _guns()) == 5
    assert rows == [(SHIP, "main_gun", 1, 2), (SHIP, "secondary_gun", 0, 3), (SHIP, "secondary_gun", 1, 4),
                    (OTHER, "main_gun", 0, 1), (OTHER, "secondary_gun", 0, None)]
