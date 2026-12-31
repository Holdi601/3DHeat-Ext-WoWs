"""Influence rows: a synthetic parameter table and loadout, no replay or install needed."""

from heat3d_ext_wows import heat3d_influence as hinfl
from heat3d_ext_wows import influence as infl
from heat3d_ext_wows import ranges as rg

TABLE = {
    "PASA001_Test": {"id": 1, "typeinfo": {"type": "Ship", "species": "Cruiser"},
                     "ShipAbilities": {"AbilitySlot0": {"abils": [["PCY_Spotter", "V1"], ["PCY_Booster", "V1"]]}}},
    "PCM_Aim": {"id": 10, "typeinfo": {"type": "Modernization"}, "modifiers": {"GMIdealRadius": 0.93}},
    "PCM_Hide": {"id": 11, "typeinfo": {"type": "Modernization"},
                 "modifiers": {"shootShift": 1.05, "visibilityDistCoeff": {"Cruiser": 0.9}}},
    "PCM_Mixed": {"id": 12, "typeinfo": {"type": "Modernization"},
                  "modifiers": {"GMShotDelay": 0.88, "GMRotationSpeed": 0.87}},
    "PCM_Nothing": {"id": 13, "typeinfo": {"type": "Modernization"}, "modifiers": {"GMShotDelay": 1.0}},
    "PCEF_Flag": {"id": 20, "typeinfo": {"type": "Exterior", "species": "Flags"}, "modifiers": {"burnProb": 1.05}},
    "PCW_Crew": {"id": 30, "typeinfo": {"type": "Crew"}, "Skills": {
        "GmTurn": {"skillType": 2, "modifiers": {"GMRotationSpeed": {"Cruiser": 1.2, "Battleship": 1.15}}},
        "TriggerSpeedAccuracy": {"skillType": 3, "modifiers": {},
                                 "LogicTrigger": {"modifiers": {"GMIdealRadius": 0.9}}},
    }},
    "PCY_Spotter": {"id": 40, "typeinfo": {"type": "Ability"},
                    "V1": {"consumableType": "scout", "workTime": 100,
                           "logic": {"artilleryDistCoeff": 1.2, "modifiers": {"GMIdealRadius": 0.9}}}},
    "PCY_Booster": {"id": 41, "typeinfo": {"type": "Ability"},
                    "V1": {"consumableType": "artilleryBoosters", "workTime": 15, "logic": {"boostCoeff": 0.5}}},
}


def loadout(**kw):
    lo = rg.Loadout(1, upgrades=[10, 11, 12, 13, 0], exteriors=[20], consumables=[40, 41], crew=30,
                    skills=[[], [], [2, 3], [], [], []])
    for k, v in kw.items():
        setattr(lo, k, v)
    return lo


def collect(fits, uses=()):
    out = []
    n = infl.rows(rg.Table(TABLE), fits, lambda e: "Cruiser", uses, {e: 5.0 for e in fits}, 2.0,
                  lambda t, e, **kw: out.append({"time": t, "entity": e, **kw}))
    assert n == len(out)
    return out


def test_fitted_items_become_rows_with_the_games_sizes():
    rows = collect({7: loadout()})
    by = {(r["inflId"], r["inflWhat"]): r for r in rows}
    aim = by[("PCM_Aim", "spread")]
    assert aim["inflFactor"] == 0.93 and aim["inflEffect"] == 1 and aim["inflOn"] == "own"
    assert aim["inflFrom"] == 2.0 and "inflTo" not in aim and aim["time"] == 5.0
    assert aim["inflKind"] == "upgrade" and aim["inflSizeSource"] == "game-files"


def test_concealment_upgrade_widens_the_spread_of_shells_fired_at_the_ship():
    r = next(r for r in collect({7: loadout()}) if r["inflId"] == "PCM_Hide")
    assert (r["inflWhat"], r["inflOn"], r["inflFactor"], r["inflEffect"]) == ("spread", "incoming", 1.05, 1)


def test_one_item_that_helps_and_hinders_gives_a_row_each():
    rows = [r for r in collect({7: loadout()}) if r["inflId"] == "PCM_Mixed"]
    got = {r["inflWhat"]: r["inflEffect"] for r in rows}
    assert got == {"reload": 1, "traverse": -1}


def test_nothing_changed_and_non_shooting_modifiers_are_left_out():
    ids = {r["inflId"] for r in collect({7: loadout()})}
    assert "PCM_Nothing" not in ids and "PCEF_Flag" not in ids


def test_skills_by_class_and_never_the_triggered_part():
    rows = [r for r in collect({7: loadout()}) if r["inflKind"] == "skill"]
    assert [(r["inflId"], r["inflFactor"]) for r in rows] == [("skill:GmTurn", 1.2)]


def test_consumables_only_while_they_work():
    rows = [r for r in collect({7: loadout()}, [(100.0, 7, "scout", 200.0), (300.0, 7, "artilleryBoosters", 315.0),
                                                (310.0, 7, "#9", 320.0)]) if r["inflKind"] == "consumable"]
    got = {(r["inflId"], r["inflWhat"]): (r["inflFrom"], r["inflTo"], r["inflFactor"]) for r in rows}
    assert got == {("consumable:scout", "range"): (100.0, 200.0, 1.2),
                   ("consumable:scout", "spread"): (100.0, 200.0, 0.9),
                   ("consumable:artilleryBoosters", "reload"): (300.0, 315.0, 0.5)}


