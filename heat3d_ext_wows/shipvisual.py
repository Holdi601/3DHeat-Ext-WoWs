"""
A ship's drawn model as the game shows it: the hull sections (`<ship>_Bow`, `_MidFront`, `_MidBack`, `_Stern` ...,
each a visual of its own placed at the ship visual's `HP_<section>` node) and every module mounted on a hard point
(`HP_*` nodes of the sections): main and secondary turrets, AA mounts, directors, finders, radars, torpedo tubes,
catapults, the flag pole; a module on a module (`HP_AGM_3_HP_AGA_4`: an AA mount on turret 3) at the node of the
module it sits on. Which modules: the ship's top configuration (`config`).

Levels of detail: the game picks each visual's LOD by distance (`Visual.lods`: the distance up to which each one is
drawn). A ship level `k` is what the game draws where the hull sections switch to their LOD `k`: every module at
the LOD it has at that distance, or left out where the game no longer draws it; after the sections' last LOD the
ship visual's own far mesh (`Full_lod*`), if it has one.

Parts: hull sections and static modules -> `hull`; rigging (`*_wire*`), flags and the flag pole -> `aerial`; a
turret's skinned mesh split by bone: the yaw bone (`Rotate_Y`) and what hangs on it -> `turret.N`, the pitch bone
(`Rotate_X`), barrels and recoil bones -> `gun.N` (main battery first, then the secondaries). Left out: the damaged
state's pieces (`*_crack_*`: the broken section ends and their insides), which the game shows only once a ship
breaks apart.

Each piece keeps its texture coordinates and its render set's material file (`textures`).

Frame: the figure frame (x forward, y up, z right; metres): the game's (x to starboard, y up, z to the bow) scaled.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from .assetsbin import Assets, Visual
from .geometry import Geometry

# The damaged state's pieces: broken ends of a section and their insides.
SKIP = re.compile(r"_crack(_|$)|crack_in", re.I)
AERIAL = re.compile(r"_wire|^wire|flag", re.I)
# Modules that turn and aim: their own `turret.N` / `gun.N` parts (main battery, then the secondaries).
TURNING = ("artillery", "atba")
# Every component of the top configuration whose hard points may carry a model.
COMPONENTS = ("hull", "artillery", "atba", "airDefense", "directors", "finders", "radars", "torpedoes",
              "airArmament", "depthChargeGuns", "pinger", "pingerGun", "specials")
_HP = re.compile(r"^(HP_[A-Za-z]+_\d+)_(HP_.+)$")
_NUM = re.compile(r"(\d+)$")


@dataclass
class Piece:
    part: str
    v: np.ndarray  # (n, 3) figure frame, metres
    f: np.ndarray  # (m, 3)
    name: str
    uv: np.ndarray | None = None  # (n, 2) texture coordinates, where the vertex format has them
    mfm: str = ""  # the render set's material file


@dataclass
class Level:
    source: int  # the hull sections' LOD (or the far mesh after them)
    distance: float  # where the game starts to draw it (model units)
    pieces: list[Piece] = field(default_factory=list)

    @property
    def tris(self) -> int:
        return sum(len(p.f) for p in self.pieces)


@dataclass
class Mount:
    hp: str
    model: str
    component: str
    on: str = ""  # the mount it sits on (a nested hard point), else ""


@dataclass
class ShipModel:
    levels: list[Level]
    joints: dict  # part -> glb extras (joint, pivot, parent, rest)
    notes: list[str]
    mounts: int
    left_out: dict  # what was not drawn and why -> count


def to_figure(p: np.ndarray, scale: float) -> np.ndarray:
    return np.stack([p[:, 2], p[:, 1], p[:, 0]], axis=1) * scale


def _top(upgrades: dict, kind: str) -> dict | None:
    """The last upgrade of one kind (`_Hull`, `_Artillery`, ...): the one no other of its kind follows."""
    ups = {k: v for k, v in upgrades.items() if isinstance(v, dict) and v.get("ucType") == kind}
    if not ups:
        return None
    prevs = {v.get("prev") for v in ups.values()}
    tops = [k for k in ups if k not in prevs]
    return ups[sorted(tops or ups)[-1]]


def config(ship: dict) -> tuple[dict | None, dict[str, dict]]:
    """The ship's top configuration: its hull parameters and every component by kind (`artillery` -> the module). A
    module names one part per hull it fits (`A2_Artillery`, `B2_Artillery`): the one the hull takes is the ship's."""
    upgrades = ship.get("ShipUpgradeInfo") or {}
    comps: dict[str, list[str]] = {}
    hull = _top(upgrades, "_Hull")
    if hull:
        comps.update({k: v for k, v in (hull.get("components") or {}).items() if v})
    kinds = {v.get("ucType") for v in upgrades.values() if isinstance(v, dict)}
    for kind in sorted(k for k in kinds if k and k != "_Hull"):
        top = _top(upgrades, kind)
        for k, v in ((top or {}).get("components") or {}).items():
            if v and k != "hull":
                comps[k] = [n for n in v if n in comps[k]] or v if k in comps else v
    out = {}
    for k, names in comps.items():
        for name in names:
            if isinstance(ship.get(name), dict):
                out[k] = ship[name]
                break
    if "hull" not in out:
        hulls = [ship[k] for k in sorted(ship) if k.endswith("_Hull") and isinstance(ship[k], dict)]
        if hulls:
            out["hull"] = hulls[-1]
    return out.get("hull"), out


