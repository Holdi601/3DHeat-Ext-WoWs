"""
A ship's ranges from a parameter table and a fitting built here: every number below is made up.
"""

from __future__ import annotations

import pickle
import struct

import numpy as np
import pytest

from heat3d_ext_wows import ranges as rg

SHIP, HULL, ART, SUO, TORP, UP_CONCEAL, UP_SEC, FLAG, CREW, RADAR, SPOTTER, DCP, CAMO = (
    101, 201, 202, 203, 204, 301, 302, 401, 501, 601, 602, 603, 701)


def table() -> dict:
    return {
        "PTSD001_Test": {
            "id": SHIP, "typeinfo": {"type": "Ship", "species": "Destroyer"},
            "ShipUpgradeInfo": {
                "PTUH1_Hull": {"id": HULL, "ucType": "_Hull", "components": {
                    "hull": ["A_Hull"], "artillery": ["A_Artillery"], "atba": ["A_ATBA"], "airDefense": ["A_AirDefense"],
                    "torpedoes": ["A_Torpedoes", "B_Torpedoes"]}},
                "PTUA1_Art": {"id": ART, "ucType": "_Artillery", "components": {"artillery": ["A_Artillery"]}},
                "PTUS1_Suo": {"id": SUO, "ucType": "_Suo", "components": {"fireControl": ["B_FireControl"]}},
                "PTUT1_Torp": {"id": TORP, "ucType": "_Torpedoes", "components": {"torpedoes": ["B_Torpedoes"]}},
            },
            "A_Hull": {"visibilityFactor": 7.0, "visibilityFactorByPlane": 3.0, "visibilityCoefGKInSmoke": 2.5,
                       "visibilityCoefFire": 2.0},
            "A_Artillery": {"maxDist": 10000.0, "HP_TGM_1": {"name": "PTGM1_127mm", "barrelDiameter": 0.127}},
            "A_ATBA": {"maxDist": 3000.0, "AuraFar": {"type": "far", "minDistance": 100.0, "maxDistance": 5000.0}},
            "A_AirDefense": {"AuraNear": {"type": "near", "minDistance": 100.0, "maxDistance": 1500.0}},
            "B_FireControl": {"maxDistCoef": 1.1},
            "A_Torpedoes": {"HP_TT_1": {"ammoList": ["PTPT1_Short"]}},
            "B_Torpedoes": {"HP_TT_1": {"ammoList": ["PTPT2_Long"]}},
            "ShipAbilities": {"AbilitySlot0": {"abils": [("PCY1_Dcp", "T")]},
                              "AbilitySlot1": {"abils": [("PCY2_Radar", "T"), ("PCY3_Spotter", "T")]}},
        },
        "PTUH1_Hull": {"id": HULL}, "PTUA1_Art": {"id": ART}, "PTUS1_Suo": {"id": SUO}, "PTUT1_Torp": {"id": TORP},
        "PTPT1_Short": {"id": 801, "maxDist": 100.0},
        "PTPT2_Long": {"id": 802, "maxDist": 200.0},
        "PCM1_Conceal": {"id": UP_CONCEAL, "modifiers": {"visibilityDistCoeff": {"Destroyer": 0.9}}},
        "PCM2_Secondary": {"id": UP_SEC, "modifiers": {"GSMaxDist": 1.2}},
        "PCEF1_Flag": {"id": FLAG, "modifiers": {"GSMaxDist": 1.05}},
        "PCEC1_Camo": {"id": CAMO},
        "PTW1_Crew": {"id": CREW, "Skills": {
            "DetectionVisibilityRange": {"skillType": 12, "modifiers": {"visibilityDistCoeff": {"Destroyer": 0.9}}},
            "GmRangeAaDamageBubbles": {"skillType": 9, "modifiers": {"GMMaxDist": 1.2}}}},
        "PCY1_Dcp": {"id": DCP, "T": {"consumableType": "crashCrew", "workTime": 5.0, "logic": {}}},
        "PCY2_Radar": {"id": RADAR, "T": {"consumableType": "rls", "workTime": 20.0, "logic": {"distShip": 300.0}}},
        "PCY3_Spotter": {"id": SPOTTER, "T": {"consumableType": "scout", "workTime": 30.0,
                                              "logic": {"artilleryDistCoeff": 1.2}}},
    }


