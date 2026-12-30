"""
The packet stream read by name: every call on a ship or on the recording player's avatar decoded with the game's
own entity definitions (`entitydefs`), where the converter has them for the replay's build.

What this adds to the shape reader (`stream`):

- **Aim** (ship property `targetLocalPos`, uint16): where each ship aims. The low byte is the aim's world bearing
  in 1/256 turns, offset by half a turn; the high byte its distance in steps of `AIM_STEP` world units. Checked
  against the aim point every shell carries: median 1 degree apart, the distance within a step.
- **Guns** (`syncGun`: weapon, gun, yaw, pitch, alive, ...): a gun's exact turn (rad, from the way the turret is
  built facing) and elevation (rad, the engine's pitch: negative is up), sent now and then.
- **Gun fire** (`shootOnClient`: weapon, a bit per gun; `shootATBAGuns`: a bit per secondary gun).
- **Shells** (`receiveArtilleryShots`): per shell its start, launch angle, speed (m/s), aim point and number;
  **torpedoes** (`receiveTorpedoes`); **where shells ended** (`receiveShotKills`): shooter, hit type, per shell
  the place, its number, and (on a ricochet or penetration) its state where it struck.
- **The recording player's own hits** (avatar `receiveShellInfo`): per shell that struck, the ammunition, a
  result bit field, the ship struck and the damage the game booked for that one shell.
- **Fires and floods** (ship property `burningFlags`): a bit per fire zone, then a bit per flood zone.
- **Modules** (ship `receiveHitLocationStateChange`: id, packed state): the id is the module's type times 1000
  plus its index; the state packs its health (10 bits, of 1023), a state (6 bits: low three 0 working, 2 out of
  action, 3 destroyed) and a repair time (16 bits, tenths of a second).
- Damage (`receiveDamagesOnShip`), health and full health (`health`, `maxHealth`) as before, by name.
- **Aircraft** (avatar `receive_addSquadron`, `receive_updateSquadron` and `receive_resetWaypoints` with their
  waypoints in 3D, `receive_add/update/removeMinimapSquadron` on the minimap in 2D, `receive_planeDeath`,
  `receive_removeSquadron`): each squadron by its id, whose low 32 bits are the ship it belongs to.
- **Torpedoes on their run**: `receiveTorpedoDirection` (a torpedo turning: owner, number, place, new heading) and
  `receiveTorpedoSynchronization` (owner, number, place).
- **Consumables** on ships (`setConsumables`, `onConsumableUsed`, `onConsumableInterrupted`), read by `ranges`.
- **The minimap** (avatar `updateMinimapVisionInfo`): every ship the team sees, about twice a second, on an
  11-bit grid with the heading (`minimap`) - also ships this client gets no position packets for.
- **Bombs, rockets, skip bombs** (`receivePlane*Pack`s: the squadron, ammunition, each one's number and where it
  falls) and **depth charges** (`receiveDepthChargesPacks`).
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from . import bigworld as bw
from . import entitydefs as ed
from . import stream as st

#: World units per step of an aim's distance (`targetLocalPos` high byte): fitted (median) against the shells'
#: own aim points on real replays.
AIM_STEP = 5.9


def aim(raw: int) -> tuple[float, float]:
    """`targetLocalPos` as (world bearing in rad, 0 north growing east; distance in world units)."""
    yaw = ((raw & 0xFF) / 256.0 * 2 * math.pi + math.pi) % (2 * math.pi)
    return yaw, (raw >> 8) * AIM_STEP


@dataclass
class Module:
    time: float
    entity: int
    id: int
    health: float  # 0..1
    state: int  # 0 working, 2 out of action, 3 destroyed (the low three bits)
    repair: float  # seconds, where set


def module_state(packed: int) -> tuple[float, int, float]:
    return (packed & 0x3FF) / 1023.0, (packed >> 10) & 0x7, (packed >> 16) / 10.0


@dataclass
class Named:
    dec: st.Decoded
    aims: dict[int, list[tuple[float, int]]] = field(default_factory=lambda: defaultdict(list))
    guns: list[tuple[float, int, int, int, float, float, bool]] = field(default_factory=list)
    gunfire: list[tuple[float, int, int, int]] = field(default_factory=list)  # time, ship, weapon, bits
    #: The recording player's own hits: time, ammo id, result bits, ship struck, damage.
    own_hits: list[tuple[float, int, int, int, float]] = field(default_factory=list)
    burning: dict[int, list[tuple[float, int]]] = field(default_factory=lambda: defaultdict(list))
    modules: list[Module] = field(default_factory=list)
    max_health: dict[int, float] = field(default_factory=dict)
    #: Squadron events: (time, what, squadron id, data) - what: add, minimap, path, death, remove, minimapRemove.
    squadrons: list[tuple[float, str, int, Any]] = field(default_factory=list)
    #: Torpedo course changes: (time, owner, shot number, place, heading or None).
    torpedo_turns: list[tuple[float, int, int, tuple[float, float, float], float | None]] = field(default_factory=list)
    #: Dropped from planes and ships: (time, owner, ammo id, kind, [(shot number, where it falls or starts)], fall s).
    drops: list[tuple[float, int, int, str, list[tuple[int, tuple[float, float, float]]], float]] = field(
        default_factory=list)
    #: Consumable calls on ships: (time, ship, name, args) for `setConsumables`, `onConsumableUsed` and
    #: `onConsumableInterrupted` (see `ranges.consumable_uses`).
    consumables: list[tuple[float, int, str, list[Any]]] = field(default_factory=list)
    #: The minimap's ship positions (avatar `updateMinimapVisionInfo`): (time, ship, packed) - see `minimap`.
    minimap: list[tuple[float, int, int]] = field(default_factory=list)
    #: Calls by name, and those whose arguments did not decode by their definition.
    counts: Counter = field(default_factory=Counter)
    failed: Counter = field(default_factory=Counter)
    calls: int = 0
    #: What was read, by the call's offset in the stream: its name (`kept.by_name`).
    read: dict[int, str] = field(default_factory=dict)


#: The calls `decode` reads, by entity type (a property with a dot before it).
READ = {
    "Vehicle": {"receiveDamagesOnShip", ".health", ".maxHealth", ".targetLocalPos", "syncGun", "shootOnClient",
                "shootATBAGuns", ".burningFlags", "setConsumables", "onConsumableUsed", "onConsumableInterrupted",
                "receiveHitLocationStateChange"},
    "Avatar": {"receiveArtilleryShots", "receiveTorpedoes", "receiveShotKills", "receive_addSquadron",
               "receive_addMinimapSquadron", "receive_updateMinimapSquadron", "receive_updateSquadron",
               "receive_resetWaypoints", "receive_planeDeath", "receive_removeSquadron", "receive_removeMinimapSquadron",
               "receiveTorpedoDirection", "receiveTorpedoSynchronization", "receivePlaneProjectilePack",
               "receivePlaneRocketPacks", "receivePlaneSkipBombPacks", "receiveDepthChargesPacks",
               "updateMinimapVisionInfo", "receiveShellInfo"},
}

#: The minimap's grid: 11 bits a coordinate over 5,000 world units, centred on the map's origin.
MINIMAP_SPAN = 5000.0


def minimap(packed: int) -> tuple[float, float, float] | None:
    """
    A minimap entry as (x, z, yaw): bits 0-10 x and 11-21 z, each 0..2047 across -2,500..2,500 world units (a step
    of 2.44 units), bits 22-29 the heading in 256ths of a turn, half a turn off the engine's yaw. None for the
    entry without a place (x and z 0), which the minimap sends when a ship leaves it.
    """
    gx, gz = packed & 0x7FF, (packed >> 11) & 0x7FF
    if gx == 0 and gz == 0:
        return None
    step = MINIMAP_SPAN / 2047.0
    yaw = ((packed >> 22) & 0xFF) / 256.0 * 2 * math.pi + math.pi
    return gx * step - MINIMAP_SPAN / 2, gz * step - MINIMAP_SPAN / 2, (yaw + math.pi) % (2 * math.pi) - math.pi


def _vec(v: Any) -> tuple[float, float, float]:
    return (float(v[0]), float(v[1]), float(v[2]))


def decode(calls: list[bw.Call], ships: set[int], avatar: int | None, defs: Any) -> Named | None:
    """Every call on `ships` and `avatar` by name; None when `defs` lacks the two entity types."""
    vehicle, me = defs.entities.get("Vehicle"), defs.entities.get("Avatar")
    if vehicle is None or me is None:
        return None
    n = Named(st.Decoded())
    dec = n.dec
    health: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for c in calls:
        if c.entity in ships:
            ent = vehicle
        elif c.entity == avatar:
            ent = me
        else:
            continue
        if c.type == st.METHOD:
            if c.method >= len(ent.methods):
                n.failed[f"{ent.name} method {c.method}"] += 1
                continue
            m = ent.methods[c.method]
            name = m.name
            try:
                args = ed.Reader(c.args).args(m)
            except (ValueError, IndexError, Exception):  # noqa: BLE001 - counted, left raw
                n.failed[name] += 1
                continue
        elif c.type == st.PROPERTY:
            if c.method >= len(ent.properties):
                n.failed[f"{ent.name} property {c.method}"] += 1
                continue
            name, t = ent.properties[c.method]
            name = "." + name
            try:
                r = ed.Reader(c.args)
                args = [r.read(t)]
                if r.at != len(c.args):
                    raise ValueError("bytes left")
            except (ValueError, IndexError, Exception):  # noqa: BLE001
                n.failed[name] += 1
                continue
        else:
            continue
        n.calls += 1
        n.counts[name] += 1
        if name in READ[ent.name]:
            n.read[c.at] = f"{ent.name}.{name.removeprefix('.')}"
        t = c.time
        e = c.entity
        if ent is vehicle:
            if name == "receiveDamagesOnShip":
                for d in args[0]:
                    dec.damage.append((t, e, int(d["vehicleID"]), float(d["damage"])))
            elif name == ".health":
                health[e].append((t, float(args[0])))
            elif name == ".maxHealth" and args[0]:
                n.max_health[e] = float(args[0])
            elif name == ".targetLocalPos":
                n.aims[e].append((t, int(args[0])))
            elif name == "syncGun":
                n.guns.append((t, e, int(args[0]), int(args[1]), float(args[2]), float(args[3]), bool(args[4])))
            elif name == "shootOnClient":
                n.gunfire.append((t, e, int(args[0]), int(args[1])))
            elif name == "shootATBAGuns":
                n.gunfire.append((t, e, 1, int(args[0])))
            elif name == ".burningFlags":
                n.burning[e].append((t, int(args[0])))
            elif name in ("setConsumables", "onConsumableUsed", "onConsumableInterrupted"):
                n.consumables.append((t, e, name, list(args)))
            elif name == "receiveHitLocationStateChange":
                h, s, r = module_state(int(args[1]))
                n.modules.append(Module(t, e, int(args[0]), h, s, r))
        else:
            if name == "receiveArtilleryShots":
                for p in args[0]:
                    items = []
                    for s in p["shots"]:
                        pos, to = _vec(s["pos"]), _vec(s["tarPos"])
                        items.append(st.Shell(pos, st.launched(pos, float(s["pitch"]), to), float(s["speed"]), to,
                                              int(s["shotID"]), int(s.get("gunBarrelID", -1))))
                    dec.salvoes.append(st.Salvo(t, "shell", int(p["paramsID"]), int(p["ownerID"]), int(p["salvoID"]),
                                                items))
            elif name == "receiveTorpedoes":
                for p in args[0]:
                    items = []
                    for s in p["torpedoes"]:
                        d, speed = st.unit(_vec(s["dir"]))
                        items.append(st.Shell(_vec(s["pos"]), d, speed, None, int(s["shotID"])))
                    dec.salvoes.append(st.Salvo(t, "torpedo", int(p["paramsID"]), int(p["ownerID"]),
                                                int(p["salvoID"]), items))
            elif name == "receiveShotKills":
                for p in args[0]:
                    kills = p["kills"]
                    dec.ended.append(st.Ended(t, int(p["ownerID"]), int(p["hitType"]),
                                              [_vec(k["pos"]) for k in kills], [int(k["shotID"]) for k in kills]))
            elif name == "receive_addSquadron":
                sq = args[2]
                n.squadrons.append((t, "add", int(sq["planeID"]), {"params": int(args[0]), "planes": int(sq["numPlanes"]),
                                                                     "pos": _vec(sq["position"]), "yaw": float(sq["yaw"])}))
            elif name == "receive_addMinimapSquadron":
                n.squadrons.append((t, "minimap", int(args[0]), {"params": int(args[2]), "team": int(args[1]),
                                                                  "xz": (float(args[3][0]), float(args[3][1]))}))
            elif name == "receive_updateMinimapSquadron":
                n.squadrons.append((t, "minimap", int(args[0]), {"xz": (float(args[1][0]), float(args[1][1]))}))
            elif name in ("receive_updateSquadron", "receive_resetWaypoints"):
                path = args[2] if name == "receive_updateSquadron" else args[1]
                n.squadrons.append((t, "path", int(args[0]), [(t + max(0, int(w["time"])) / 1000.0, _vec(w["position"]),
                                                               float(w["yaw"])) for w in path]))
            elif name == "receive_planeDeath":
                n.squadrons.append((t, "death", int(args[0]), {"planes": len(args[1]) or 1, "killer": int(args[3])}))
            elif name in ("receive_removeSquadron", "receive_removeMinimapSquadron"):
                n.squadrons.append((t, "remove" if name == "receive_removeSquadron" else "minimapRemove", int(args[0]),
                                    None))
            elif name == "receiveTorpedoDirection":
                n.torpedo_turns.append((t, int(args[0]), int(args[1]), _vec(args[2]), float(args[3])))
            elif name == "receiveTorpedoSynchronization":
                n.torpedo_turns.append((t, int(args[0]), int(args[1]), _vec(args[2]), None))
            elif name in ("receivePlaneProjectilePack", "receivePlaneRocketPacks", "receivePlaneSkipBombPacks"):
                kind = {"receivePlaneRocketPacks": "rocket"}.get(name, "bomb")
                for p in args[0]:
                    n.drops.append((t, int(p["squadronId"]) & 0xFFFFFFFF, int(p["bombParamsId"]), kind,
                                    [(int(q["shotID"]), _vec(q["impactPoint"])) for q in p["projectiles"]],
                                    float(p.get("fallTime") or 0.0)))
            elif name == "receiveDepthChargesPacks":
                for p in args[0]:
                    n.drops.append((t, int(p["ownerID"]), int(p["paramsID"]), "depth_charge",
                                    [(int(q["shotID"]), _vec(q["pos"])) for q in p["depthCharges"]], 0.0))
            elif name == "updateMinimapVisionInfo":
                for part in args:
                    for d in part:
                        n.minimap.append((t, int(d["vehicleID"]), int(d["packedData"])))
            elif name == "receiveShellInfo":
                n.own_hits.append((t, int(args[0]), int(args[1]), int(args[3]), float(args[4])))
    dec.health = {e: (np.array([a for a, _ in v]), np.array([b for _, b in v])) for e, v in health.items()}
    dec.salvoes.sort(key=lambda s: s.time)
    dec.found["named"] = {"calls": n.calls, "undecoded": dict(n.failed)}
    return n


def agrees(n: Named, shape: st.Decoded) -> bool:
    """
    Whether the definitions fit this replay: nearly every call decodes, and what the shape reader found (damage,
    shells, where shells ended) is what the names give.
    """
    total = n.calls + sum(n.failed.values())
    if not total or sum(n.failed.values()) > 0.02 * total:
        return False
    for kind, have in (("damage", len(n.dec.damage)), ("shell", sum(s.kind == "shell" for s in n.dec.salvoes)),
                       ("ended", len(n.dec.ended))):
        if kind in shape.found and not have:
            return False
    if shape.damage and len(n.dec.damage) < 0.9 * len(shape.damage):
        return False
    return True
