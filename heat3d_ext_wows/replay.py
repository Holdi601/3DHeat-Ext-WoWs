"""
A World of Warships replay (.wowsreplay) as rows: every ship's position over
time, and every ship sunk where it happened.

What the file holds (see `bigworld` for the container):

- The first JSON block: the map (`mapName`, e.g. `spaces/99_testmap`), the
  client version, the recording player (`playerName`, `playerVehicle`, e.g.
  `PASB018-Iowa-1944`) and the roster - `vehicles`, a list of `name`, `id`
  (the player's account), `shipId` (the ship's number in the game's own
  parameters, not its name) and `relation` (0 the recording player, 1 an ally,
  2 an enemy). There are no results in the JSON; newer clients (15.x) add two
  blocks, an empty one and the account and battle ids as text
  (`kept.block_ids`), and keep the results in the stream (`kept.results`).
- The packet stream. The ships' positions are engine position updates, as in
  World of Tanks, with the heading, in the game's world units (x east, y up -
  sea level 0 - z north). A world unit is not a metre: a battleship at speed
  covers about 2.4 of them a second, and a map spans about 1,200. Placed
  against hull geometry a unit is 15 m; the game's own range figures put it at
  30 m (landaire/wows-toolkit, `wows-core/src/units.rs`, MIT, which leaves
  the two unreconciled). The table keeps world units, scale 1, so it lands on
  a level exported in the game's own units; the recording client gets them for the ships it can see (its own
  team, enemies while spotted or near), several times a second while they
  move, less while they do not. Its own ship is in a packet of its own (the
  client writes it rather than receives it), about seven times a second.

Which entity in the stream is which player is not in the JSON. The server
sends it once, at the start, as a pickled list of player records (Python 2
pickle, a list of (key number, value) pairs per player). The key numbers
change with patches, so this reader finds the keys by what their values are:
the one whose values are the roster's names, and the one whose values are
entities with position updates. Unpickling is done with a loader that builds
nothing but plain data - every class the pickle names becomes an empty
placeholder - so a crafted replay cannot run code through it.

Ships sunk come from the server's call announcing a death to the client,
(victim, killer, cause), found by its shape: twelve bytes of arguments, the
first two entity ids of ships, each victim once. Its time is exact; its place
is where the victim was last seen, when that was within five seconds. The
cause is the game's own number, not named here.

Damage, health, shells, torpedoes, where shells ended, the chat and the
pickled calls to the recording player are read by `stream`, also by shape.
"""

from __future__ import annotations

import io
import math
import pickle
import random
import struct
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from . import aiming as am
from . import nearmiss as nmiss
from . import battle as bt
from . import bigworld as bw
from . import events as ev
from . import ranges as rg
from . import heat3d_influence as hinfl
from . import influence as infl
from . import units as un
from . import kept
from . import named as nm
from . import params as pm
from . import mapside
from . import sidecar as sc
from . import stream as st
from .table import slug

#: The key World of Warships enciphers its replays' packet streams with, as the
#: community tools that read them have published.
KEY = bytes.fromhex("29B7C909383F8488FA98EC4E131979FB")

HINTS = {
    "version": 1,
    "kind": "wows-replay",
    "game": "World of Warships",
    # BigWorld's world: x east, y up, z north - left-handed, so Z is flipped to keep the map unmirrored.
    "axes": {"up": "y", "flipX": False, "flipY": False, "flipZ": True, "scale": 1},
    # A middling cruiser, about 180 m: 12 world units at 15 m each (see the module docstring).
    "entity": {"size": 12},
    "columns": {
        "x": "x",
        "y": "y",
        "z": "z",
        "time": "time",
        "timeUnit": "seconds",
        "personId": "player",
        "teamId": "team",
        "sessionId": "match",
        "lookMode": "vector",
        "dirX": "dirX",
        "dirY": "dirY",
        "dirZ": "dirZ",
        "extra": ["event", "vehicle", "type", "own", "battleTime", "other", "reason", "map", "value", "health",
                  "text", "shot", "params", "otherVehicle", "otherType", "hitLocalX", "hitLocalY", "hitLocalZ"],
    },
}

COLUMNS = {
    "match": "s", "map": "s", "time": "d", "battleTime": "f", "event": "s",
    "player": "s", "team": "s", "vehicle": "s", "type": "s", "own": "i",
    "x": "f", "y": "f", "z": "f", "dirX": "f", "dirY": "f", "dirZ": "f",
    "other": "s", "reason": "s", "entity": "l",
    "value": "f", "health": "f", "text": "s", "shot": "l", "params": "l",
    "otherVehicle": "s", "otherType": "s", "hitLocalX": "f", "hitLocalY": "f", "hitLocalZ": "f",
}  # fmt: skip

#: A position's pitch and roll as the packet has them, radians. Checked on real replays (docs/completeness.md):
#: the pitch is 0 throughout (ships do not pitch in the game); the roll goes with the rate of turn (a ship heels in a
#: turn).
COLUMNS.update(pitch="f", roll="f")
HINTS["columns"]["extra"] += ["pitch", "roll"]

#: What the game's own definitions make readable (`named`, `events`, docs/table.md): weapons, ammunition, the kind and
#: place of each hit and the damage it did, turrets, gun fire, fires, floods and modules. Words are game-neutral.
NAMED_COLUMNS = {
    "weapon": "s", "ammoType": "s", "ammoGame": "s", "calibre": "f", "damageKind": "s", "damagePart": "s",
    "damagePartGame": "s", "matchedBy": "s", "healthMax": "f", "toX": "f", "toY": "f", "toZ": "f", "gun": "i",
    "gunId": "i", "turretYaw": "f", "turretPitch": "f", "how": "s", "aimYaw": "f", "damageGroup": "l",
    "groupDamage": "f", "groupShells": "i", "fireId": "l", "floodId": "l", "firePart": "s", "floodPart": "s",
    "fireLocalX": "f", "fireLocalY": "f", "fireLocalZ": "f", "floodLocalX": "f", "floodLocalY": "f",
    "floodLocalZ": "f", "moduleState": "s", "seconds": "f", "firePlace": "s", "floodPlace": "s", "ticks": "i",
    "split": "i", "unit": "s", "unitKind": "s", "unitType": "s", "killer": "l", "shotId": "l", "reasonGame": "s",
    "rangeName": "s", "inner": "f", "assumed": "s", "source": "s", "applied": "s",
}  # fmt: skip
COLUMNS.update(NAMED_COLUMNS)
HINTS["columns"]["extra"] += list(NAMED_COLUMNS)

#: Aim and dispersion (`aiming`, docs/aim.md): on `shot` and `impact` rows the volley and the shell's offset in the
#: dispersion ellipse; on one `salvo` row a volley its aim point (x, y, z), ellipse, target and verdict numbers.
AIM_COLUMNS = {
    "volley": "l", "aimH": "f", "aimV": "f", "shells": "i", "aimDistance": "f", "dispH": "f", "dispV": "f",
    "sigma": "f", "fall": "f", "unitMetres": "f", "ellipseSide": "f", "ellipseAlong": "f", "aimSideError": "f",
    "closeRange": "i", "targetHow": "s", "alsoNear": "s", "hitsOther": "i", "targetYaw": "f", "targetLength": "f",
    "aimSide": "f", "aimRange": "f", "leadX": "f", "leadZ": "f", "leadSide": "f", "leadRange": "f", "turnSide": "f",
    "turnRange": "f", "targetTurned": "i", "turnDegrees": "f", "speedChange": "f", "hits": "i", "hitsExpected": "f",
    "hitsBest": "f", "luckP": "f", "luckBelow": "f", "luckAt": "f", "luckRho": "f", "luckJudged": "i", "spreadP": "f", "endsSeen": "i", "stopped": "i",
    "targetSideSpeed": "f", "targetHeight": "f", "targetBeam": "f", "salvoHit": "i",
}  # fmt: skip
COLUMNS.update(AIM_COLUMNS)
HINTS["columns"]["extra"] += list(AIM_COLUMNS)