def mounts(comps: dict[str, dict]) -> list[Mount]:
    out = []
    for kind in COMPONENTS:
        c = comps.get(kind)
        if not isinstance(c, dict):
            continue
        for k, v in c.items():
            if isinstance(v, dict) and k.startswith("HP_") and isinstance(v.get("model"), str) and v["model"]:
                m = _HP.match(k)
                out.append(Mount(m.group(2), v["model"], kind, m.group(1)) if m else Mount(k, v["model"], kind))
    hull = comps.get("hull") or {}
    if isinstance(hull.get("flagPoleModelName"), str) and hull["flagPoleModelName"]:
        out.append(Mount("HP_Flagpole", hull["flagPoleModelName"], "flagpole"))
    return out


def place(vis: Visual, rs, pos: np.ndarray, idx: np.ndarray, bones: np.ndarray | None,
          at: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """A render set's vertices in the ship's frame at rest, and which triangles to turn round for the figure frame.

    A plain set hangs on its node; a skinned one is moved by each vertex's main bone, whose `_BlendBone` node's
    matrix at rest is the skin matrix (identity for most; a mirror for the hulls stored mirrored). The figure frame
    is the game's mirrored (x and z swapped), so triangles turn the other way round, and back again where the
    placement itself mirrors."""
    if rs.skinned and bones is not None and rs.nodes:
        mats = []
        for n in rs.nodes:
            m = vis.node(n)
            mats.append((m if m is not None else np.eye(4)) @ at)
        mats = np.asarray(mats)
        b = np.clip(bones, 0, len(mats) - 1)
        m = mats[b]
        p = np.einsum("ni,nij->nj", pos, m[:, :3, :3]) + m[:, 3, :3]
        # The triangles of a set stored mirrored are already wound for the mirror its bones undo: only the
        # placement's own handedness counts.
        return p, np.full(len(idx), np.linalg.det(at[:3, :3]) > 0)
    node = vis.node(rs.nodes[0]) if rs.nodes else None
    m4 = (node @ at) if node is not None else at
    return pos @ m4[:3, :3] + m4[3, :3], np.full(len(idx), np.linalg.det(m4[:3, :3]) > 0)


def _lod_at(vis: Visual, distance: float) -> int | None:
    """The LOD the game draws a visual with at `distance`, or None where it no longer draws it."""
    for i, (ext, _names) in enumerate(vis.lods):
        if distance < ext:
            return i
    return None


def _hp_key(name: str) -> tuple:
    m = _NUM.search(name)
    return (name.rsplit("_", 1)[0], int(m.group(1)) if m else 0, name)


@dataclass
class Layout:
    """Where a ship's hull sections and mounts stand (the ship's frame, units), and the turrets' numbers."""

    main: Visual
    sections: list[tuple[Visual, np.ndarray]]
    placed: list[tuple[Mount, Visual, np.ndarray]]
    by_hp: dict[str, tuple[Visual, np.ndarray]]
    #: The pack's turret number (`turret.N`) by hard point: main battery first, then the secondaries.
    number: dict[str, int]
    #: The game's gun number by hard point (`syncGun`, `shootOnClient` and `shootATBAGuns` bits, a shell's
    #: `gunBarrelID`): the mount's place among its component's mounts by hard point number.
    gun_id: dict[str, int]
    left: dict[str, int]


def layout(assets: Assets, ship_model: str, comps: dict[str, dict]) -> Layout | None:
    """A ship's sections and mounts in place, without their geometry; None when its visual is not in the database."""
    main_path = assets.model_visual(ship_model)
    main = assets.visual(main_path) if main_path else None
    if main is None:
        return None
    left: dict[str, int] = {}
    # The hull sections: the ship visual's HP_<section> nodes with a visual of that name beside it.
    stem = main_path[: -len(".visual")]
    sections: list[tuple[Visual, np.ndarray]] = []
    for name in main.nodes:
        if not name.startswith("HP_") or name == "HP_Full":
            continue
        sv = assets.visual(f"{stem}_{name[3:]}.visual")
        if sv is not None:
            sections.append((sv, main.node(name)))
    if not sections and any(names for _e, names in main.lods):
        sections.append((main, np.eye(4)))
    if not sections:
        return None
    # Hard points: every node of the sections, in the ship's frame.
    points: dict[str, np.ndarray] = {}
    for sv, at in sections:
        for i, n in enumerate(sv.nodes):
            if n.startswith("HP_"):
                points.setdefault(n, sv.world[i] @ at)
    for i, n in enumerate(main.nodes):
        if n.startswith("HP_"):
            points.setdefault(n, main.world[i])
    placed: list[tuple[Mount, Visual, np.ndarray]] = []
    by_hp: dict[str, tuple[Visual, np.ndarray]] = {}
    ms = mounts(comps)
    for m in sorted(ms, key=lambda m: (bool(m.on), _hp_key(m.hp))):
        vp = assets.model_visual(m.model)
        vis = assets.visual(vp) if vp else None
        if vis is None:
            left["module without a visual"] = left.get("module without a visual", 0) + 1
            continue
        if m.on:
            parent = by_hp.get(m.on)
            node = parent[0].node(m.hp) if parent else None
            if node is None:
                left["module on a missing mount"] = left.get("module on a missing mount", 0) + 1
                continue
            at = node @ parent[1]
        else:
            at = points.get(m.hp)
            if at is None:
                left["hard point not in the hull"] = left.get("hard point not in the hull", 0) + 1
                continue
            by_hp[m.hp] = (vis, at)
        placed.append((m, vis, at))
    # Turret numbers: main battery first, then the secondaries, each by hard point number.
    turning = [m for m, vis, _at in placed if m.component in TURNING and not m.on and "Rotate_Y" in vis.nodes]
    turning.sort(key=lambda m: (TURNING.index(m.component), _hp_key(m.hp)))
    number = {m.hp: k + 1 for k, m in enumerate(turning)}
    gun_id: dict[str, int] = {}
    for comp in TURNING:
        own = sorted((m for m, _v, _a in placed if m.component == comp and not m.on), key=lambda m: _hp_key(m.hp))
        gun_id.update({m.hp: i for i, m in enumerate(own)})
    return Layout(main, sections, placed, by_hp, number, gun_id, left)


def rest_of(at: np.ndarray) -> float:
    """The way a mount is built facing, from the bow (rad, + = to starboard)."""
    return float(np.arctan2(at[2, 0], at[2, 2]))


@dataclass
class GunMount:
    """One gun of a ship as the model has it: its hard point, the pack's turret number and its rest direction."""

    hp: str
    number: int | None  # None: a mount that does not turn has no turret of its own
    rest: float


def guns(assets: Assets, ship: dict) -> dict[tuple[int, int], GunMount]:
    """Every main (0) and secondary (1) gun of the ship's top configuration by (weapon, game gun number)."""
    hull, comps = config(ship)
    lay = layout(assets, hull["model"], comps) if hull and hull.get("model") else None
    if lay is None:
        return {}
    return {(TURNING.index(m.component), lay.gun_id[m.hp]): GunMount(m.hp, lay.number.get(m.hp), rest_of(at))
            for m, _vis, at in lay.placed if m.component in TURNING and not m.on}


def build(assets: Assets, geometry: Callable[[str], Geometry | None], ship_model: str, comps: dict[str, dict],
          scale: float) -> ShipModel | None:
    """The ship's levels of detail as pieces per part, or None when its visual is not in the asset database."""
    lay = layout(assets, ship_model, comps)
    if lay is None:
        return None
    notes: list[str] = []
    main, sections, placed, by_hp = lay.main, lay.sections, lay.placed, lay.by_hp
    number, gun_id, left = lay.number, lay.gun_id, lay.left
    joints: dict = {}
    for m, vis, at in placed:
        k = number.get(m.hp)
        if not k:
            continue
        yaw = vis.node("Rotate_Y") @ at
        pitch = vis.node("Rotate_X")
        joints[f"turret.{k}"] = {"joint": "yaw", "pivot": to_figure(yaw[3:4, :3], scale)[0].round(4).tolist(),
                                 "rest": round(rest_of(at), 4),
                                 "weapon": "main_gun" if m.component == "artillery" else "secondary_gun",
                                 "gunId": gun_id.get(m.hp), "hp": m.hp}
        if pitch is not None:
            joints[f"gun.{k}"] = {"joint": "pitch", "parent": f"turret.{k}",
                                  "pivot": to_figure((pitch @ at)[3:4, :3], scale)[0].round(4).tolist()}

    def part_of(m: Mount, vis: Visual, node: str) -> str:
        k = number.get(m.on or m.hp)
        if m.component == "flagpole":
            return "aerial"
        if not k:
            return "hull"
        if m.on:
            parent = by_hp[m.on][0]
            return f"gun.{k}" if parent.under(m.hp, "Rotate_X") else f"turret.{k}" if parent.under(m.hp, "Rotate_Y") else "hull"
        if vis.under(node, "Rotate_X"):
            return f"gun.{k}"
        if vis.under(node, "Rotate_Y"):
            return f"turret.{k}"
        return "hull"

    def emit(vis: Visual, lod: int, at: np.ndarray, level: Level, part_for: Callable[[str], str], skip: bool) -> None:
        geo = geometry(vis.geometry)
        if geo is None:
            left["visual without geometry"] = left.get("visual without geometry", 0) + 1
            return
        for name in vis.lods[lod][1]:
            rs = vis.render_sets.get(name)
            if rs is None or not geo.has(rs.vertices, rs.indices):
                continue
            if skip and SKIP.search(name):
                if level.source == 0:
                    left["damaged-state piece"] = left.get("damaged-state piece", 0) + 1
                continue
            pos, idx, bones = geo.mesh(rs.vertices, rs.indices)
            if not len(idx):
                continue
            uv = geo.uv(rs.vertices)
            p, tflip = place(vis, rs, pos, idx, bones, at)
            if rs.skinned and bones is not None:
                names = [n[: -len("_BlendBone")] if n.endswith("_BlendBone") else n for n in rs.nodes]
                vpart = np.array([part_for(names[b] if 0 <= b < len(names) else "") for b in bones.tolist()])
                tpart = vpart[idx[:, 0]]
            else:
                part = part_for(rs.nodes[0] if rs.nodes else "")
                if part == "hull" and AERIAL.search(name):
                    part = "aerial"
                tpart = np.full(len(idx), part)
            idx = np.where(tflip[:, None], idx[:, ::-1], idx)
            groups = {part: idx[tpart == part] for part in np.unique(tpart).tolist()}
            v = to_figure(p, scale)
            for part, f in groups.items():
                used = np.unique(f)
                remap = np.full(len(v), -1, np.int64)
                remap[used] = np.arange(len(used))
                ff = remap[f]
                level.pieces.append(Piece(part, v[used], ff, name, None if uv is None else uv[used], rs.mfm))

    first = sections[0][0]
    levels: list[Level] = []
    starts = [0.0] + [e for e, _n in first.lods[:-1]]
    for k, d in enumerate(starts):
        level = Level(k, d)
        for sv, at in sections:
            if k < len(sv.lods):
                emit(sv, k, at, level, lambda node: "hull", True)
        for m, vis, at in placed:
            lod = _lod_at(vis, d)
            if lod is None:
                continue
            emit(vis, lod, at, level, lambda node, m=m, vis=vis: part_of(m, vis, node), True)
        levels.append(level)
    # The ship visual's far mesh, drawn after the sections' last LOD.
    if main is not first:
        last = first.lods[-1][0] if first.lods else 0.0
        for i, (ext, names) in enumerate(main.lods):
            if names and ext > last:
                level = Level(len(levels), last)
                emit(main, i, np.eye(4), level, lambda node: "hull", True)
                if level.pieces:
                    levels.append(level)
                break
    return ShipModel(levels, joints, notes, len(placed), left)


def reference(assets: Assets, geometry: Callable[[str], Geometry | None], ship_model: str, comps: dict[str, dict],
              scale: float, damaged: bool = True) -> tuple[np.ndarray, np.ndarray]:
    """The game's finest level unfiltered (every render set of every visual's LOD 0, rest pose) as one mesh: the
    reference a pack's finest level is checked against (`damaged=False`: without the damaged state's pieces)."""
    main_path = assets.model_visual(ship_model)
    main = assets.visual(main_path)
    stem = main_path[: -len(".visual")]
    vs, fs, n = [], [], 0
    items: list[tuple[Visual, np.ndarray]] = []
    for name in main.nodes:
        if name.startswith("HP_") and name != "HP_Full":
            sv = assets.visual(f"{stem}_{name[3:]}.visual")
            if sv is not None:
                items.append((sv, main.node(name)))
    points = {}
    for sv, at in items:
        for i, nm in enumerate(sv.nodes):
            if nm.startswith("HP_"):
                points.setdefault(nm, sv.world[i] @ at)
    by_hp = {}
    for m in sorted(mounts(comps), key=lambda m: bool(m.on)):
        vp = assets.model_visual(m.model)
        vis = assets.visual(vp) if vp else None
        if vis is None:
            continue
        if m.on:
            parent = by_hp.get(m.on)
            node = parent[0].node(m.hp) if parent else None
            if node is None:
                continue
            at = node @ parent[1]
        else:
            at = points.get(m.hp)
            if at is None:
                continue
            by_hp[m.hp] = (vis, at)
        items.append((vis, at))
    for vis, at in items:
        geo = geometry(vis.geometry)
        if geo is None or not vis.lods:
            continue
        for name in vis.lods[0][1]:
            rs = vis.render_sets.get(name)
            if rs is None or not geo.has(rs.vertices, rs.indices) or (not damaged and SKIP.search(name)):
                continue
            pos, idx, bones = geo.mesh(rs.vertices, rs.indices)
            p, tflip = place(vis, rs, pos, idx, bones, at)
            vs.append(to_figure(p, scale))
            fs.append(np.where(tflip[:, None], idx[:, ::-1], idx) + n)
            n += len(pos)
    return np.concatenate(vs), np.concatenate(fs)
