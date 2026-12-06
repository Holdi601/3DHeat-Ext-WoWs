"""
Writes a local model pack in the layout the 3DHeat viewer reads (`model-pack.json` beside one `.glb` per unit).

A unit's `.glb` has a root node `unit` (extras: unit, kind, domain, anchor, box, pivots) with children `lod0`,
`lod1`, `lod2` (full, coarse, far), each holding one mesh node per part: `hull` (and `hull.2`, `hull.3` ... where
one part would pass the viewer's 65,535 vertices), `aerial` (rigging, flags: drawn, not counted in the size),
`gear` (running gear, drawn in the track colour), `turret` / `turret.N` (extras {joint: 'yaw', pivot, rest}) and
`gun` / `gun.N` (extras {joint: 'pitch', pivot, parent}). An optional child `dm` holds hit-relevant parts
(`dm:<name>`, not drawn). Positions are float32 metres in the figure
frame (x forward, y up, z right) about the unit's own origin; indices u16 where they fit, else u32. `asset.extras`
holds {source, version, game, gameBuild, unit, scale}.

The pack is written for the machine it is made on and stays there.
"""

from __future__ import annotations

import hashlib
import json
import struct
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

PARTS = ("hull", "gear", "turret", "gun")
#: The viewer packs a part's positions in 16 bits: a part holds at most this many vertices (a static part over it
#: is split in chunks `hull`, `hull.2`, ...; a turning one is simplified just enough).
VERT_CAP = 65000
#: The far level: at least this many triangles ...
FAR_MIN = 600
#: ... and, for a ship, at most about this many (the game's coarsest level in the range, else one simplified to it).
FAR_MAX = 8000


def weld(v: np.ndarray, f: np.ndarray, tol: float = 1e-4) -> tuple[np.ndarray, np.ndarray]:
    """Vertices at the same place made one (split by texture seams in the source), degenerate triangles dropped."""
    if not len(v):
        return v, f
    key = np.round(v / tol).astype(np.int64)
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inverse = inverse.reshape(-1)
    v2 = v[first]
    f2 = inverse[f]
    keep = (f2[:, 0] != f2[:, 1]) & (f2[:, 1] != f2[:, 2]) & (f2[:, 0] != f2[:, 2])
    return v2, f2[keep]


def simplify(v: np.ndarray, f: np.ndarray, budget: int, agg: float = 5, border: bool = False) -> tuple[np.ndarray, np.ndarray]:
    """A mesh at no more than `budget` triangles (quadric decimation; `agg` lower = closer to the shape, `border`:
    open edges kept), unused vertices dropped."""
    if len(f) > budget and budget > 0:
        import fast_simplification

        v, f = fast_simplification.simplify(v.astype(np.float64), f.astype(np.int64),
                                            target_reduction=1 - budget / len(f), agg=agg, preserve_border=border)
    used = np.unique(f)
    remap = np.full(len(v), -1, np.int64)
    remap[used] = np.arange(len(used))
    return np.asarray(v[used], np.float32), remap[f].astype(np.int64)


@dataclass
class Lod:
    parts: dict[str, tuple[np.ndarray, np.ndarray]]
    tris: int = 0
    simplified: bool = False
    source: int = 0


@dataclass
class Built:
    lods: list[Lod]
    pivots: dict[str, list[float]] = field(default_factory=dict)
    dm: list = field(default_factory=list)
    joints: dict[str, dict] = field(default_factory=dict)  # part -> its node extras (joint, pivot, parent, rest)


def chain(tris: list[int], far_min: int = FAR_MIN, far_max: int | None = None) -> tuple[list[int], int | None]:
    """Which of the game's levels (triangles per level, finest first) the pack's full, coarse and far levels are, and
    the far level's triangle budget where it has to be simplified (else None): full = the finest whole, coarse = the
    next one with fewer triangles. Far, without `far_max`: the first after the coarse one with at least `far_min`
    triangles (else the next one). With `far_max`: the coarsest after the coarse one with `far_min` to `far_max`
    triangles; where the game has none, its coarsest with at least `far_min` (else the coarse one) brought down to
    `far_max`. Shorter where the game has fewer levels."""
    if not tris:
        return [], None
    out = [0]
    rest = [i for i in range(1, len(tris)) if tris[i] < tris[0]]
    if not rest:
        return out, None
    out.append(rest[0])
    after = [i for i in rest[1:] if tris[i] < tris[rest[0]]]
    if far_max is None:
        far = [i for i in after if tris[i] >= far_min]
        if far:
            out.append(far[0])
        elif after:
            out.append(after[0])
        return out, None
    fits = [i for i in after if far_min <= tris[i] <= far_max]
    if fits:
        return out + [min(fits, key=lambda i: (tris[i], -i))], None
    big = [i for i in after if tris[i] > far_max]
    src = min(big, key=lambda i: (tris[i], -i)) if big else rest[0]
    return out + [src], (far_max if tris[src] > far_max else None)