#: Near misses (`nearmiss`, docs/aim.md): one `nearmiss` row per shell and enemy ship it narrowly missed, at the
#: victim, the shooter in `other` (the schema every 3DHeat converter shares).
NEAR_COLUMNS = {
    "missKind": "s", "missRole": "s", "missDistance": "f", "missRight": "f", "missUp": "f", "missFwd": "f",
    "missPassUp": "f", "impactX": "f", "impactY": "f", "impactZ": "f", "missCalc": "i", "burst": "l",
    "missNear": "f", "missSplash": "i", "fromX": "f", "fromY": "f", "fromZ": "f",
}  # fmt: skip
COLUMNS.update(NEAR_COLUMNS)
HINTS["columns"]["extra"] += list(NEAR_COLUMNS)

#: What helped or hindered a ship's main battery (`influence`, docs/aim.md): the shape every converter shares.

#: The side of the map each row's team plays (docs/table.md): 1 or 2 by the spawn rule (`mapside`), 0 for none.
#: `team` is the recording player's view (ally, enemy); `mapSide` is the map's, the same in every battle.
COLUMNS.update({mapside.SIDE: "i", mapside.SIDE_FROM: "s"})
HINTS["columns"]["extra"] += [mapside.SIDE, mapside.SIDE_FROM]

#: The class letter in a ship's index name (`PASB018`: P, nation A, S, class B).
CLASSES = {"A": "aircraft carrier", "B": "battleship", "C": "cruiser", "D": "destroyer", "S": "submarine"}

FRESH_SECONDS = 5.0

#: Who won, on every row (3DHeat's data-formats page), where the replay holds the results; and where a death or kill
#: row is not placed by a sample of that moment, how it was (`placed`).
COLUMNS.update(won="i", matchWon="i", round="i", roundEndReason="s", placed="s")
HINTS["columns"]["extra"] += ["won", "matchWon", "round", "roundEndReason", "placed"]

#: What each ship was ordered (`battle`): on `position` rows its rudder (degrees, right positive), its engine
#: (tenths of full power, astern negative) and whether it was detected; a `smoke` row's screen.
COLUMNS.update(rudder="f", throttle="i", detected="i", smokeId="l")
HINTS["columns"]["extra"] += ["rudder", "throttle", "detected", "smokeId"]

#: How a battle ended, by the results' number (`commonList[4]`), in 3DHeat's words. Checked on 66 battles: 1 always
#: with one side sunk to the last ship, 9 at the full 20 minutes, 12 and 13 before that with ships left on both sides
#: (points: 13 in most, 12 also in arms race).
END_REASONS = {1: "elimination", 9: "time", 12: "objective", 13: "objective"}


@dataclass
class Match:
    name: str
    map: str
    rows: dict[str, list] = field(default_factory=lambda: {c: [] for c in COLUMNS})
    summary: dict[str, Any] = field(default_factory=dict)
    #: The sidecar `<match>.messages.parquet`: everything not held whole by the table and the summary (Arrow).
    messages: Any = None
    #: The sidecar `<match>.objectives.parquet`: the capture zones over time (Arrow); None without any.
    objectives: Any = None
    #: The sidecar `<match>.influences.parquet`: what helped or hindered each ship's guns (Arrow); None without any.
    influences: Any = None

    def add(self, **row: Any) -> None:
        for c in COLUMNS:
            self.rows[c].append(row.get(c))


# ---------------------------------------------------------------- the pickles


class _Placeholder:
    """What every class a pickle names becomes: it keeps its arguments and does nothing."""

    def __init__(self, *args: Any, **kw: Any) -> None:
        self.args = args

    def __setstate__(self, state: Any) -> None:
        self.state = state


class _PlainUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> Any:  # noqa: ARG002 - nothing is ever looked up
        return _Placeholder


def unpickle(buf: bytes) -> Any:
    """A pickle from a replay, as plain data only. Raises on anything that is not a pickle."""
    return _PlainUnpickler(io.BytesIO(buf), encoding="latin1").load()


def _records(obj: Any) -> list[list[tuple[int, Any]]] | None:
    """A list of player records: each a list of (key number, value)."""
    if not isinstance(obj, list) or not obj:
        return None
    for rec in obj:
        if not isinstance(rec, list) or not rec:
            return None
        for kv in rec:
            if not (isinstance(kv, tuple) and len(kv) == 2 and isinstance(kv[0], int)):
                return None
    return obj


def player_records(calls: list[bw.Call]) -> list[tuple[list[list[tuple[int, Any]]], bw.Call]]:
    """Every pickled list of player records in the calls, each with the call it came in."""
    found: list[tuple[list[list[tuple[int, Any]]], bw.Call]] = []
    for c in calls:
        if len(c.args) < 32 or b"\x80\x02" not in c.args:
            continue
        at = 0
        while True:
            at = c.args.find(b"\x80\x02", at)
            if at < 0:
                break
            try:
                recs = _records(unpickle(c.args[at:]))
            except Exception:  # noqa: BLE001 - most hits are not pickles
                recs = None
            at += 2
            if recs:
                found.append((recs, c))
    return found


def _key_for(records: list[list[tuple[int, Any]]], values: set) -> int | None:
    """The key number whose values are most often in `values`."""
    counts: dict[int, int] = {}
    for rec in records:
        for k, v in rec:
            if isinstance(v, (int, str)) and not isinstance(v, bool) and v in values:
                counts[k] = counts.get(k, 0) + 1
    return max(counts, key=lambda k: counts[k]) if counts else None


# ------------------------------------------------------------------ the match


def ship_class(index_name: str) -> str:
    """`PASB018-Iowa-1944` -> "battleship"; "ship" when the name does not say."""
    head = index_name.split("-")[0]
    return CLASSES.get(head[3:4], "ship") if len(head) >= 4 and head[0] == "P" and head[2] == "S" else "ship"