def config(units=(HULL, ART, SUO, TORP), upgrades=(UP_CONCEAL, UP_SEC), exteriors=(FLAG, CAMO),
           consumables=(DCP, RADAR), camo_schemes=((CAMO, 1),)) -> bytes:
    w = [len(units), *units, 0, len(upgrades)]
    for u in upgrades:
        w += [u, 2, u, 999]  # the one mounted, then the choices
    w += [len(exteriors), *exteriors, 0, len(camo_schemes)]
    for a, b in camo_schemes:
        w += [a, b]
    w += [0, len(consumables), *consumables, 0, 0, 30, 0, 0, 7]
    return struct.pack(f"<{len(w) + 3}I", 1, SHIP, len(w), *w)


def props(**kw) -> dict:
    return {"shipConfig": config(**kw), "crewModifiersCompactParams": {
        "paramsId": CREW, "isInAdaptation": 0, "learnedSkills": [[], [], [], [12, 9], [], []]}}


def test_ship_config_reads_every_list():
    lo = rg.ship_config(config())
    assert lo.ship == SHIP and lo.units == [HULL, ART, SUO, TORP]
    assert lo.upgrades == [UP_CONCEAL, UP_SEC] and lo.exteriors == [FLAG, CAMO] and lo.consumables == [DCP, RADAR]
    # Two camouflage schemes move the consumables two words further: still read right.
    lo = rg.ship_config(config(camo_schemes=((CAMO, 1), (CAMO, 2))))
    assert lo.consumables == [DCP, RADAR]
    with pytest.raises(ValueError):
        rg.ship_config(config()[:40])


def test_ranges_with_fitting_and_skills():
    t = rg.Table(table())
    r = rg.ship_ranges(t, rg.loadout(props()))
    assert r["concealSurface"].metres == pytest.approx(7000 * 0.9 * 0.9)
    assert r["concealSurface"].assumed == "" and len(r["concealSurface"].applied) == 2
    assert r["concealAir"].metres == pytest.approx(3000 * 0.81)
    assert r["concealSmokeFiring"].metres == pytest.approx(2500)
    assert r["concealBurning"].metres == pytest.approx(7000 * 0.81 + 2000) and r["concealBurning"].assumed
    # 127 mm guns: the small-gun skill counts, with the fire control's 1.1.
    assert r["mainBattery"].metres == pytest.approx(10000 * 1.1 * 1.2)
    assert "139" in r["mainBattery"].assumed
    assert r["secondary"].metres == pytest.approx(3000 * 1.2 * 1.05)
    # The torpedo module mounted picks the long torpedoes out of the two the hull allows.
    assert set(k for k in r if k.startswith("torpedo:")) == {"torpedo:PTPT2_Long"}
    assert r["torpedo:PTPT2_Long"].metres == pytest.approx(200 * 30) and r["torpedo:PTPT2_Long"].units == 200
    assert r["aaNear"].metres == 1500 and r["aaFar"].metres == 5000 and r["aaFar"].inner == 100
    assert r["radar"].metres == pytest.approx(9000) and r["radar"].seconds == 20
    assert "mainBatterySpotter" not in r  # no spotter fitted


def test_big_guns_drop_the_small_gun_skill_and_spotter_lengthens():
    tab = table()
    tab["PTSD001_Test"]["A_Artillery"]["HP_TGM_1"]["barrelDiameter"] = 0.152
    t = rg.Table(tab)
    r = rg.ship_ranges(t, rg.loadout(props(consumables=(DCP, SPOTTER))))
    assert r["mainBattery"].metres == pytest.approx(11000)
    assert r["mainBatterySpotter"].metres == pytest.approx(11000 * 1.2) and r["mainBatterySpotter"].seconds == 30