def test_a_ship_without_a_fitting_in_the_replay_gets_no_rows():
    assert collect({7: None}) == []


def test_the_rows_go_into_their_own_side_file_with_the_format_version():
    rows = [{"match": "m", "map": "x", "time": t, "battleTime": t, "event": infl.EVENT, "player": "P", "team": "ally",
             "vehicle": "v", **r} for r in collect({7: loadout()}) for t in [r.pop("time")]]
    t = infl.table_of(rows)
    assert t.num_rows == len(rows) > 0
    assert t.schema.metadata[infl.FORMAT_KEY] == infl.FORMAT == b"4"
    # The same keys as the main table, and every influence column.
    assert {"time", "entity", "player", "inflId", "inflFactor", "inflFrom", "inflTo"} <= set(t.column_names)
    assert t.column("entity").to_pylist()[0] == 7
    assert str(t.schema.field("time").type) == "double"


def test_the_main_table_has_no_influence_columns():
    from heat3d_ext_wows import replay

    assert not any(c.startswith("infl") for c in replay.COLUMNS)


def test_a_main_turret_out_of_action_hinders_until_it_works_again_and_a_destroyed_one_to_the_end():
    from heat3d_ext_wows.named import Module

    def m(t, mid, e=7):
        return Module(t, e, mid, 0.5, 0, 0.0)

    changes = [(m(10.0, 1001), "out"), (m(40.0, 1001), "repaired"), (m(50.0, 1000), "destroyed"),
               (m(60.0, 2003), "out"), (m(70.0, 1002), "damaged")]
    assert infl.turret_spans(changes) == [(7, 1, "out", 10.0, 40.0), (7, 0, "destroyed", 50.0, None)]
    out = []
    assert infl.turret_rows(changes, lambda t, e, **kw: out.append({"time": t, **kw})) == 2
    first = out[0]
    assert (first["inflId"], first["inflName"], first["inflKind"], first["inflEffect"]) == \
        ("turret-out:2", "Main turret 2 out of action", "damage", -1)
    assert (first["inflFrom"], first["inflTo"]) == (10.0, 40.0)
    assert out[1]["inflId"] == "turret-destroyed:1" and "inflTo" not in out[1]


def _trigger_table(second_trigger=False):
    skills = {"TriggerSpeedAccuracy": {"skillType": 3, "modifiers": {}, "LogicTrigger": {
        "triggerType": "EnemiesNotLessThanAlliesWithinGMTrigger", "modifiers": {"GMIdealRadius": 0.9, "speedCoef": 1.08}}}}
    if second_trigger:
        skills["TriggerGmReload"] = {"skillType": 4, "modifiers": {}, "LogicTrigger": {
            "triggerType": "entityIsVisibleTrigger", "modifiers": {"GMShotDelay": 0.9}}}
    return rg.Table({**TABLE, "PCW_Crew": {"id": 30, "typeinfo": {"type": "Crew"}, "Skills": skills}})


def test_a_ships_one_on_off_trigger_skill_is_on_while_its_number_says_1():
    out = []
    lo = loadout(skills=[[], [], [3], [], [], []])
    n = infl.triggered_rows(_trigger_table(), {7: lo}, lambda e: "Cruiser", {7: [(10.0, 1), (20.0, 0), (30.0, 1)]},
                            lambda t, e, **kw: out.append({"time": t, **kw}))
    assert n == 2
    assert [(r["inflFrom"], r.get("inflTo")) for r in out] == [(10.0, 20.0), (30.0, None)]
    r = out[0]
    assert (r["inflId"], r["inflKind"], r["inflWhat"], r["inflFactor"], r["inflEffect"]) == \
        ("skill:TriggerSpeedAccuracy:triggered", "skill", "spread", 0.9, 1)


def test_no_triggered_rows_where_the_number_packs_several_skills_or_says_more_than_on_and_off():
    out = []
    add = lambda t, e, **kw: out.append(kw)  # noqa: E731
    two = loadout(skills=[[], [], [3, 4], [], [], []])
    assert infl.triggered_rows(_trigger_table(True), {7: two}, lambda e: "Cruiser", {7: [(10.0, 1)]}, add) == 0
    one = loadout(skills=[[], [], [3], [], [], []])
    assert infl.triggered_rows(_trigger_table(), {7: one}, lambda e: "Cruiser", {7: [(10.0, 1), (12.0, 2)]}, add) == 0
    assert out == []


def test_trigger_numbers_are_read_from_the_pickles_of_create_packets_and_updates():
    import pickle

    from heat3d_ext_wows import bigworld as bw
    from heat3d_ext_wows import entitydefs as ed

    blob = pickle.dumps(1, protocol=2)
    update = bw.Call(7, 20.0, 7, 52, bytes([len(pickle.dumps(0, protocol=2))]) + pickle.dumps(0, protocol=2))
    got = infl.trigger_values([(5.0, 7, {"triggeredSkillsData": blob})], [update], 52, ed.Type("user", of=ed.Type("bytes")))
    assert got == {7: [(5.0, 1), (20.0, 0)]}


def test_an_empty_side_file_keeps_its_format():
    # Written where the influences were read and none was on: 3DHeat says "nothing affected this shot".
    t = infl.table_of([])
    assert t.num_rows == 0 and t.schema.metadata[infl.FORMAT_KEY] == infl.FORMAT
    assert hinfl.check([], infl.NOT_RECORDED)["notRecorded"]
