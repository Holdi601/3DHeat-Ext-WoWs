"""Buffs from a ship's `state`: synthetic definitions and packets, no replay or install needed."""

import struct

import numpy as np

from heat3d_ext_wows import buffs as bf
from heat3d_ext_wows import entitydefs as ed
from heat3d_ext_wows import influence as infl
from heat3d_ext_wows import ranges as rg

T = ed.Type
ITEM = T("dict", fields=[("paramsId", T("UINT32")), ("entitySubtypeId", T("UINT8")), ("level", T("INT8")),
                         ("startTime", T("FLOAT")), ("duration", T("FLOAT")), ("source", T("UINT8"))])
BUFFS = T("dict", fields=[("buffItems", T("array", of=ITEM))], none=True)
STATE = T("dict", fields=[("battery", T("dict", fields=[("energy", T("FLOAT"))], none=True)), ("buffs", BUFFS),
                          ("visual", T("UINT8"))])
# Five client properties, `state` the fourth: three bits for the property, two for the field of `state`.
VEHICLE = ed.Entity("Vehicle", [], [("a", T("UINT8")), ("b", T("UINT8")), ("c", T("UINT8")), ("state", STATE),
                                    ("d", T("UINT8"))])


class Defs:
    order = ["Vehicle"]
    entities = {"Vehicle": VEHICLE}


def bits(*parts):
    """(value, width) pairs packed from the highest bit of each byte down, padded to a whole byte."""
    s = "".join(format(v, f"0{w}b") if w else "" for v, w in parts)
    s += "0" * (-len(s) % 8)
    return bytes(int(s[i:i + 8], 2) for i in range(0, len(s), 8))


def item(pid, level=1):
    return struct.pack("<IBbffB", pid, 0, level, 0.0, -1.0, 1)


def to_items(length, start, end, *items):
    """A slice of `buffItems` (its length now `length`): state -> buffs -> buffItems, then where it starts and ends."""
    n = bf.bits_for(length + 1)
    return bits((1, 1), (3, 3), (1, 1), (1, 2), (1, 1), (0, 1), (start, n), (end, n)) + b"".join(items)


def stream(*packets):
    """(time, entity, slice, body) as nested property packets (type 35), and their index."""
    buf, rows = b"", []
    for t, e, sl, body in packets:
        payload = struct.pack("<IBI", e, sl, len(body)) + body
        rows.append((len(buf) + 12, len(payload), bf.NESTED, t))
        buf += struct.pack("<IIf", len(payload), bf.NESTED, t) + payload
    return buf, np.array(rows, dtype=[("at", "<i8"), ("size", "<u4"), ("type", "<u4"), ("time", "<f4")])


def test_bits_are_read_from_the_highest_down():
    b = bf.Bits(bytes([0b10110000]))
    assert (b.read(1), b.read(3), b.byte) == (1, 0b011, 1)
    assert [bf.bits_for(n) for n in (0, 1, 2, 3, 4, 5)] == [0, 0, 1, 2, 2, 3]


def test_a_buff_added_and_taken_away_spans_the_time_between():
    buf, idx = stream((100.0, 7, 1, to_items(0, 0, 0, item(500))), (130.0, 7, 1, to_items(1, 0, 1)))
    got = bf.read(buf, idx, Defs(), [(0.0, 7, {})], [])
    assert [(b.time, b.entity, b.params_id, b.level, b.until) for b in got] == [(100.0, 7, 500, 1, 130.0)]


def test_a_buff_still_there_at_the_end_has_no_end_and_one_from_the_create_packet_counts_from_then():
    created = {"state": {"buffs": {"buffItems": [{"paramsId": 600, "level": 0}]}}}
    buf, idx = stream((50.0, 7, 1, to_items(1, 1, 1, item(500))))
    got = bf.read(buf, idx, Defs(), [(10.0, 7, created)], [])
    assert [(b.time, b.params_id, b.until) for b in got] == [(10.0, 600, None), (50.0, 500, None)]


def test_other_parts_of_the_state_and_other_entities_are_left_alone():
    battery = bits((1, 1), (3, 3), (1, 1), (0, 2), (0, 1), (0, 1)) + struct.pack("<f", 3.0)
    buf, idx = stream((20.0, 7, 0, battery), (30.0, 9, 1, to_items(0, 0, 0, item(500))))
    assert bf.read(buf, idx, Defs(), [(0.0, 7, {})], []) == []


def test_the_modifiers_of_a_buff_are_those_of_its_level():
    entry = {"level": {"GMIdealRadius": 0.9}, "level_1": {"GMIdealRadius": 0.8}}
    assert bf.modifiers(entry, 0) == {"GMIdealRadius": 0.9}
    assert bf.modifiers(entry, 1) == {"GMIdealRadius": 0.8}
    assert bf.modifiers(entry, 2) is None and bf.modifiers(None, 0) is None
    assert bf.modifiers({"modifier": {"GMShotDelay": 0.9}}, 1) == {"GMShotDelay": 0.9}


def test_a_buff_that_speeds_every_weapon_counts_for_the_main_battery_reload():
    assert infl.changes({"allWeaponsReloadFactor": 0.8}, "Cruiser") == [("allWeaponsReloadFactor", "own", 0.8, 1)]


def test_a_buff_that_changes_the_main_battery_becomes_an_influence_row_while_the_ship_had_it():
    table = rg.Table({"PCOM_Test_Buff": {"id": 500, "typeinfo": {"type": "Other", "species": "Modifier"},
                                         "level_1": {"GMShotDelay": {"Cruiser": 0.8, "Battleship": 1.0},
                                                     "visibilityDistCoeff": 0.9}},
                      "PCOM_Test_Other": {"id": 501, "typeinfo": {"type": "Other", "species": "Modifier"},
                                          "level_1": {"torpedoSpeedMultiplier": 1.1}}})
    out = []
    had = [bf.Buff(100.0, 7, 500, 1, 130.0), bf.Buff(100.0, 7, 501, 1, None)]
    n = infl.rows(table, {}, lambda e: "Cruiser", (), {}, 0.0, lambda t, e, **kw: out.append({"time": t, **kw}), had)
    assert n == 1 and len(out) == 1
    r = out[0]
    assert (r["inflId"], r["inflKind"], r["inflWhat"], r["inflFactor"], r["inflEffect"]) == \
        ("buff:PCOM_Test_Buff", "buff", "reload", 0.8, 1)
    assert (r["time"], r["inflFrom"], r["inflTo"], r["inflSizeSource"]) == (100.0, 100.0, 130.0, "game-files")