def read(buf: bytes | bw.Replay, name: str = "replay", ship_names: dict[str, str] | None = None, defs: Any = None,
         params: pm.Params | None = None) -> Match:
    """
    A replay (its bytes, or taken apart already: `again`) as a match. `name` is used when no match id is found;
    `ship_names` maps a roster `shipId` to a name, where the caller has one.
    `defs` the game's entity definitions for the replay's build (`entitydefs`),
    `params` the game's parameters (`params`), where the caller has them: with
    them the turret, hit, fire, flood and module rows (`events`).
    """
    rep = buf if isinstance(buf, bw.Replay) else bw.read_replay(buf, KEY)
    head = rep.header
    if not head:
        raise ValueError("the replay has no readable header")
    roster = [v for v in head.get("vehicles") or [] if isinstance(v, dict)]
    me = str(head.get("playerName") or "")
    map_id = str(head.get("mapName") or "unknown")
    ship_names = ship_names or {}

    idx = bw.index(rep.stream)
    pos_kind = bw.find_position_type(rep.stream, idx)
    all_tracks = bw.tracks(rep.stream, pos_kind, idx) if pos_kind is not None else {}
    calls = bw.calls(rep.stream, bw.call_types(rep.stream, idx), idx)

    # Which entity is which player: from the pickled records.
    names = {str(v.get("name")) for v in roster if v.get("name")}
    by_entity: dict[int, dict[str, Any]] = {}
    states_call = None
    for recs, call in player_records(calls):
        name_key = _key_for(recs, names)
        entity_key = _key_for(recs, set(all_tracks))
        if name_key is None or entity_key is None:
            continue  # not the roster: a later partial update, say
        states_call = states_call or call
        for rec in recs:
            d = dict(rec)
            n, e = d.get(name_key), d.get(entity_key)
            if isinstance(n, str) and isinstance(e, int) and not isinstance(e, bool):
                by_entity[e] = {"name": n, "record": {str(k): bw.plain(x) for k, x in rec}}
    by_name = {str(v.get("name")): v for v in roster}
    avatar = states_call.entity if states_call else None
    match_id = name
    if states_call and len(states_call.args) >= 8:
        (arena,) = struct.unpack_from("<q", states_call.args, 0)
        if arena > 0:
            match_id = str(arena)
    m = Match(name=match_id, map=map_id)
    influences: list[dict[str, Any]] = []  # the side file `<match>.influences.parquet`
    influences_read = False  # read with the game's parameters: the side file is written, empty too

    def who(entity: int) -> dict[str, Any]:
        n = by_entity.get(entity, {}).get("name")
        v = by_name.get(n or "", {})
        own = bool(me) and n == me
        ship = str(v.get("shipId") or "")
        vehicle = str(head.get("playerVehicle") or ship) if own else ship_names.get(ship, ship)
        return {
            "player": n or f"entity {entity}",
            "team": {0: "ally", 1: "ally", 2: "enemy"}.get(v.get("relation"), ""),
            "vehicle": vehicle,
            "type": ship_class(vehicle),
            "own": 1 if own else 0,
            "entity": entity,
        }

    tracks = {e: t for e, t in all_tracks.items() if e in by_entity}
    own_entity = next((e for e, d in by_entity.items() if d["name"] == me), None)
    own_kind = None
    if own_entity is not None and own_entity not in tracks:
        own_kind, own = bw.own_track(rep.stream, own_entity, idx)
        if own is not None:
            tracks[own_entity] = own
    # Ships lie perfectly still in the countdown and gather way slowly, and a world unit is 15 m or more:
    # the first twentieth of a unit is the start.
    start = bw.battle_start(tracks, threshold=0.05)

    # Ships sunk: the call (victim, killer, cause) on the player's avatar, found by its shape.
    deaths: dict[int, tuple[float, int, int]] = {}
    death_method = None
    ships = set(by_entity)
    candidates: dict[tuple[int, int], list[bw.Call]] = {}
    for c in calls:
        if c.entity == avatar and len(c.args) == 12:
            candidates.setdefault((c.type, c.method), []).append(c)
    best: list[tuple[float, int, int]] = []
    best_victims: list[int] = []
    for method, cs in candidates.items():
        rows = [struct.unpack("<III", c.args) for c in cs]
        victims = [r[0] for r in rows]
        if (
            all(v in ships for v in victims)
            and len(set(victims)) == len(victims)
            and all(k in ships or k == 0 for _, k, _ in rows)
            and all(r < 256 for _, _, r in rows)
            and len(rows) > len(best)
        ):
            best = [(c.time, k, r) for c, (_, k, r) in zip(cs, rows)]
            best_victims = victims
            death_method = list(method)
    for victim, (t, k, r) in zip(best_victims, best):
        deaths[victim] = (t, k, r)

    seen_at: dict[int, list] = {}  # when and where each ship was seen, on the minimap too (`_minimap_rows`)
    in_table: set[int] = set()  # the position packets that are rows (by offset), for the completeness count
    for e, t in sorted(tracks.items()):
        w = who(e)
        end = deaths[e][0] if e in deaths else math.inf
        keep = t.time <= end
        in_table.update(t.offset[keep].tolist())
        for tt, x, y, z, yaw, pitch, roll in zip(t.time[keep], t.x[keep], t.y[keep], t.z[keep], t.yaw[keep],
                                                 t.pitch[keep], t.roll[keep]):
            m.add(match=match_id, map=map_id, time=float(tt), battleTime=_bt(tt, start), event="position",
                  x=x, y=y, z=z, dirX=math.sin(yaw), dirY=0.0, dirZ=math.cos(yaw), pitch=pitch, roll=roll, **w)

    # Everything else in the stream: damage, health, shells, torpedoes, where shells ended, chat, pickles.
    dec = st.decode(rep.stream, idx, set(by_entity), avatar)
    named = nm.decode(calls, set(by_entity), avatar, defs) if defs is not None else None
    if named is not None and nm.agrees(named, dec):
        for k in ("damage", "health", "salvoes", "ended"):
            setattr(dec, k, getattr(named.dec, k))
        dec.found["named"] = named.dec.found["named"]
    else:
        if named is not None:
            dec.found["named"] = {"refused": "the definitions do not fit this replay", **named.dec.found["named"]}
        named = None
    ship_id = {e: by_name.get(d["name"], {}).get("shipId") for e, d in by_entity.items()}

    def ship_params(e: int | None) -> pm.Ship | None:
        sid = ship_id.get(e) if e is not None else None
        return params.ships.get(int(sid)) if params is not None and sid else None

    def where(e: int | None, t: float) -> tuple[float, float, float] | None:
        i = _fresh(tracks.get(e), t) if e is not None else None
        if i is None:
            return None
        tr = tracks[e]
        return float(tr.x[i]), float(tr.y[i]), float(tr.z[i])

    def near(e: int, t: float) -> tuple[float, float, float] | None:
        """Where the ship was at `t`, or at its nearest position packet when it was out of sight then."""
        got = where(e, t)
        tr = tracks.get(e)
        if got is not None or tr is None or not len(tr.time):
            return got
        i = min(max(int(np.searchsorted(tr.time, t)), 0), len(tr.time) - 1)
        if i > 0 and abs(float(tr.time[i - 1]) - t) < abs(float(tr.time[i]) - t):
            i -= 1
        return float(tr.x[i]), float(tr.y[i]), float(tr.z[i])

    def label(e: int | None) -> str | None:
        return who(e)["player"] if e is not None and e in by_entity else None

    def add(event: str, t: float, e: int | None, pos: tuple[float, float, float] | None, **kw: Any) -> None:
        if pos is None:
            return
        w = who(e) if e is not None and e in by_entity else {"player": "", "team": "", "vehicle": "", "type": "",
                                                              "own": 0}
        m.add(match=match_id, map=map_id, time=t, battleTime=_bt(t, start), event=event, x=pos[0], y=pos[1],
              z=pos[2], **{**w, **kw})

    def health_at(e: int, t: float) -> float | None:
        if e not in dec.health:
            return None
        ht, hv = dec.health[e]
        i = int(np.searchsorted(ht, t + 0.2, side="right")) - 1
        return float(hv[i]) if i >= 0 else None

    def ammo(owner: int, pid: int, kind: str) -> dict[str, Any]:
        """A shell's or torpedo's weapon and ammunition, from the parameters where there are some."""
        a = params.ammo.get(pid) if params is not None else None
        sp = ship_params(owner)
        weapon = (sp.ammo.get(pid) if sp else None) or ("torpedo" if kind == "torpedo" else None)
        if weapon is None and a is not None:
            weapon = "aircraft" if a.kind in ("bomb", "rocket") else None
        if who(owner)["type"] == "aircraft carrier" and weapon in (None, "torpedo") and (sp is None or pid not in sp.ammo):
            weapon = "aircraft"
        out: dict[str, Any] = {"weapon": weapon or "unknown"}
        if a is not None:
            out.update(ammoType=a.kind, ammoGame=a.game, calibre=a.calibre)
        elif kind == "torpedo":
            out["ammoType"] = "torpedo"
        return out

    # Main-battery volleys and each shell's place in its dispersion ellipse (`aiming`).
    aim = _Aim(params, ship_id) if params is not None else None
    vol = aim.group(dec.salvoes, lambda o, pid: ammo(o, pid, "shell").get("weapon")) if aim is not None else {}

    shots_by: dict[tuple[int, int], list[tuple[float, dict[str, Any]]]] = {}
    for j, sv in enumerate(dec.salvoes):
        for k, sh in enumerate(sv.items):
            about = ammo(sv.owner, sv.params, sv.kind)
            place = vol.get((j, k), {})
            if sh.shot_id is not None:
                shots_by.setdefault((sv.owner, sh.shot_id), []).append(
                    (sv.time, {**about, "shot": sv.salvo, **({"volley": place["volley"]} if place else {})}))
            extra = dict(toX=sh.to[0], toY=sh.to[1], toZ=sh.to[2]) if sh.to else {}
            add("shot" if sv.kind == "shell" else "torpedo", sv.time, sv.owner, sh.pos, value=sh.speed, shot=sv.salvo,
                params=sv.params, dirX=sh.dir[0], dirY=sh.dir[1], dirZ=sh.dir[2], shotId=sh.shot_id, **extra,
                **place, **about)

    if named is not None:
        # Bombs, rockets and depth charges end as shells do (their numbers in `receiveShotKills`).
        for t, owner, pid, kind, items, _fall in named.drops:
            about = {**ammo(owner, pid, "shell"), "weapon": "aircraft" if kind != "depth_charge" else "depth_charge"}
            for sid, _p in items:
                shots_by.setdefault((owner, sid), []).append((t, about))

    def shot_of(owner: int, sid: int | None, t: float) -> dict[str, Any]:
        best = None
        for st_, about in shots_by.get((owner, sid), []) if sid is not None else []:
            if st_ <= t + 0.05:
                best = about
        return best or {}

    impacts: list[ev.Impact] = []
    for e in dec.ended:
        for k, p in enumerate(e.points):
            sid = e.shots[k] if k < len(e.shots) else None
            about = shot_of(e.owner, sid, e.time)
            row: dict[str, Any] = dict(reason=str(e.hit_type), shotId=sid, **about)
            struck = ship_struck(e, p, tracks, by_entity)
            ship = local = None
            if struck is not None:
                ship, local = struck
                sp = ship_params(ship)
                row.update(other=label(ship), otherVehicle=who(ship)["vehicle"], otherType=who(ship)["type"],
                           hitLocalX=local[0], hitLocalY=local[1], hitLocalZ=local[2],
                           damageKind=ev.hit_kind(e.hit_type, about.get("ammoType"), about.get("ammoGame")),
                           damagePart="citadel" if e.hit_type == ev.CITADEL else ev.section(
                               local[0], sp.length if sp else None))
                if named is not None:
                    row["matchedBy"] = "none"
            impacts.append(ev.Impact(row, e.time, e.owner, ship, e.hit_type, about.get("weapon", "unknown"),
                                     about.get("ammoType"), row.get("damageKind"), local, place=p))
    near_tally: dict[str, int] = {}
    if aim is not None and aim.volleys:
        ended_at = {(i.owner, int(i.row["shotId"])): (i.time, i.hit_type, i.ship, i.place) for i in impacts
                    if i.row.get("shotId") is not None}
        impact_of = {(i.owner, int(i.row["shotId"])): i for i in impacts if i.row.get("shotId") is not None}
        ships_now = {e: aim.ship(e, who(e)["team"], tracks.get(e)) for e in by_entity}
        ships_now = {e: s_ for e, s_ in ships_now.items() if s_ is not None}
        dead_at = {v: d[0] for v, d in deaths.items()}
        for vi, vo in enumerate(aim.volleys):
            res = aim.analyse(vo, ships_now, ended_at, dead_at)
            if res is None:
                continue
            tgt, also = res.pop("target", None), res.pop("alsoNear", None)
            for sid in res.pop("hitShots", None) or ():
                imp = impact_of.get((vo.owner, sid))
                if imp is not None:
                    _volley_hit(imp, tgt, label, who)
            aimed = (res.pop("x"), res.pop("y"), res.pop("z"))
            add("salvo", vo.time, vo.owner, aimed, volley=vi, params=vo.params, shot=vo.shells[0].salvo,
                alsoNear=label(also), **({"other": label(tgt), "otherVehicle": who(tgt)["vehicle"],
                                          "otherType": who(tgt)["type"]} if tgt is not None else {}),
                **res, **ammo(vo.owner, vo.params, "shell"))
            # Each shell's near misses on the shooter's enemies (its target and bystanders).
            shell_about = ammo(vo.owner, vo.params, "shell")
            for r in aim.near(vo, res, ships_now, ended_at, tgt, dead_at, near_tally):
                victim, place = r.pop("victim"), r.pop("at")
                add("nearmiss", r.pop("time"), victim, place, other=label(vo.owner), otherVehicle=who(vo.owner)["vehicle"],
                    otherType=who(vo.owner)["type"], volley=vi, burst=vi, **r, **shell_about)
    burning: list[ev.Burn] = []
    kinds: list[list[dict[str, Any]]] = [[{"value": d}] for _, _, _, d in dec.damage]
    uses: list[tuple[float, int, str, float]] = []
    ranges_of: dict[int, dict[str, rg.Range]] = {}
    fitted_from_replay = 0
    creates = rg.vehicle_creates(rep.stream, idx, defs) if named is not None else []
    if named is not None:
        # A ship coming (back) into view brings its whole state, its fires and floods with it.
        for t, e, props in creates:
            if e in by_entity and isinstance(props.get("burningFlags"), int):
                named.burning[e].append((t, int(props["burningFlags"])))
        for v in named.burning.values():
            v.sort(key=lambda x: x[0])
    if named is not None and params is not None and params.table:
        # Each ship as fitted (the entity-create packet), its ranges, and its consumables over the battle.
        table = rg.Table(params.table)
        fits: dict[int, rg.Loadout | None] = {}
        for _t, e, props in creates:
            if e in by_entity and fits.get(e) is None:
                fits[e] = rg.loadout(props)
        fitted_from_replay = sum(v is not None for v in fits.values())
        fitted = [(rg.fitted_consumables(args[0]), table.kinds_of(fits[e]))
                  for _t, e, name, args in named.consumables if name == "setConsumables" and fits.get(e) is not None]
        uses = rg.consumable_uses(named.consumables, rg.consumable_kinds(fitted))
        for e in by_entity:
            sid = ship_id.get(e)
            ranges_of[e] = rg.ship_ranges(table, fits.get(e), int(sid) if sid else None)
    if named is not None:
        repairs: dict[int, list[tuple[float, float]]] = {}
        for t, e, kind, until in uses:
            if kind == "crashCrew":
                repairs.setdefault(e, []).append((t, until))
        # A ship's state (its fires and floods) comes only while it is in this client's view: position packets.
        def unseen(e: int, t: float) -> bool:
            times = tracks[e].time if e in tracks else None
            if times is None or not len(times):
                return True
            i = int(np.searchsorted(times, t - 0.05)) - 1
            return i < 0 or t - float(times[i]) > LOST_SECONDS

        burning = ev.burns(named, ship_params, impacts, repairs, {v: d[0] for v, d in deaths.items()}, unseen)
        kinds = ev.classify(dec, named, impacts, burning, own_entity, ship_params,
                            lambda e: who(e)["type"] == "aircraft carrier" if e in by_entity else False)
        ev.burn_damage(burning, kinds)
        for parts in kinds:
            for part in parts:
                if part.pop("burnIds", None):
                    part["split"] = 1
    for i in impacts:
        add("impact", i.time, i.owner, i.place, **i.row)

    def full(e: int) -> float | None:
        return named.max_health.get(e) if named is not None else None

    for (t, victim, attacker, dmg), parts in zip(dec.damage, kinds):
        # One row per part of the booking (the game's one number, or the recording player's own shells and the
        # fire or flood tick booked with them); `health` after the whole booking.
        for part in parts:
            about = dict(health=health_at(victim, t), healthMax=full(victim), **part)
            add("hurt", t, victim, where(victim, t), other=label(attacker), **about)
            if attacker != victim:
                add("damage", t, attacker, where(attacker, t), other=label(victim), **about)
    events_found: dict[str, Any] = {}
    if named is not None:
        last_time = max((float(t.time[-1]) for t in tracks.values() if len(t.time)), default=0.0)
        for b in burning:
            word = "flood" if b.flood else "fire"
            sp = ship_params(b.ship) or pm.Ship()
            local, place = ev.burn_place(b, sp.length)
            c = b.cause
            about = {f"{word}Id": b.id, f"{word}Part": b.compartment, f"{word}Place": place,
                     **{f"{word}Local{k}": v for k, v in zip("XYZ", local)},
                     "damagePart": b.compartment, "damagePartGame": f"{word} zone {b.zone + 1}",
                     "damageKind": "flooding" if b.flood else "fire", "other": label(b.attacker),
                     "weapon": c.weapon if c else "unknown", "ammoType": c.ammo if c else None,
                     "ammoGame": c.row.get("ammoGame") if c else None, "calibre": c.row.get("calibre") if c else None}
            add(f"{word}_on", b.start, b.ship, near(b.ship, b.start), how="seen" if b.start_seen else "out_of_sight",
                **about)
            end = b.end if b.end < math.inf else max(last_time, b.start)
            add(f"{word}_off", end, b.ship, near(b.ship, end), reason=b.ended,
                how="seen" if b.end_seen and b.ended != "battle_end" else "out_of_sight" if not b.end_seen else "end",
                value=round(b.damage, 1), ticks=b.ticks, split=0 if b.exact else 1, seconds=round(end - b.start, 2),
                **about)
        for mo, what in ev.modules(named):
            add("module", mo.time, mo.entity, where(mo.entity, mo.time), damagePart=ev.part_of_module(mo.id),
                damagePartGame=str(mo.id), gunId=mo.id % 1000 if mo.id // 1000 in (1, 2, 9, 12, 15) else None,
                moduleState=what, value=round(mo.health, 4), seconds=mo.repair if what == "out" else None)
        for e, aims in named.aims.items():
            for t, raw in aims:
                bearing, dist = nm.aim(raw)
                add("aim", t, e, where(e, t), dirX=math.sin(bearing), dirY=0.0, dirZ=math.cos(bearing),
                    aimYaw=round(bearing, 4), value=round(dist, 1))

        def heading(e: int, t: float) -> float | None:
            i = _fresh(tracks.get(e), t)
            return float(tracks[e].yaw[i]) if i is not None else None

        ship_guns = {e: {w: params.ship_guns(int(ship_id[e]), w) for w in pm.WEAPONS} for e in by_entity if ship_params(e)}
        # Each shell of the main and secondary guns: the gun it left and where it was aimed, as seen from the gun
        # (a shell first seen in flight: from the ship).
        fired: list[ev.Fired] = []
        for sv in dec.salvoes:
            sp = ship_params(sv.owner)
            word = sp.ammo.get(sv.params) if sp else None
            if sv.kind != "shell" or word not in ("main_gun", "secondary_gun") or sv.owner not in tracks:
                continue
            weapon = pm.MAIN if word == "main_gun" else pm.SECONDARY
            i = _fresh(tracks[sv.owner], sv.time)
            if i is None:
                continue
            tr = tracks[sv.owner]
            seen: set[int | None] = set()
            for sh in sv.items:
                gun = sh.gun if sh.gun is not None and sh.gun[0] == weapon else None
                gid = gun[1] if gun else None
                if sh.to is None or gid in seen:
                    continue
                seen.add(gid)
                at = sh.pos if gun else (float(tr.x[i]), 0.0, float(tr.z[i]))
                fired.append(ev.Fired(sv.time, sv.owner, weapon, gid, math.atan2(sh.to[0] - at[0], sh.to[2] - at[2]),
                                      math.asin(max(-1.0, min(1.0, sh.dir[1]))) if gun else None))
        events_found["turret"] = ev.turrets(named, ship_guns, heading,
                                            lambda t, e, **kw: add("turret", t, e, where(e, t), **kw),
                                            set(by_entity), fired)
        events_found["gunfire"] = ev.gunfire(named, lambda t, e, **kw: add("gunfire", t, e, where(e, t), **kw), ship_guns)
        events_found["fires"] = sum(not b.flood for b in burning)
        events_found["floods"] = sum(b.flood for b in burning)
        events_found["burnEnds"] = dict(Counter(f"{'flood' if b.flood else 'fire'}:{b.ended}" for b in burning))
        events_found["burnsWithCause"] = sum(b.cause is not None for b in burning)
        events_found["burnsWithDamage"] = sum(b.ticks > 0 for b in burning)
        events_found["burnsSeen"] = sum(b.start_seen and b.end_seen for b in burning)
        events_found["burnOtherBits"] = named.counts.get("burnOtherBits", 0)

        def about_ammo(owner: int, pid: int) -> dict[str, Any]:
            return ammo(owner, pid, "torpedo")

        def reach(pid: int) -> float | None:
            a = params.ammo.get(pid) if params is not None else None
            return a.reach if a is not None else None

        events_found["aircraft"] = un.aircraft(named, params.planes if params is not None else {}, add)
        events_found["torpedoUnits"] = un.torpedoes(dec, named, reach, add, about_ammo)
        events_found["drops"] = un.drops(named, add, lambda o, pid: ammo(o, pid, "shell"))
        events_found["minimap"] = _minimap_rows(named, tracks, set(by_entity), deaths, add, seen_at)
        # Ranges: one row per ship and range when it is first seen; consumables as they are used.
        first = {e: float(t.time[0]) for e, t in tracks.items() if len(t.time)}
        for e, rs in ranges_of.items():
            t0 = first.get(e)
            if t0 is None:
                continue
            for key, r in rs.items():
                add("range", t0, e, where(e, t0), rangeName=key, value=round(r.metres, 1), inner=r.inner,
                    seconds=r.seconds, assumed=r.assumed or None, source=r.source, applied=r.applied or None)
        for t, e, kind, until in uses:
            add("consumable", t, e, where(e, t), reason=kind, seconds=round(until - t, 2))
        changes = rg.range_changes(uses, ranges_of)
        for t, e, key, metres, until in changes:
            add("range_on", t, e, where(e, t), rangeName=key, value=round(metres, 1), seconds=round(until - t, 2))
        events_found["ranges"] = {"ships": sum(bool(v) for v in ranges_of.values()), "fittedFromReplay":
                                  fitted_from_replay, "assumed": sum(bool(r.assumed) for v in ranges_of.values()
                                                                     for r in v.values()),
                                  "values": sum(len(v) for v in ranges_of.values()), "consumableUses": len(uses),
                                  "rangeChanges": len(changes)}
        if params is not None and params.table:
            # What helped or hindered each ship's main battery (`influence`, docs/aim.md).
            def class_of_ship(e: int) -> str:
                lo = fits.get(e)
                entry = table.get(lo.ship) if lo is not None else None
                return str(((entry or {}).get("typeinfo") or {}).get("species") or "")

            # In the side file `<match>.influences.parquet`, never in the table: they are no events to count or heat.
            def keep(t: float, e: int, **kw: Any) -> None:
                w = who(e) if e in by_entity else {"player": "", "team": "", "vehicle": "", "entity": e}
                influences.append({"match": match_id, "map": map_id, "time": t, "battleTime": _bt(t, start),
                                   "event": infl.EVENT, "entity": e, "player": w["player"], "team": w["team"],
                                   "vehicle": w["vehicle"], **kw})

            from . import buffs as bf

            influences_read = True
            had = bf.read(rep.stream, idx, defs, creates, [c for c in calls if c.type == 7])
            events_found["influences"] = infl.rows(table, fits, class_of_ship, uses, first,
                                                   float(start) if start is not None else 0.0, keep, had)
            events_found["buffs"] = len(had)
            if named is not None:
                events_found["influences"] += infl.turret_rows(ev.modules(named), keep)
            vehicle = defs.entities.get("Vehicle") if defs is not None else None
            if vehicle is not None:
                tp = vehicle.prop("triggeredSkillsData")
                values = infl.trigger_values(creates, [c for c in calls if c.type == 7 and c.entity in fits], tp,
                                             vehicle.properties[tp][1] if tp is not None else None)
                events_found["triggered"] = infl.triggered_rows(table, fits, class_of_ship, values, keep)
                events_found["influences"] += events_found["triggered"]
        links = Counter(k.get("matchedBy") for parts in kinds for k in parts)
        on_ship = [i for i in impacts if i.ship is not None]
        events_found["damageLinks"] = {
            "bookings": len(kinds), "parts": sum(len(p) for p in kinds), **{str(k): v for k, v in sorted(links.items())},
            "impactsOnShips": len(on_ship),
            "impactsWithDamage": sum(i.row.get("matchedBy") in ("exact", "time+attacker") for i in on_ship),
            "impactsInGroups": sum(i.row.get("matchedBy") == "group" for i in on_ship)}
    account = {v.get("id"): str(v.get("name")) for v in roster}
    entity_of_name = {d["name"]: e for e, d in by_entity.items()}
    chat = []
    # The sender is a ship, an account, or (older clients) another of the ids in the player's record.
    in_record = {}
    for e, d in by_entity.items():
        for v in d["record"].values():
            if isinstance(v, int) and not isinstance(v, bool) and v > 1000:
                in_record.setdefault(v, e)
    for t, sender, channel, line, extra in dec.chat:
        e = sender if sender in by_entity else entity_of_name.get(account.get(sender, "")) or in_record.get(sender)
        chat.append({"time": round(t, 2), "sender": label(e) or account.get(sender) or sender, "channel": channel,
                     "text": line, "extra": extra or None})
        add("chat", t, e, where(e, t), text=line, reason=channel)

    # What was fought over, and what the ships were ordered (`battle`).
    fought, sides = None, {}
    if named is not None:
        fought = bt.read(rep.stream, idx, calls, defs)
        sides = bt.teams(creates, lambda e: who(e)["team"] if e in by_entity else "")
        ends = float(idx["time"].max()) if len(idx) else 0.0
        zones, zone_rows = bt.objectives(fought, sides)
        m.objectives = bt.objectives_table(zone_rows) if zone_rows else None
        bt.fill(m.rows, bt.held(calls, ships, defs, creates, fought.read))
        events_found["battle"] = {**fought.counts, "zones": len(zones), "zoneChanges": len(zone_rows),
                                  "smoke": bt.smoke_rows(fought, ends, uses, near, add),
                                  "repairs": bt.repairs(dec.health, uses, near, add),
                                  "commands": bt.commands(calls, avatar, defs, lambda a: a if a in by_entity else
                                                          entity_of_name.get(account.get(a, "")) or in_record.get(a),
                                                          ships, label, near, add, fought.read)}
        m.summary = {"objectives": zones, "ownerLabels": {"1": "ally", "2": "enemy"},
                     "score": bt.score(fought, sides), "scoreRules": bw.plain(fought.rules),
                     "powerUps": bt.power_ups(fought, bt.power_up_names(params.table if params is not None else None),
                                              label, near, add)}

    def last_seen(e: int, t: float) -> tuple[float, float, float] | None:
        """Where a ship was last seen by `t`, on the minimap too; else where it was first seen after."""
        tr = tracks.get(e)
        times = seen_at.get(e) or ([] if tr is None else [(float(a), (float(x), float(y), float(z))) for a, x, y, z in
                                                          zip(tr.time, tr.x, tr.y, tr.z)])
        before = [p for a, p in times if a <= t + 0.5]
        return before[-1] if before else times[0][1] if times else None

    kills = []
    for victim, (t, killer, cause) in sorted(deaths.items(), key=lambda kv: kv[1][0]):
        vw = who(victim)
        kw = who(killer) if killer in ships else None
        kill: dict[str, Any] = {"time": round(t, 2), "victim": vw["player"], "killer": kw["player"] if kw else None,
                                "reason": cause}
        i = _fresh(tracks.get(victim), t)
        if i is not None:
            vt = tracks[victim]
            kill.update(x=float(vt.x[i]), y=float(vt.y[i]), z=float(vt.z[i]))
            m.add(match=match_id, map=map_id, time=t, battleTime=_bt(t, start), event="death",
                  x=vt.x[i], y=vt.y[i], z=vt.z[i], other=kill["killer"], reason=str(cause), **vw)
        elif (at := last_seen(victim, t)) is not None:
            # Sunk out of sight: still a death, where the ship was last seen.
            kill.update(x=at[0], y=at[1], z=at[2], placed="last sample")
            add("death", t, victim, at, other=kill["killer"], reason=str(cause), placed="last sample")
        k = _fresh(tracks.get(killer), t) if kw and killer != victim else None
        if k is not None:
            kt = tracks[killer]
            m.add(match=match_id, map=map_id, time=t, battleTime=_bt(t, start), event="kill",
                  x=kt.x[k], y=kt.y[k], z=kt.z[k], other=vw["player"], reason=str(cause), **kw)
        elif kw and killer != victim and (at := last_seen(killer, t)) is not None:
            add("kill", t, killer, at, other=vw["player"], reason=str(cause), placed="last sample")
        kills.append(kill)

    players = []
    entity_of = {d["name"]: e for e, d in by_entity.items()}
    for v in sorted(roster, key=lambda v: (v.get("relation", 9) == 2, str(v.get("name")))):
        e = entity_of.get(str(v.get("name")))
        w = who(e) if e is not None else {}
        t = tracks.get(e) if e is not None else None
        players.append({
            "name": v.get("name"),
            "team": {0: "ally", 1: "ally", 2: "enemy"}.get(v.get("relation"), ""),
            "relation": v.get("relation"),
            "shipId": v.get("shipId"),
            "vehicle": w.get("vehicle") or str(v.get("shipId") or ""),
            "tier": params.ships[int(v["shipId"])].tier if params is not None and int(v.get("shipId") or 0) in params.ships else None,
            "entity": e,
            "own": bool(me) and v.get("name") == me,
            "samples": int(len(t.time)) if t is not None else 0,
            "kills": sum(1 for _, k, _ in deaths.values() if k == e) if e is not None and deaths else None,
            "survived": (e not in deaths) if e is not None and death_method is not None else None,
            # What the recording client saw: its own team throughout, enemies while in range.
            "seen": None if e is None else {
                "damageDealt": round(sum(x for _, _, a, x in dec.damage if a == e), 1),
                "damageReceived": round(sum(x for _, vv, _, x in dec.damage if vv == e), 1),
                "shells": sum(len(sv.items) for sv in dec.salvoes if sv.owner == e and sv.kind == "shell"),
                "torpedoes": sum(len(sv.items) for sv in dec.salvoes if sv.owner == e and sv.kind == "torpedo"),
                "lastHealth": float(dec.health[e][1][-1]) if e in dec.health else None,
            },
            "header": v,
            "record": by_entity.get(e, {}).get("record") if e is not None else None,
        })  # fmt: skip
    battle_doc = m.summary
    m.summary = {
        "format": "heat3d-wows-match",
        "version": 2,
        "game": "World of Warships",
        "match": match_id,
        "map": map_id,
        "mapName": head.get("mapDisplayName"),
        "clientVersion": str(head.get("clientVersionFromExe") or "").replace(",", "."),
        "recorded": head.get("dateTime"),
        "player": me or None,
        "vehicle": head.get("playerVehicle"),
        "gameType": head.get("gameType"),
        "scenario": head.get("scenario"),
        "duration": head.get("duration"),
        "truncated": rep.truncated,
        "battleStart": round(start, 2) if start is not None else None,
        "recordingSeconds": round(float(idx["time"].max()), 2) if len(idx) else 0.0,
        "positionPacket": pos_kind,
        "ownPositionPacket": own_kind,
        "deathMethod": death_method,
        "hz": bw.rate({e: t for e, t in tracks.items() if e != own_entity}),
        "ownHz": bw.rate({own_entity: tracks[own_entity]}) if own_entity in tracks else None,
        "positions": int(sum(1 for e in m.rows["event"] if e == "position")),
        "units": "World of Warships world units (15 m by hull geometry, 30 m by the game's ranges); "
        "x east, y up (sea level 0), z north",
        "players": players,
        "kills": kills,
        "events": dict(sorted(Counter(e for e in m.rows["event"] if e != "position").items())),
        "decoded": dec.found,
        "named": events_found or None,
        "chat": chat,
        **battle_doc,
        "damageStats": [{"weapon": k[0], "kind": k[1], "count": v[0], "amount": v[1]}
                        for k, v in sorted((st.damage_stats(dec) or {}).items())],
        "avatarPickles": [{"time": round(t, 2), "method": mm, "value": bw.plain(v)} for t, mm, v in dec.pickles],
        # The header as the file has it, but for the roster (in each player's line), and the blocks after it.
        "header": {k: v for k, v in head.items() if k != "vehicles"},
        "moreBlocks": [bw.plain(b) for b in rep.blocks[1:]],
    }
    # Everything else, whole, in the sidecar; what became of each kind of item in `selfCheck.completeness`.
    led, entities, entity_check = kept.ledger(rep, idx, calls, dec, set(by_entity), avatar, pos_kind, in_table,
                                              death_method, states_call)
    if fought is not None:
        kept.by_name(led, calls, defs, {**named.read, **fought.read}, set(by_entity), avatar)
    check: dict[str, Any] = {"entities": entity_check}
    results = kept.results(led)
    m.summary["results"] = results
    if results is not None:
        # The results' own battle and players against the stream's and the header's.
        names = {str(v.get("name")) for v in roster}
        public = results.get("playersPublicInfo") if isinstance(results.get("playersPublicInfo"), dict) else {}
        check["results"] = {"arenaUniqueID": str(results.get("arenaUniqueID")) == match_id,
                            "playersInRoster": sum(isinstance(p, list) and len(p) > 1 and p[1] in names
                                                   for p in public.values()), "players": len(public)}
    said = bt.winner(fought, sides, END_REASONS) if fought is not None else None
    m.summary.update(outcome(m, results, said))
    if said is not None and results is not None and m.summary.get("winnerFrom") == "results":
        check["battleResultAgrees"] = said["winner"] == m.summary["winner"] and said["endReason"] == m.summary["endReason"]
    ids = None
    for i, raw in enumerate(rep.raw_blocks):
        if i and raw:
            ids = kept.block_ids(raw.decode("utf-8", "replace")) or ids
        if i == 0 or raw:
            led.block(i, False, "header" if i == 0 else "ids" if ids else "")
    if ids:
        # The last block's numbers as text: as JSON (moreBlocks) the battle's id loses its last digits.
        m.summary["blockIds"] = ids
        check["blockIds"] = {"arenaUniqueID": str(ids["arenaUniqueID"]) == match_id,
                             "account": ids["account"] == (results or {}).get("accountDBID") if results else None}
    version = sc.version(led)
    m.summary["streamVersion"] = version
    if version is not None:
        check["streamVersionAgrees"] = version.split(",")[:3] == m.summary["clientVersion"].split(".")[:3]
    m.summary["entities"] = entities
    m.messages, completeness = led.build(f"{slug(match_id)}.{sc.WHAT}.parquet")
    m.summary.setdefault("selfCheck", {}).update(completeness=completeness, **check)
    m.summary["selfCheck"]["mapSide"] = map_side(m.rows)
    # Written also when empty, where they were read: the file says nothing helped or hindered (3DHeat then says
    # "nothing affected this shot", not "this game's recordings hold nothing"). Without the game's parameters none.
    if influences or influences_read:
        m.influences = infl.table_of(influences)
        m.summary["selfCheck"]["influences"] = {
            **hinfl.check(influences, infl.NOT_RECORDED), "sidecar": f"{slug(match_id)}.influences.parquet",
            "count": len(influences), "format": infl.FORMAT.decode()}
    if aim is not None:
        m.summary["selfCheck"]["aim"] = {"nearAccuracy": nmiss.NEAR_ACCURACY_M, "nearMetres": nmiss.NEAR_M,
                                         "farMetres": nmiss.FAR_M, "nearMiss": dict(sorted(near_tally.items()))}
    return m