def cluster(v: np.ndarray, f: np.ndarray, cell: float, group: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """A mesh with its vertices gathered on a grid of `cell` metres (each cell's vertices -> their mean; with
    `group` per vertex, only vertices of the same group meet), dropping triangles that fold to a line or turn
    over and repeated ones. Unlike edge-collapse decimation it neither tears open meshes nor merges pieces."""
    v = np.asarray(v, np.float64)
    f = np.asarray(f, np.int64)
    if not len(f):
        return v[:0], f
    key = np.floor(v / cell).astype(np.int64)
    if group is not None:
        key = np.concatenate([np.asarray(group, np.int64)[:, None], key], axis=1)
    _, inv = np.unique(key, axis=0, return_inverse=True)
    inv = inv.reshape(-1)
    n = int(inv.max()) + 1
    sums = np.zeros((n, 3))
    np.add.at(sums, inv, v)
    cnt = np.bincount(inv, minlength=n)[:, None]
    v2 = sums / cnt
    f2 = inv[f]
    keep = (f2[:, 0] != f2[:, 1]) & (f2[:, 1] != f2[:, 2]) & (f2[:, 0] != f2[:, 2])
    n_old = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    n_new = np.cross(v2[f2[:, 1]] - v2[f2[:, 0]], v2[f2[:, 2]] - v2[f2[:, 0]])
    keep &= (n_old * n_new).sum(1) > 0
    f2 = f2[keep]
    if len(f2):
        # One of each repeated triangle (any rotation of the same corners).
        r = np.argmin(f2, axis=1)
        rot = np.stack([f2[np.arange(len(f2)), (r + k) % 3] for k in range(3)], axis=1)
        _, first = np.unique(rot, axis=0, return_index=True)
        f2 = f2[np.sort(first)]
    used = np.unique(f2)
    remap = np.full(n, -1, np.int64)
    remap[used] = np.arange(len(used))
    return v2[used], remap[f2]


def simplify_parts(parts: dict[str, list[tuple[np.ndarray, np.ndarray]]], budget: int) -> dict[str, list]:
    """Every part (part -> its pieces) brought down together to about `budget` triangles by gathering vertices on
    one grid (`cluster`), the finest grid of a halving search that stays within the budget; each piece on its own
    (pieces never merge), every part and its name (so its joint) kept: a piece that would vanish keeps its largest
    triangle."""
    items = [(name, np.asarray(v, np.float64), np.asarray(f, np.int64)) for name, ps in parts.items()
             for v, f in ps if len(f)]
    if sum(len(f) for *_, f in items) <= budget or not items:
        return {name: list(ps) for name, ps in parts.items()}
    vs, fs, gs, n = [], [], [], 0
    for i, (_name, v, f) in enumerate(items):
        vs.append(v)
        fs.append(f + n)
        gs.append(np.full(len(v), i))
        n += len(v)
    V, F, G = np.concatenate(vs), np.concatenate(fs), np.concatenate(gs)
    size = float(np.linalg.norm(V.max(0) - V.min(0))) or 1.0
    lo, hi = size * 1e-5, size / 8
    for _ in range(16):
        mid = (lo * hi) ** 0.5
        if len(cluster(V, F, mid, G)[1]) > budget:
            lo = mid
        else:
            hi = mid
    out: dict[str, list] = {name: [] for name in parts}
    for name, v, f in items:
        cv, cf = cluster(v, f, hi)
        if not len(cf):
            a = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
            j = int(np.argmax((a * a).sum(1)))
            used = np.unique(f[j])
            cv, cf = v[used], np.searchsorted(used, f[j:j + 1])
        out[name].append((cv, cf))
    return out


def split(v: np.ndarray, f: np.ndarray, cap: int = VERT_CAP) -> list[tuple[np.ndarray, np.ndarray]]:
    """A mesh as chunks of at most `cap` vertices each: triangles in order along the mesh's longest side, so each
    chunk is one stretch of it; a chunk takes the vertices it uses."""
    if len(v) <= cap:
        return [(v, f)]
    axis = int(np.argmax(v.max(0) - v.min(0)))
    f = f[np.argsort(v[f, axis].mean(1), kind="stable")]
    out = []
    k = 0
    while k < len(f):
        # The longest run of triangles from k whose vertices fit: grown in steps, then trimmed.
        j = min(len(f), k + cap // 3)
        step = max(1, cap // 6)
        while j < len(f) and len(np.unique(f[k:min(len(f), j + step)])) <= cap:
            j = min(len(f), j + step)
        while len(np.unique(f[k:j])) > cap:
            j = k + max(1, (j - k) * 9 // 10)
        used = np.unique(f[k:j])
        out.append((v[used], np.searchsorted(used, f[k:j]).astype(np.int64)))
        k = j
    return out


def merge(pieces: list[tuple[np.ndarray, np.ndarray]]) -> tuple[np.ndarray, np.ndarray]:
    vs, fs, n = [], [], 0
    for v, f in pieces:
        vs.append(v)
        fs.append(np.asarray(f, np.int64) + n)
        n += len(v)
    return (np.concatenate(vs) if vs else np.zeros((0, 3))), (np.concatenate(fs) if fs else np.zeros((0, 3), np.int64))


def fit_parts(pieces: dict[str, list[tuple[np.ndarray, np.ndarray]]], cap: int = VERT_CAP) -> tuple[dict, bool]:
    """Part -> one mesh per node, each under `cap` vertices: a static part (hull, aerial) over it in chunks (`hull`,
    `hull.2`, ...: the viewer draws them alike), a turning one simplified just enough. Returns the parts and whether
    anything was simplified."""
    out: dict = {}
    cut = False
    for name, ps in pieces.items():
        welded = [weld(np.asarray(v, np.float64), np.asarray(f, np.int64)) for v, f in ps]
        v, f = merge(welded)
        if not len(f):
            continue
        if len(v) <= cap:
            out[name] = (np.asarray(v, np.float32), f)
            continue
        base = name.split(".")[0]
        if base in ("hull", "aerial"):
            groups: list[list] = [[]]
            n = 0
            for pv, pf in sorted(welded, key=lambda x: -len(x[0])):
                for cv, cf in split(pv, pf, cap):
                    if n + len(cv) > cap and groups[-1]:
                        groups.append([])
                        n = 0
                    groups[-1].append((cv, cf))
                    n += len(cv)
            for k, g in enumerate(groups):
                nm = name if k == 0 else f"{base}.{k + 1}" if "." not in name else f"{name}_{k + 1}"
                gv, gf = merge(g)
                out[nm] = (np.asarray(gv, np.float32), gf)
            continue
        while len(v) > cap:
            v, f = simplify(v, f, int(len(f) * cap / len(v) * 0.9))
            cut = True
        out[name] = (np.asarray(v, np.float32), f)
    return out, cut


def build_lods(parts: dict[str, tuple[np.ndarray, np.ndarray]], budgets: tuple[int, int, int]) -> Built:
    """Three levels of detail of welded parts, each part's share of a level's budget by its share of triangles."""
    parts = {k: weld(np.asarray(v, np.float64), np.asarray(f, np.int64)) for k, (v, f) in parts.items() if len(f)}
    total = sum(len(f) for _, f in parts.values()) or 1
    lods = []
    for budget in budgets:
        lp = {}
        for name, (v, f) in parts.items():
            share = max(12, int(budget * len(f) / total))
            lp[name] = simplify(v, f, share)
        tris = sum(len(f) for _, f in lp.values())
        lods.append(Lod(lp, tris, tris < total))
    return Built(lods)


class _Bin:
    def __init__(self):
        self.chunks: list[bytes] = []
        self.size = 0
        self.views: list[dict] = []
        self.accessors: list[dict] = []

    def add(self, data: bytes, target: int) -> int:
        pad = (-self.size) % 4
        if pad:
            self.chunks.append(b"\0" * pad)
            self.size += pad
        self.views.append({"buffer": 0, "byteOffset": self.size, "byteLength": len(data), "target": target})
        self.chunks.append(data)
        self.size += len(data)
        return len(self.views) - 1

    def mesh(self, v: np.ndarray, f: np.ndarray) -> dict:
        v = np.ascontiguousarray(v, np.float32)
        pv = self.add(v.tobytes(), 34962)
        self.accessors.append({"bufferView": pv, "componentType": 5126, "count": len(v), "type": "VEC3",
                               "min": v.min(0).tolist(), "max": v.max(0).tolist()})
        pa = len(self.accessors) - 1
        idx = np.ascontiguousarray(f.reshape(-1), np.uint16 if len(v) < 65536 else np.uint32)
        iv = self.add(idx.tobytes(), 34963)
        self.accessors.append({"bufferView": iv, "componentType": 5123 if idx.dtype == np.uint16 else 5125,
                               "count": len(idx), "type": "SCALAR"})
        return {"primitives": [{"attributes": {"POSITION": pa}, "indices": len(self.accessors) - 1, "mode": 4}]}


def part_rank(name: str) -> tuple:
    """Nodes in a stable order: hull chunks, aerial, gear, then each turret with its gun, by number."""
    order = {"hull": 0, "aerial": 1, "gear": 2, "turret": 3, "gun": 4}
    base, _, k = name.partition(".")
    n = int(k) if k.isdigit() else (1 if not k else 999)
    return (0 if base in ("hull", "aerial", "gear") else 1, n if base in ("turret", "gun") else 0, order.get(base, 9),
            n, name)


def write_unit_glb(path: Path, built: Built, meta: dict, asset_extras: dict) -> int:
    b = _Bin()
    meshes: list[dict] = []
    nodes: list[dict] = [{"name": "unit", "children": [], "extras": meta}]

    def add_node(name: str, parent: int, v=None, f=None, extras=None) -> int:
        n: dict = {"name": name}
        if v is not None and len(f):
            meshes.append(b.mesh(v, f))
            n["mesh"] = len(meshes) - 1
        if extras:
            n["extras"] = extras
        nodes.append(n)
        i = len(nodes) - 1
        nodes[parent].setdefault("children", []).append(i)
        return i

    for k, lod in enumerate(built.lods):
        li = add_node(f"lod{k}", 0, extras={"sourceLod": lod.source, "simplified": lod.simplified, "triangles": lod.tris})
        for part in sorted(lod.parts, key=part_rank):
            v, f = lod.parts[part]
            ex = built.joints.get(part)
            if ex is None and part == "turret" and "turret" in built.pivots:
                ex = {"joint": "yaw", "pivot": built.pivots["turret"]}
            elif ex is None and part == "gun" and "gun" in built.pivots:
                ex = {"joint": "pitch", "pivot": built.pivots["gun"], "parent": "turret" if "turret" in built.pivots else None}
            add_node(part, li, v, f, ex)
    if built.dm:
        di = add_node("dm", 0)
        for name, v, f, extras in built.dm:
            add_node(f"dm:{name}", di, v, f, extras)
    gltf = {
        "asset": {"version": "2.0", "generator": asset_extras.get("source", ""), "extras": asset_extras},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": nodes, "meshes": meshes,
        "buffers": [{"byteLength": b.size}], "bufferViews": b.views, "accessors": b.accessors,
    }
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * ((-len(js)) % 4)
    binb = b"".join(b.chunks)
    binb += b"\0" * ((-len(binb)) % 4)
    total = 12 + 8 + len(js) + 8 + len(binb)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".glb.part")
    with tmp.open("wb") as fh:
        fh.write(struct.pack("<III", 0x46546C67, 2, total))
        fh.write(struct.pack("<II", len(js), 0x4E4F534A) + js)
        fh.write(struct.pack("<II", len(binb), 0x004E4942) + binb)
    tmp.replace(path)
    return total


def unit_entry(uid: str, built: Built, *, kind: str, domain: str, anchor: str = "ground", name: str = "",
               aliases: list[str] | None = None, type_word: str = "", source_key: str = "", **more) -> dict:
    """The unit's line in `model-pack.json`."""
    pts = np.concatenate([v for v, _ in built.lods[0].parts.values()]) if built.lods[0].parts else np.zeros((1, 3))
    lo, hi = pts.min(0), pts.max(0)
    return {
        "file": f"{uid}.glb", "name": name, "aliases": aliases or [], "kind": kind, "domain": domain, "type": type_word,
        "anchor": anchor, "box": [*map(float, lo), *map(float, hi)],
        "length": round(float(hi[0] - lo[0]), 3), "width": round(float(hi[2] - lo[2]), 3),
        "height": round(float(hi[1] - lo[1]), 3), "parts": sorted(built.lods[0].parts, key=part_rank),
        "pivots": built.pivots, "tris": [lod.tris for lod in built.lods],
        "key": hashlib.sha1(source_key.encode()).hexdigest()[:16], **more,
    }


def write_index(folder: Path, game: str, game_build: str, source: str, units: dict[str, dict]) -> Path:
    out = folder / "model-pack.json"
    for e in units.values():
        e.setdefault("gameBuild", game_build)
        e.setdefault("source", source)
    doc = {"format": "3dheat-model-pack", "version": 1, "game": game, "gameBuild": game_build, "source": source,
           "units": dict(sorted(units.items()))}
    tmp = out.with_suffix(".json.part")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out)
    return out