def test_no_fitting_is_marked_assumed():
    t = rg.Table(table())
    r = rg.ship_ranges(t, None, SHIP)
    assert r and all("no fitting" in x.assumed for x in r.values())
    assert r["concealSurface"].metres == pytest.approx(7000)
    assert rg.ship_ranges(t, None, None) == {}
    assert rg.loadout({"shipConfig": b"\x01"}) is None


def test_consumable_kinds_and_uses():
    fitted = [({0, 12}, {"crashCrew", "rls"}), ({0, 1}, {"crashCrew", "scout"}), ({0}, {"crashCrew"})]
    kinds = rg.consumable_kinds(fitted)
    assert kinds == {0: "crashCrew", 12: "rls", 1: "scout"}
    # Never seen alone: the last one left on a ship takes the last kind left.
    assert rg.consumable_kinds([({0, 7}, {"crashCrew", "sonar"}), ({0, 9}, {"crashCrew", "fighter"})]) == {
        0: "crashCrew", 7: "sonar", 9: "fighter"}
    # Two numbers always together with the same two kinds: neither is placed.
    assert rg.consumable_kinds([({5, 6}, {"sonar", "rls"})]) == {}
    calls = [(10.0, 5, "onConsumableUsed", [b"\x01\x0c", 20.0]), (40.0, 5, "onConsumableUsed", [b"\x01\x63", 5.0]),
             (50.0, 6, "onConsumableUsed", [b"\x01\x01", 30.0]), (55.0, 6, "onConsumableInterrupted", [1])]
    uses = rg.consumable_uses(calls, kinds)
    assert uses == [(10.0, 5, "rls", 30.0), (40.0, 5, "#99", 45.0), (50.0, 6, "scout", 55.0)]
    ranges = {5: {"radar": rg.Range(9000, "x")}, 6: {"mainBatterySpotter": rg.Range(12000, "y")}}
    assert rg.range_changes(uses, ranges) == [(10.0, 5, "radar", 9000, 30.0), (50.0, 6, "mainBatterySpotter",
                                                                               12000, 55.0)]


def test_fitted_consumables_reads_only_plain_data():
    # As the game writes it (protocol 2, byte-string keys): {"consumablesDict": [(0, {}), (12, {})]}.
    blob = b"\x80\x02}U\x0fconsumablesDict](K\x00}\x86K\x0c}\x86es."
    assert rg.fitted_consumables(blob) == {0, 12}

    class Evil:
        def __reduce__(self):
            return (print, ("ran",))

    assert rg.fitted_consumables(pickle.dumps(Evil(), protocol=2)) == set()


class _Defs:
    order = ["Avatar", "Vehicle"]

    def __init__(self):
        from heat3d_ext_wows.entitydefs import Entity, Type

        self.entities = {"Vehicle": Entity("Vehicle", [], [("teamId", Type("UINT8")), ("shipConfig", Type("bytes"))])}


def test_vehicle_creates_reads_the_state():
    blob = config()
    state = bytes([2, 0, 5, 1]) + bytes([len(blob)]) + blob
    body = struct.pack("<iHii6f", 77, 2, 0, 1, 0, 0, 0, 0, 0, 0) + struct.pack("<I", len(state)) + state
    other = struct.pack("<iHii6f", 78, 1, 0, 1, 0, 0, 0, 0, 0, 0) + struct.pack("<I", 0)
    stream = bytes(body + other)
    idx = np.array([(0, len(body), 5, 1.5), (len(body), len(other), 5, 2.0)],
                   dtype=[("at", "<i8"), ("size", "<u4"), ("type", "<u4"), ("time", "<f4")])
    out = rg.vehicle_creates(stream, idx, _Defs())
    assert len(out) == 1 and out[0][:2] == (1.5, 77)
    assert out[0][2]["teamId"] == 5 and rg.loadout(out[0][2]).ship == SHIP