def outcome(m: Match, results: Any, said: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    Who won (`_results_outcome`); where the replay holds no results, what the battle itself said at its end (`said`,
    `battle.winner`). `winnerFrom` says which of the two it was.
    """
    out = _results_outcome(m, results)
    if out["winner"] is not None:
        return {**out, "winnerFrom": "results"}
    if said is None:
        return out
    won = [None if t not in ("ally", "enemy") or said["winner"] not in ("ally", "enemy") else int(t == said["winner"])
           for t in m.rows["team"]]
    m.rows["won"], m.rows["matchWon"] = won, list(won)
    m.rows["roundEndReason"] = [said["endReason"]] * len(won)
    return {**out, **said, "winnerFrom": "battle"}


def _results_outcome(m: Match, results: Any) -> dict[str, Any]:
    """
    Who won, from the results newer clients keep in the stream (they are there too when the player left early), written
    into the rows (`won`, `matchWon`, `roundEndReason`) and each player's line; returned is the document's `winner`
    (ally, enemy), `winnerTeam`, `endReason` and `battleSeconds`.

    `commonList[3]` is the winning team, `[4]` how, `[8]` the battle's seconds; a player's record has the account's name
    at 1, the team at 6, afloat at 21, the seconds lived at 22 and ships sunk at 32. Checked on 66 battles: every one of
    the 29 with one side sunk names the other as winner, afloat is what the stream's deaths say, ships sunk are its kills.
    """
    n = len(m.rows["event"])
    m.rows["round"] = [1] * n
    common, public = (results.get(k) if isinstance(results, dict) else None for k in ("commonList", "playersPublicInfo"))
    if not isinstance(common, list) or len(common) < 9 or not isinstance(public, dict):
        return {"winner": None}
    lines = {p["name"]: p for p in m.summary["players"]}
    side: dict[Any, set[str]] = {}
    for r in public.values():
        if isinstance(r, list) and len(r) > 32 and r[1] in lines and r[6] in (0, 1):
            side.setdefault(r[6], set()).add(lines[r[1]]["team"])
            if isinstance(r[21], bool):
                lines[r[1]]["results"] = {"team": r[6], "survived": r[21], "lifeTime": r[22], "kills": r[32]}
    out: dict[str, Any] = {"winner": None, "battleSeconds": common[8]}
    # The layout is the game's own and may move: the two teams must be exactly the roster's two sides.
    if sorted(side) != [0, 1] or any(len(v) != 1 for v in side.values()) or side[0] == side[1]:
        return out
    if common[3] not in side or isinstance(common[3], bool):
        return out
    winner = next(iter(side[common[3]]))
    reason = END_REASONS.get(common[4], "other")
    won = [None if t not in ("ally", "enemy") else int(t == winner) for t in m.rows["team"]]
    m.rows["won"], m.rows["matchWon"], m.rows["roundEndReason"] = won, list(won), [reason] * n
    return {**out, "winner": winner, "winnerTeam": common[3], "endReason": reason}


def map_side(rows: dict[str, list]) -> dict[str, Any]:
    """
    `mapSide` and `mapSideFrom` of every row by the spawn rule (`mapside`): where each team's ships first appear in
    the battle (their `position` rows only: a shell's, a torpedo's or an impact's row shows no spawn). Written into
    `rows`; returned is the match document's `selfCheck.mapSide`: rows per side and which team has each side.
    """
    east, south = mapside.world_ground(rows["x"], rows["y"], rows["z"], HINTS["axes"])
    spawn = [e == "position" for e in rows["event"]]
    side, fro = mapside.map_sides(rows["match"], rows["player"], rows["team"], east, south,
                                  np.array([np.nan if t is None else t for t in rows["time"]], dtype=np.float64),
                                  spawn_rows=spawn)
    rows[mapside.SIDE], rows[mapside.SIDE_FROM] = side.tolist(), fro
    teams: dict[str, set[str]] = {}
    for team, v in zip(rows["team"], rows[mapside.SIDE]):
        if v:
            teams.setdefault(str(v), set()).add(str(team))
    return {"rule": "spawn: where each team's ships first appear; side 1 the south (or west) team",
            "rows": {str(k): n for k, n in sorted(Counter(rows[mapside.SIDE]).items())},
            "teams": {k: sorted(v) for k, v in sorted(teams.items())}}


#: A ship with neither a position packet nor a minimap entry for this long is out of sight (`lost`).
LOST_SECONDS = 3.0


def _minimap_rows(n: nm.Named, tracks: dict[int, bw.Track], ships: set[int], deaths: dict, add: Any,
                  seen_at: dict[int, list]) -> dict[str, int]:
    """
    The minimap's ship positions where the ship has no position packet within `units.NEAR` seconds (`position`
    rows with `how` minimap: x and z on the minimap's 2.44-unit grid, y 0), and when each ship drops out of sight
    and comes back (`lost` at its last known place, `spotted`): no position of either kind for `LOST_SECONDS`.
    """
    by: dict[int, list[tuple[float, tuple[float, float, float]]]] = {}
    for t, e, packed in n.minimap:
        got = nm.minimap(packed)
        if got is not None and e in ships:  # a ship may be on the minimap only, never in a position packet
            by.setdefault(e, []).append((t, got))
    counts = {"positions": 0, "lost": 0, "spotted": 0}
    empty = bw.Track(*(np.zeros(0) for _ in range(5)))
    for e in sorted({*tracks, *by}):
        tr = tracks.get(e, empty)
        end = deaths[e][0] if e in deaths else math.inf
        seen = [(float(t), (float(x), float(y), float(z))) for t, x, y, z in zip(tr.time, tr.x, tr.y, tr.z)]
        for t, (x, z, yaw) in by.get(e, ()):
            if t > end:
                continue
            i = int(np.searchsorted(tr.time, t))
            near = min((abs(float(tr.time[j]) - t) for j in (i - 1, i) if 0 <= j < len(tr.time)), default=math.inf)
            if near > un.NEAR:
                add("position", t, e, (x, 0.0, z), how="minimap", dirX=math.sin(yaw), dirY=0.0, dirZ=math.cos(yaw))
                seen.append((t, (x, 0.0, z)))
                counts["positions"] += 1
        seen.sort(key=lambda s: s[0])
        seen_at[e] = seen
        for (t0, p0), (t1, p1) in zip(seen, seen[1:]):
            if t1 - t0 > LOST_SECONDS and t0 < end:
                add("lost", t0, e, p0, seconds=round(t1 - t0, 2))
                add("spotted", t1, e, p1, seconds=round(t1 - t0, 2))
                counts["lost"] += 1
                counts["spotted"] += 1
    return counts


#: Hit types of what ended off any ship (`events.OFF_SHIP`): every other ended on a ship.
NOT_A_SHIP = set(ev.OFF_SHIP)
#: How far from a ship's track point (world units) a shell's end still counts as on it: half a long ship and some.
SHIP_REACH = 6.0
#: Metres in a world unit, for a point on a ship (see the module's note on units).
SHIP_METRES = 15.0


def ship_struck(e: st.Ended, p: tuple[float, float, float], tracks: dict, by_entity: dict) -> tuple[int, tuple[float, float, float]] | None:
    """
    The ship a shell ended on, and the point in that ship's own frame in
    metres (x forward along its heading, y up from sea level, z to its
    right): the nearest ship but the shooter's, at most `SHIP_REACH` from
    the point, for a hit type that is not water or land. None otherwise.
    Checked on the four test replays: shells of the other hit types end 1-5
    units from a ship's track point (median 2-3), water and land 70-270.
    """
    if e.hit_type in NOT_A_SHIP:
        return None
    best: tuple[float, int, int] | None = None
    for ent, tr in tracks.items():
        if ent == e.owner or ent not in by_entity:
            continue
        i = tr.at(e.time)
        if i is None or e.time - float(tr.time[i]) > 3.0:
            continue
        d = math.hypot(float(tr.x[i]) - p[0], float(tr.z[i]) - p[2])
        if d <= SHIP_REACH and (best is None or d < best[0]):
            best = (d, ent, i)
    if best is None:
        return None
    _, ent, i = best
    tr = tracks[ent]
    yaw = float(tr.yaw[i])
    # Heading 0 faces +z (north) and grows towards +x (east): forward (sin, cos), right (cos, -sin) in x, z.
    dx, dz = p[0] - float(tr.x[i]), p[2] - float(tr.z[i])
    fwd = dx * math.sin(yaw) + dz * math.cos(yaw)
    right = dx * math.cos(yaw) - dz * math.sin(yaw)
    return ent, (fwd * SHIP_METRES, p[1] * SHIP_METRES, right * SHIP_METRES)


def _volley_hit(imp: ev.Impact, target: int | None, label, who) -> None:
    """
    Marks an impact as one of its volley's hits (`salvoHit`). A hit the reader could not place on a hull (struck
    far from the middle, or the target's position a little old) gets the target the volley's analysis found there,
    so the salvo's hit count and its impacts agree.
    """
    imp.row["salvoHit"] = 1
    if target is not None and not imp.row.get("otherVehicle"):
        imp.row.update(other=label(target), otherVehicle=who(target)["vehicle"], otherType=who(target)["type"],
                       damageKind=ev.hit_kind(imp.hit_type, imp.row.get("ammoType"), imp.row.get("ammoGame")))


def _fresh(track: bw.Track | None, t: float | None) -> int | None:
    """The sample of `track` that says where it was at `t`: the last one by then, if it is recent."""
    if track is None or t is None:
        return None
    i = track.at(t + 0.5)
    return i if i is not None and t - track.time[i] <= FRESH_SECONDS else None


def _bt(t: float, start: float | None) -> float | None:
    return float(t) - start if start is not None else None


def read_file(path: str | Path, ship_names: dict[str, str] | None = None, defs: Any = None,
              params: pm.Params | None = None) -> Match:
    p = Path(path)
    return read(p.read_bytes(), name=p.stem, ship_names=ship_names, defs=defs, params=params)


class _Aim:
    """The aim analysis's view of the game's parameters: each ship's dispersion and size, each shell's ballistics."""

    def __init__(self, params: Any, ship_id: dict[int, Any]):
        self.ship_id = ship_id
        self.by_id = {int(v["id"]): v for v in params.table.values() if isinstance(v, dict) and v.get("id")}
        self.volleys: list[am.Volley] = []
        self._disp: dict[int, am.Disp | None] = {}
        self.rng = random.Random(1)

    def entry(self, e: int) -> dict | None:
        sid = self.ship_id.get(e)
        return self.by_id.get(int(sid)) if sid else None

    def disp(self, e: int) -> am.Disp | None:
        if e not in self._disp:
            ent = self.entry(e) or {}
            arts = sorted(k for k, v in ent.items() if isinstance(v, dict) and k.endswith("_Artillery"))
            self._disp[e] = am.disp_of(ent[arts[-1]]) if arts else None
        return self._disp[e]

    def group(self, salvoes: list, weapon_of) -> dict[tuple[int, int], dict[str, Any]]:
        """Volleys of the main battery; per shell (place of its salvo in `salvoes`, index) its volley and ellipse offset."""
        self.volleys = [v for v in am.volleys(salvoes, weapon_of) if self.disp(v.owner) is not None]
        out: dict[tuple[int, int], dict[str, Any]] = {}
        for n, v in enumerate(self.volleys):
            plane = am.plane_of(v.shells)
            d = self.disp(v.owner)
            if plane is None or d is None:
                continue
            H, V = d.h(plane.R) / am.UNIT_METRES, d.v(plane.R) / am.UNIT_METRES
            sides = [plane.split(s.to[0], s.to[2])[1] for s in v.shells]
            mid = sum(sides) / len(sides)
            for s, side in zip(v.shells, sides):
                key = s.key
                if key is not None:
                    out[key] = {"volley": n, "aimH": (side - mid) / H, "aimV": s.to[1] / V}
        return out

    def ship(self, e: int, team: str, tr: Any) -> am.Ship | None:
        ent = self.entry(e)
        if tr is None or ent is None:
            return None
        hulls = sorted(k for k, v in ent.items() if isinstance(v, dict) and k.endswith("_Hull"))
        h = ent[hulls[-1]] if hulls else {}
        size = h.get("size") or (180.0, 20.0, 25.0)
        times = tr.time

        def at(t: float, tr=tr, times=times) -> tuple[float, float, float] | None:
            i = int(np.searchsorted(times, t, side="right")) - 1
            if i < 0 or i >= len(times) or t - times[i] > 6.0:
                return None
            if i + 1 < len(times) and times[i + 1] - times[i] <= 6.0:
                f = (t - times[i]) / max(times[i + 1] - times[i], 1e-6)
                dy = (float(tr.yaw[i + 1]) - float(tr.yaw[i]) + math.pi) % (2 * math.pi) - math.pi
                return (float(tr.x[i]) + f * (float(tr.x[i + 1]) - float(tr.x[i])),
                        float(tr.z[i]) + f * (float(tr.z[i + 1]) - float(tr.z[i])), float(tr.yaw[i]) + f * dy)
            return float(tr.x[i]), float(tr.z[i]), float(tr.yaw[i])

        return am.Ship(team, float(size[0]), float(size[1]), float(size[2]), float(h.get("draft") or 0.0), at)

    def near(self, v: am.Volley, res: dict[str, Any], ships: dict[int, am.Ship], ended: dict, target: int | None,
             dead_at: dict[int, float], tally: dict[str, int]) -> list[dict[str, Any]]:
        """The volley's near-miss rows (`nearmiss`), from its `salvo` row's numbers."""
        plane = am.plane_of(v.shells)
        fall = res.get("fall")
        if plane is None or not fall:
            return []
        ends = [ended.get((v.owner, s.shot_id)) if s.shot_id is not None else None for s in v.shells]
        ends = [e if e is not None and v.time <= e[0] <= v.time + 120 else None for e in ends]
        secs = res.get("seconds")
        t_arr = v.time + (secs if secs else plane.R * am.UNIT_METRES / 800.0)
        return nmiss.volley_rows(v.shells, plane, math.tan(fall), ends, t_arr, v.owner, ships, target, dead_at,
                              nmiss.splash_of(self.by_id.get(v.params)), tally)

    def analyse(self, v: am.Volley, ships: dict[int, am.Ship], ended: dict,
                dead_at: dict[int, float] | None = None) -> dict[str, Any] | None:
        d = self.disp(v.owner)
        if d is None:
            return None
        r = am.analyse(v, d, self.by_id.get(v.params), ships, ended, self.rng, dead_at)
        if r is not None:
            r.pop("shellSide", None)
            r.pop("shellUp", None)
        return r
