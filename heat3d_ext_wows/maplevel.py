"""
A World of Warships map as a 3DHeat level: `<out>/<map>/<map>.glb` with `<map>.json` and the minimap beside it.

The `.glb` (glTF 2.0, one buffer) holds, in the replay tables' frame (glb x = game x east, y = game y up, z = -game z:
the tables' `flipZ`, so a ship's row lands where it sailed):

- `ground:<map>`: the terrain (heights from `terrain.bin` at full resolution, simplified where it is flat, kept
  under the island tiles: `sink_terrain`) with a baked colour image: the island tiles' own colours painted from
  above (`mapcolour`: the game's ground layers mixed by each tile's weight image, the weather's snow on upward
  faces), and where no tile lies a colour from heights and slopes (`ground_colour`: sea floor by depth, beach,
  land in the tiles' mean colour, rock on steep slopes, the trees' colour where they stand).
- `water:<map>`: the sea at height 0 over the whole terrain.
- `props:<map> <model>`: every placed model (island tiles, rocks, buildings, wharves, wrecks, boats, vehicles) as one
  instanced node per model in the game's own levels of detail and each placement's exact rows (`mapprops`).
- `plants:<map> <kind>`: each kind of tree or bush of `forest.bin` as one instanced node (`EXT_mesh_gpu_instancing`:
  every tree's place, turn and size) with a near and a far shape (`mapplants`).

Underwater models and plants, animals, birds, editor markers and effects are left out (`skip_reason`), and so is
the horizon's scenery and sky effects (clouds, auroras) reaching beyond the terrain's square or 300 units up.
"""

from __future__ import annotations

import io
import json
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from . import assetsbin, geometry, mapcolour, mapplants, mapprops, space
from .packglb import _Bin, simplify

FORMAT = "heat3d-wows-level"
COORDINATES = ("game units (the replays' own); glb (x, y, z) = game (x east, y up, -z north): z mirrored, "
               "matching heat3d-wows-replay tables with their flipZ hint")

#: detail -> (terrain grid step in native cells, terrain triangle budget, the island tiles' triangle budget when
#: painting the ground picture and sinking the terrain under them, ground image side).
DETAIL = {
    "low": (2, 300_000, 1600, 2048),
    "medium": (1, 900_000, 20_000, 4096),
    "high": (1, 2_000_000, 60_000, 8192),
}

#: How far the terrain is kept under the island tiles (game units, `sink_terrain`).
SINK = 0.25


# ------------------------------------------------------------------ terrain


def terrain_grid(t: space.Terrain, step: int) -> tuple[np.ndarray, np.ndarray]:
    """The terrain as a regular grid every `step` native cells (its last row and column always kept): vertices in
    the glb frame (x, y, -z) and triangles wound counter-clockwise seen from above."""
    n = t.heights.shape[0]
    idx = np.arange(0, n, step)
    if idx[-1] != n - 1:
        idx = np.append(idx, n - 1)
    h = t.heights[np.ix_(idx, idx)].astype(np.float64)
    m = len(idx)
    gx = t.x0 + idx * t.cell
    gz = t.z0 + idx * t.cell
    X, Z = np.meshgrid(gx, gz)
    v = np.stack([X.ravel(), h.ravel(), -Z.ravel()], axis=1)
    a = (np.arange(m - 1)[:, None] * m + np.arange(m - 1)[None, :]).ravel()
    # Rows run north in the game, i.e. towards -z in the glb: (a, a+1, a+m) is counter-clockwise from +y there.
    f = np.concatenate([np.stack([a, a + 1, a + m], 1), np.stack([a + 1, a + m + 1, a + m], 1)])
    return v, f.astype(np.int64)


def sink_terrain(t: space.Terrain, floor_under: Callable[[np.ndarray, np.ndarray, float], np.ndarray],
                 step: int) -> tuple[space.Terrain, int]:
    """The terrain kept `SINK` under the island tiles. `terrain.bin` is the ground the game's ships run aground on:
    over the islands it lies a little above the tiles (a flat shelf at 4 units under beaches and shallows, the
    hills half a unit to a few units over their rock), and the game draws the tiles. Drawn as it is, it buries the
    beaches under a stepped shelf; kept under the tiles, the tiles (the game's own island surfaces) show and the
    terrain only where no tile lies (the sea floor, a bank between tiles). `floor_under(x, z, reach)`: the lowest
    tile surface within `reach` of each point, +inf where none (`GroundSplat.floor_under`). Returns the new terrain
    and how many grid points were lowered."""
    n = t.heights.shape[0]
    gx = t.x0 + np.arange(n) * t.cell
    gz = t.z0 + np.arange(n) * t.cell
    X, Z = np.meshgrid(gx, gz)
    low = floor_under(X.ravel(), Z.ravel(), step * t.cell).reshape(n, n) - SINK
    lowered = low < t.heights
    h = np.where(lowered, low, t.heights).astype(np.float32)
    return space.Terrain(h, t.x0, t.z0, t.cell, t.chunks, t.low, t.high), int(lowered.sum())


def terrain_mesh(t: space.Terrain, step: int, budget: int) -> tuple[np.ndarray, np.ndarray]:
    """The terrain grid simplified to at most `budget` triangles (flat sea floor merged, slopes kept)."""
    v, f = terrain_grid(t, step)
    if len(f) <= budget:
        return v.astype(np.float32), f
    return simplify(v, f, budget, agg=7, border=True)


def vegetation(trees: np.ndarray, t: space.Terrain, side: int) -> np.ndarray:
    """Trees per pixel of a `side` x `side` image over the terrain (row 0 the north edge), blurred a little."""
    img = np.zeros((side, side), np.float32)
    if len(trees):
        px = ((trees[:, 0] - t.x0) / t.size * side).astype(np.int64)
        py = ((t.z0 + t.size - trees[:, 2]) / t.size * side).astype(np.int64)
        ok = (px >= 0) & (px < side) & (py >= 0) & (py < side)
        np.add.at(img, (py[ok], px[ok]), 1.0)
    for _ in range(2):  # a small box blur: a tree colours the ground around it
        img = (img + np.roll(img, 1, 0) + np.roll(img, -1, 0) + np.roll(img, 1, 1) + np.roll(img, -1, 1)) / 5
    return img


def _lerp(a, b, w):
    a = np.asarray(a, np.float32)
    b = np.asarray(b, np.float32)
    return a + (b - a) * np.asarray(w, np.float32)[..., None]


def sea_colour(h: np.ndarray) -> np.ndarray:
    """The sea floor's colour at height `h` (below 0): sand in the shallows, blue-grey deep down."""
    deep = np.clip(-np.asarray(h, np.float32) / 20.0, 0, 1) ** 0.7
    return _lerp((176, 168, 128), (40, 66, 84), deep)


def under_water(c: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Colours (bytes) of points at height `y` that the sea covers fading into the sea floor's colour within the
    first 2 units below the surface (a tile's skirt is painted for the shore, not for the bottom)."""
    w = np.clip(-np.asarray(y, np.float32) / 2.0, 0, 1)
    if not w.any():
        return c
    return np.clip(c + (sea_colour(y) - c) * w[:, None], 0, 255).astype(np.uint8)


#: The land's colours where a map gives none: (low, high, trees).
GRASS = ((96, 116, 66), (132, 120, 90), (56, 82, 44))


def land_palette(mean: np.ndarray | None, trees: tuple | None = None) -> tuple:
    """(low, high, trees) land colours from the island tiles' mean colour (`mean`, RGB) and the trees' leaves:
    the low land in the tiles' colour, the heights a little lighter and greyer. GRASS where there is no mean."""
    if mean is None:
        return GRASS if trees is None else (GRASS[0], GRASS[1], tuple(trees))
    m = np.asarray(mean, np.float32)
    high = m + (np.array([140, 134, 126], np.float32) - m) * 0.3
    tree = trees if trees is not None else tuple((m * 0.7).astype(int))
    return tuple(int(x) for x in m), tuple(int(x) for x in high), tuple(int(x) for x in tree)


def ground_colour(t: space.Terrain, side: int, trees: np.ndarray | None = None, palette: tuple = GRASS) -> np.ndarray:
    """The ground's colour as an RGB image over the terrain, north at the top: sea floor by depth (sand in the
    shallows, blue-grey deep down), a beach up to 1.2 units, the land in `palette` (low rising to high, the trees'
    colour under trees), rock on slopes."""
    s = (np.arange(side) + 0.5) / side * t.size
    X, Z = np.meshgrid(t.x0 + s, t.z0 + t.size - s)
    h = t.sample(X, Z).astype(np.float32)
    px = t.size / side
    gz, gx = np.gradient(h, px)
    slope = np.hypot(gx, gz)
    top = max(float(h.max()), 5.0)
    sea = sea_colour(h)
    land_up = np.clip(h / top, 0, 1)
    low, high, tree_rgb = palette
    land = _lerp(low, high, land_up ** 0.8)
    rock = np.clip((slope - 0.5) / 0.9, 0, 1)
    land = _lerp(land, (122, 118, 112), rock)
    if trees is not None and len(trees):
        v = vegetation(trees, t, side)
        cover = np.clip(v / max(1e-6, (px * px) * 0.06), 0, 1)
        land = _lerp(land, tree_rgb, cover * (1 - rock) * 0.85)
    beach = _lerp((194, 180, 132), land, np.clip((h - 0.6) / 0.8, 0, 1))
    out = np.where((h < 0)[..., None], sea, beach)
    return np.clip(out, 0, 255).astype(np.uint8)


# ------------------------------------------------------------------ placed models


SKIP = (("/underwater/", "under water"), ("/animals/", "animal"), ("YMC0", "editor marker"), ("/speedtree/", "tree"),
        ("/effects/", "effect"))


def skip_reason(path: str) -> str | None:
    """Why a placed model is left out (under water, an animal, a vehicle, a boat ...), or None when it is drawn."""
    for key, why in SKIP:
        if key in path:
            return why
    return None


def group_of(path: str) -> str:
    """`rocks` (the natural tiles islands are built of) or `buildings` (everything else drawn: buildings, wharves,
    fences, and the wrecks and cars that stand as scenery)."""
    return "rocks" if "/nature/" in path else "buildings"


def family_of(path: str) -> str:
    """What a placed model is, for the level's `extras.family`: rock, wreck, vehicle, fence or building."""
    if "/nature/" in path:
        return "rock"
    if "/ship/" in path:
        return "wreck"
    if "/vehicle/" in path:
        return "vehicle"
    if "/misc/fence" in path:
        return "fence"
    return "building"


@dataclass
class Source:
    """One placed model to draw: what it is (`path`, for the rules above), its visual and geometry."""

    path: str
    visual: assetsbin.Visual
    geometry: geometry.Geometry


def lod_for(vis: assetsbin.Visual, geo: geometry.Geometry, budget: int) -> list[str]:
    """The render sets of the finest level with at most `budget` triangles, else of the coarsest level."""
    levels = vis.lods or [(0.0, list(vis.render_sets))]
    counts = []
    for _d, names in levels:
        n = 0
        for rn in names:
            rs = vis.render_sets.get(rn)
            if rs is not None and geo.has(rs.vertices, rs.indices):
                n += geo.imaps[rs.indices][2] // 3
        counts.append(n)
    for (_d, names), n in zip(levels, counts):
        if 0 < n <= budget:
            return names
    nonzero = [names for (_d, names), n in zip(levels, counts) if n > 0]
    return nonzero[-1] if nonzero else []


def placed_mesh(src: Source, matrix: np.ndarray, budget: int, colour: Callable[[str], tuple[int, int, int]],
                look: Callable[[str], "mapcolour.TileLook | None"] | None = None
                ) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """A placed model in the glb frame: vertices, triangles, per-vertex colour (RGB bytes). Render sets whose
    material `look` knows (island tiles) are coloured per vertex from their texture coordinates and normals."""
    vs, fs, cs = [], [], []
    tiles = []  # (first vertex, count, look, uv)
    base = 0
    for rn in lod_for(src.visual, src.geometry, budget):
        rs = src.visual.render_sets.get(rn)
        if rs is None or not src.geometry.has(rs.vertices, rs.indices):
            continue
        pos, idx, _bones = src.geometry.mesh(rs.vertices, rs.indices)
        if not len(idx):
            continue
        node = src.visual.node(rs.nodes[0]) if rs.nodes else None
        m = matrix if node is None else node @ matrix
        p = np.c_[pos, np.ones(len(pos))] @ m
        vs.append(p[:, :3])
        fs.append(idx + base)
        cs.append(np.tile(np.asarray(colour(rs.mfm), np.uint8), (len(pos), 1)))
        tl = look(rs.mfm) if look is not None and rs.mfm else None
        uv = src.geometry.uv(rs.vertices) if tl is not None else None
        if tl is not None and uv is not None and len(uv) == len(pos):
            tiles.append((base, len(pos), tl, uv))
        base += len(pos)
    if not vs:
        return None
    v = np.concatenate(vs)
    f = np.concatenate(fs)
    if np.linalg.det(matrix[:3, :3]) < 0:  # a mirrored placement keeps its faces outward
        f = f[:, ::-1]
    v[:, 2] = -v[:, 2]
    f = f[:, ::-1].copy()
    c = np.concatenate(cs)
    if tiles:
        up = mapcolour.vertex_normals_up(v, f)
        for at, n, tl, uv in tiles:
            c[at:at + n] = under_water(tl.colour(uv, up[at:at + n]), v[at:at + n, 1])
    return v, f, c


#: How far a placed model may reach past the terrain's square, and above the sea, and stay in the level.
REACH = 100.0
CEILING = 300.0


def within(v: np.ndarray, t: space.Terrain) -> bool:
    """Whether a placed model (glb frame) stays on the map: within REACH of the terrain's square and below CEILING
    (sky effects - clouds, auroras - and the horizon's scenery do not)."""
    lo, hi = v.min(0), v.max(0)
    x0, x1 = t.x0 - REACH, t.x0 + t.size + REACH
    z0, z1 = -(t.z0 + t.size) - REACH, -t.z0 + REACH
    return bool(lo[0] >= x0 and hi[0] <= x1 and lo[2] >= z0 and hi[2] <= z1 and hi[1] <= CEILING and lo[1] >= -CEILING)


@dataclass
class Group:
    v: list = field(default_factory=list)
    f: list = field(default_factory=list)
    c: list = field(default_factory=list)
    n: int = 0
    models: int = 0

    def add(self, v, f, c):
        self.v.append(v)
        self.f.append(f + self.n)
        self.c.append(c)
        self.n += len(v)
        self.models += 1

    def arrays(self):
        return np.concatenate(self.v).astype(np.float32), np.concatenate(self.f), np.concatenate(self.c)

    @property
    def tris(self) -> int:
        return int(sum(len(f) for f in self.f))


# ------------------------------------------------------------------ glb


def _tris(shape) -> np.ndarray:
    """A shape's triangles: (v, f, colour) or a dict with `f`."""
    return shape["f"] if isinstance(shape, dict) else shape[1]


def _normals(v: np.ndarray, f: np.ndarray) -> np.ndarray:
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    fn = np.cross(b - a, c - a).astype(np.float64)
    vn = np.zeros((len(v), 3), np.float64)
    for k in range(3):
        np.add.at(vn, f[:, k], fn)
    ln = np.linalg.norm(vn, axis=1, keepdims=True)
    return np.where(ln > 0, vn / np.maximum(ln, 1e-12), [0, 1, 0]).astype(np.float32)


def write_glb(path: Path, parts: list[dict], image: bytes | None, extras: dict,
              plants: list | None = None, map_name: str = "") -> int:
    """A level `.glb`: each part {name, v, f, uv?, col?} a node and mesh; parts with `uv` use the one ground image
    (JPEG), parts with `col` draw their vertex colours. Each of `plants` (`mapplants.PlantKind`) is a node
    `plants:<map> <kind>` with `EXT_mesh_gpu_instancing` (TRANSLATION, ROTATION as normalised shorts, SCALE) over
    its near shape, its far shape's mesh in `extras.lods`."""
    b = _Bin()
    meshes, nodes, materials, textures, images = [], [], [], [], []
    if image is not None:
        iv = b.add(image, 0)
        b.views[iv].pop("target", None)
        images.append({"bufferView": iv, "mimeType": "image/jpeg"})
        textures.append({"source": 0, "sampler": 0})
        materials.append({"name": "ground", "pbrMetallicRoughness": {"baseColorTexture": {"index": 0},
                                                                     "metallicFactor": 0.0, "roughnessFactor": 1.0}})
    materials.append({"name": "plain", "pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 1.0}})
    materials.append({"name": "water", "pbrMetallicRoughness": {"baseColorFactor": [0.11, 0.25, 0.36, 0.8],
                                                                "metallicFactor": 0.0, "roughnessFactor": 0.3},
                      "alphaMode": "BLEND"})
    plain, water = len(materials) - 2, len(materials) - 1
    for part in parts:
        v = np.ascontiguousarray(part["v"], np.float32)
        f = np.ascontiguousarray(part["f"], np.uint32).reshape(-1)
        pv = b.add(v.tobytes(), 34962)
        b.accessors.append({"bufferView": pv, "componentType": 5126, "count": len(v), "type": "VEC3",
                            "min": v.min(0).tolist(), "max": v.max(0).tolist()})
        attrs = {"POSITION": len(b.accessors) - 1}
        mat = water if part["name"].startswith("water:") else plain
        if part.get("uv") is not None and image is not None:
            uv = np.ascontiguousarray(part["uv"], np.float32)
            b.accessors.append({"bufferView": b.add(uv.tobytes(), 34962), "componentType": 5126,
                                "count": len(uv), "type": "VEC2"})
            attrs["TEXCOORD_0"] = len(b.accessors) - 1
            mat = 0
        if part.get("col") is not None:
            col = np.ascontiguousarray(part["col"], np.uint8)
            b.accessors.append({"bufferView": b.add(col.tobytes(), 34962), "componentType": 5121,
                                "normalized": True, "count": len(col), "type": "VEC3"})
            attrs["COLOR_0"] = len(b.accessors) - 1
        b.accessors.append({"bufferView": b.add(f.tobytes(), 34963), "componentType": 5125, "count": len(f),
                            "type": "SCALAR"})
        meshes.append({"name": part["name"], "primitives": [{"attributes": attrs, "indices": len(b.accessors) - 1,
                                                             "material": mat, "mode": 4}]})
        nodes.append({"name": part["name"], "mesh": len(meshes) - 1})

    # The kinds' images (`PlantKind.images` / `PropKind.images`: key -> a PNG with alpha, drawn cut out, or
    # (encoded image, mime type, cut-out cutoff or None, double sided)), each once: one texture and one material.
    textured: dict[str, int] = {}

    def material_for(key: str, entry) -> int:
        if key not in textured:
            data, mime, cutoff, double = (entry, "image/png", 0.5, True) if isinstance(entry, bytes) else entry
            iv = b.add(data, 0)
            b.views[iv].pop("target", None)
            images.append({"bufferView": iv, "mimeType": mime})
            textures.append({"source": len(images) - 1, "sampler": 0})
            mat = {"name": key, "pbrMetallicRoughness": {
                "baseColorTexture": {"index": len(textures) - 1}, "metallicFactor": 0.0, "roughnessFactor": 1.0}}
            if cutoff is not None:
                mat.update(alphaMode="MASK", alphaCutoff=float(cutoff))
            if double:
                mat["doubleSided"] = True
            materials.append(mat)
            textured[key] = len(materials) - 1
        return textured[key]

    def shape_mesh(name: str, shape, pngs: dict | None = None) -> int:
        """A shape as a mesh: (v, f, colour bytes), or a dict {v, f, c, n?, uv?, image?, prims?}: `image` names
        one of `pngs` the whole shape draws (the game's trees); `prims` [(first face, faces, key or None)] splits
        it into primitives, each drawing its key's picture or its vertex colours (the placed models' materials)."""
        tex = None
        prims = None
        if isinstance(shape, dict):
            v, f, c = shape["v"], shape["f"], shape["c"]
            n = shape.get("n")
            if shape.get("uv") is not None and pngs and shape.get("image") in pngs:
                tex = (np.ascontiguousarray(shape["uv"], np.float32), material_for(shape["image"], pngs[shape["image"]]))
            elif shape.get("uv") is not None and shape.get("prims") and pngs:
                prims = shape["prims"]
                tex = (np.ascontiguousarray(shape["uv"], np.float32), None)
        else:
            v, f, c = shape
            n = None
        v = np.ascontiguousarray(v, np.float32)
        n = _normals(v, np.asarray(f, np.int64)) if n is None else np.ascontiguousarray(n, np.float32)
        acc = []
        for data, comp, typ, extra in ((v, 5126, "VEC3", {"min": v.min(0).tolist(), "max": v.max(0).tolist()}),
                                       (n, 5126, "VEC3", {}), (np.ascontiguousarray(c, np.uint8), 5121, "VEC3",
                                                              {"normalized": True})):
            b.accessors.append({"bufferView": b.add(data.tobytes(), 34962), "componentType": comp,
                                "count": len(data), "type": typ, **extra})
            acc.append(len(b.accessors) - 1)
        attrs = {"POSITION": acc[0], "NORMAL": acc[1], "COLOR_0": acc[2]}
        if tex is not None:
            b.accessors.append({"bufferView": b.add(tex[0].tobytes(), 34962), "componentType": 5126,
                                "count": len(tex[0]), "type": "VEC2"})
            attrs["TEXCOORD_0"] = len(b.accessors) - 1
        # Short indices where they fit (every placed model's level, nearly), long ones otherwise.
        short = len(v) < 65536
        f = np.asarray(f)
        pieces = [(0, len(f), None if tex is None else tex[1])] if prims is None else \
            [(f0, nf, None if key is None or key not in pngs else material_for(key, pngs[key])) for f0, nf, key in prims]
        out = []
        for f0, nf, mat in pieces:
            if nf <= 0:
                continue
            fi = np.ascontiguousarray(f[f0:f0 + nf], np.uint16 if short else np.uint32).reshape(-1)
            b.accessors.append({"bufferView": b.add(fi.tobytes(), 34963), "componentType": 5123 if short else 5125,
                                "count": len(fi), "type": "SCALAR"})
            pa = attrs if mat is not None or "TEXCOORD_0" not in attrs else \
                {k: x for k, x in attrs.items() if k != "TEXCOORD_0"}
            out.append({"attributes": pa, "indices": len(b.accessors) - 1,
                        "material": plain if mat is None else mat, "mode": 4})
        meshes.append({"name": name, "primitives": out})
        return len(meshes) - 1

    for pk in plants or []:
        # Trees (`mapplants.PlantKind`: a near and a far shape, turns as normalised shorts, one size a tree) and
        # placed models (`mapprops.PropKind`: the game's levels finest first with their distances, full rotations,
        # a size per axis) alike: the node's mesh its finest shape, `extras.lods` the coarser ones.
        prefix = getattr(pk, "prefix", "plants")
        label = f"{prefix}:{map_name} {pk.name}"
        shapes = list(getattr(pk, "lods", None) or [pk.near, pk.far])
        pngs = getattr(pk, "images", None)
        ids_mesh = [shape_mesh(label if i == 0 else f"{label} lod{i}", sh, pngs) for i, sh in enumerate(shapes)]
        t = np.ascontiguousarray(pk.translation, np.float32)
        rot = np.asarray(pk.rotation)
        r = np.ascontiguousarray(rot, np.int16 if rot.dtype == np.int16 else np.float32)
        scale = np.asarray(pk.scale, np.float32)
        sc = np.ascontiguousarray(scale if scale.ndim == 2 else np.repeat(scale[:, None], 3, 1), np.float32)
        ids = []
        for data, comp, typ, extra in ((t, 5126, "VEC3", {"min": t.min(0).tolist(), "max": t.max(0).tolist()}),
                                       (r, 5122 if r.dtype == np.int16 else 5126, "VEC4",
                                        {"normalized": True} if r.dtype == np.int16 else {}),
                                       (sc, 5126, "VEC3", {})):
            b.accessors.append({"bufferView": b.add(data.tobytes(), 0), "componentType": comp, "count": len(data),
                                "type": typ, **extra})
            b.views[b.accessors[-1]["bufferView"]].pop("target", None)
            ids.append(len(b.accessors) - 1)
        ex = {"kind": pk.name, "family": pk.family, "lods": ids_mesh[1:], "height": round(pk.height, 4),
              "count": pk.count}
        dists = getattr(pk, "lod_distances", None)
        if dists:
            ex["lodDistances"] = [round(float(d), 3) for d in dists]
        if getattr(pk, "levels", None):
            ex["levels"] = list(pk.levels)
        attrs = {"TRANSLATION": ids[0], "ROTATION": ids[1], "SCALE": ids[2]}
        rows = getattr(pk, "rows", None)
        if rows is not None:
            # Each placement's exact affine rows (`mapprops`): a stretch along the world's axes TRS cannot say.
            for k in range(3):
                row = np.ascontiguousarray(rows[:, k, :], np.float32)
                b.accessors.append({"bufferView": b.add(row.tobytes(), 0), "componentType": 5126, "count": len(row),
                                    "type": "VEC4"})
                b.views[b.accessors[-1]["bufferView"]].pop("target", None)
                attrs[f"_ROW{k}"] = len(b.accessors) - 1
        nodes.append({"name": label, "mesh": ids_mesh[0],
                      "extensions": {"EXT_mesh_gpu_instancing": {"attributes": attrs}},
                      "extras": ex})
    gltf = {
        "asset": {"version": "2.0", "generator": extras.get("source", "heat3d-wows-replay"), "extras": extras},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(nodes)))}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": materials,
        "accessors": b.accessors,
        "bufferViews": b.views,
        "buffers": [{"byteLength": b.size}],
    }
    if images:
        gltf.update(images=images, textures=textures, samplers=[{"magFilter": 9729, "minFilter": 9987}])
    if plants:
        gltf["extensionsUsed"] = ["EXT_mesh_gpu_instancing"]
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * ((-len(js)) % 4)
    body = b"".join(b.chunks)
    body += b"\0" * ((-len(body)) % 4)
    total = 12 + 8 + len(js) + 8 + len(body)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".glb.tmp")
    with tmp.open("wb") as fh:
        fh.write(struct.pack("<4sII", b"glTF", 2, total))
        fh.write(struct.pack("<I4s", len(js), b"JSON"))
        fh.write(js)
        fh.write(struct.pack("<I4s", len(body), b"BIN\0"))
        fh.write(body)
    tmp.replace(path)
    return total


def jpeg(img: np.ndarray, quality: int = 88) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.fromarray(img).save(out, "JPEG", quality=quality, optimize=True)
    return out.getvalue()


# ------------------------------------------------------------------ the level


@dataclass
class MapFiles:
    """What one map is made of, as bytes (from the install, or a test's fixtures)."""

    name: str
    settings: bytes
    terrain: bytes
    space: bytes | None = None
    forest: bytes | None = None
    minimap: bytes | None = None
    title: str = ""
    game_build: str = ""
    ubersettings: bytes | None = None


def read_trees(data: bytes | None) -> np.ndarray:
    """`forest.bin`'s tree positions (n, 3), game frame: u32 kinds, u32, three pointers (each from its own field:
    the kinds' names, the trees, ...), u64 trees; then 16 bytes a tree, x y z and a packed turn and size."""
    if not data or len(data) < 40:
        return np.zeros((0, 3), np.float32)
    _kinds, _x, _names, at, count = struct.unpack_from("<IIQQQ", data, 0)
    at += 16
    if count <= 0 or at <= 0 or at + 16 * count > len(data):
        return np.zeros((0, 3), np.float32)
    return np.frombuffer(data, "<f4", 4 * count, at).reshape(-1, 4)[:, :3].copy()


def play_area(name: str, bounds: space.Bounds | None, t: space.Terrain) -> dict:
    """The square the minimap shows (and ships sail in): the space's bounds less two chunks on every side, as the
    game's minimaps line up with the terrain (checked on every map of the install: `tools/check_wows_levels.py`)."""
    if bounds is None:
        half = t.size / 2
        return {"x": [-half, half], "z": [-half, half]}
    c = space.CHUNK
    if bounds.max_x - bounds.min_x < 4 or bounds.max_z - bounds.min_z < 4:  # too small for a border: all of it
        return {"x": [bounds.min_x * c, (bounds.max_x + 1) * c], "z": [bounds.min_z * c, (bounds.max_z + 1) * c]}
    return {"x": [(bounds.min_x + 2) * c, (bounds.max_x - 1) * c], "z": [(bounds.min_z + 2) * c, (bounds.max_z - 1) * c]}


def build(files: MapFiles, out: Path, *, detail: str = "medium", sources: Callable[[int], Source | None] | None = None,
          colour: Callable[[str], tuple[int, int, int]] | None = None, source: str = "heat3d-wows-replay",
          look: Callable[[str], "mapcolour.TileLook | None"] | None = None,
          plant_box: Callable[[str], tuple | None] | None = None,
          plant_colours: Callable[[str, str], tuple] | None = None, plants: bool = True,
          plant_tree: Callable[[str, str], tuple | None] | None = None,
          texture: Callable | None = None, images: dict | None = None,
          log: Callable[[str], None] = lambda _t: None) -> dict:
    """Writes `<out>/<map>/<map>.glb`, `<map>.json` and `<map>_minimap.png`; returns the JSON document.
    `sources(id)` gives a placed model's visual and geometry (None: not drawn); `look(mfm)` an island tile
    material's colours (None: not a tile); `plant_box(stsdk)` and `plant_colours(stsdk, kind)` a plant kind's size
    and (leaves, trunk) colours, `plant_tree(stsdk, kind)` the game's tree (`mapplants.plant_kinds`' `tree_of`);
    `plants=False` leaves the trees out. `texture` and `images` are `mapprops.Builder`'s: the placed models'
    pictures (island tiles baked from their layers, others their material's own)."""
    t0 = time.time()
    step, budget, tile_budget, side = DETAIL[detail]
    settings = space.read_settings(files.settings)
    terrain = space.read_terrain(files.terrain, settings.chunk)
    secs: dict[str, float] = {}

    t = time.time()
    forest = mapplants.read_forest(files.forest)
    on_land = np.ones(len(forest.xyz), bool)
    for k in forest.kinds:
        if k.underwater:
            on_land[k.first:k.first + k.count] = False
    land_trees = forest.xyz[on_land & (forest.xyz[:, 1] > 0.2)] if len(forest.xyz) else forest.xyz
    splat = mapcolour.GroundSplat(terrain.x0, terrain.z0, terrain.size, side)
    tiles_painted = 0

    t = time.time()
    groups = {"rocks": Group(), "buildings": Group()}
    props = mapprops.Builder(detail, colour or (lambda _m: (140, 136, 128)), look, texture,
                             images if images is not None else {})
    families: dict[str, int] = {}
    left_out: dict[str, int] = {}
    unknown = 0
    instances = space.read_instances(files.space) if files.space else []
    for inst in instances:
        src = sources(inst.id) if sources else None
        if src is None:
            unknown += 1
            continue
        why = skip_reason(src.path)
        tx, _ty, tz = inst.matrix[3, :3]
        if not why and not (terrain.x0 <= tx <= terrain.x0 + terrain.size and terrain.z0 <= tz <= terrain.z0 + terrain.size):
            why = "outside the map"  # the horizon's scenery (far mountains), beyond the terrain
        if why:
            left_out[why] = left_out.get(why, 0) + 1
            continue
        g = group_of(src.path)
        tiles = g == "rocks" and look is not None and any(look(rs.mfm) for rs in src.visual.render_sets.values()
                                                         if rs.mfm)
        # The placement melted at a coarse level: to see that it stays on the map and to paint the ground picture.
        got = placed_mesh(src, inst.matrix, tile_budget if tiles else 0, colour or (lambda _m: (140, 136, 128)),
                          look if tiles else None)
        if got is None:
            continue
        if not within(got[0], terrain):
            left_out["outside the map"] = left_out.get("outside the map", 0) + 1
            continue
        groups[g].models += 1
        fam = family_of(src.path)
        families[fam] = families.get(fam, 0) + 1
        # Drawn as an instance of its model, in the game's own levels of detail (`mapprops`).
        props.add(src.path, fam, src.visual, src.geometry, inst.matrix, g == "rocks")
        if tiles:
            splat.add(*got)
            tiles_painted += 1
    prop_kinds = props.kinds()
    secs["models"] = round(time.time() - t, 2)

    t = time.time()
    shown, sunk = sink_terrain(terrain, splat.floor_under, step) if tiles_painted else (terrain, 0)
    tv, tf = terrain_mesh(shown, step, budget)
    uv = np.stack([(tv[:, 0] - terrain.x0) / terrain.size, (tv[:, 2] + terrain.z0 + terrain.size) / terrain.size], 1)
    secs["terrain"] = round(time.time() - t, 2)
    log(f"{files.name}: terrain {len(tf):,} triangles, {sunk:,} points kept under the island tiles")

    t = time.time()
    kinds, plants_left = [], {}
    if plants and len(forest.xyz):
        def keep(xyz):
            return ((xyz[:, 0] >= terrain.x0) & (xyz[:, 0] <= terrain.x0 + terrain.size)
                    & (xyz[:, 2] >= terrain.z0) & (xyz[:, 2] <= terrain.z0 + terrain.size))

        kinds, plants_left = mapplants.plant_kinds(
            forest, plant_box or (lambda _p: None),
            plant_colours or (lambda _p, n: mapplants.kind_colours(None, n)), keep, plant_tree)
    secs["plants"] = round(time.time() - t, 2)

    t = time.time()
    cov = splat.coverage
    above = cov & (splat.top > 0.5)
    tile_mean = splat.rgb[above].mean(0) if above.sum() > 64 else None
    leaves = None
    if kinds:
        w = np.array([k.count for k in kinds], np.float64)
        leaves = tuple(int(x) for x in (np.array([k.near[2][0] for k in kinds], np.float64) * w[:, None]).sum(0)
                       / w.sum())
    palette = land_palette(tile_mean, leaves)
    img = splat.over(ground_colour(terrain, side, land_trees, palette)) if tiles_painted else \
        ground_colour(terrain, side, land_trees, palette)
    image = jpeg(img)
    secs["groundColour"] = round(time.time() - t, 2)
    log(f"{files.name}: ground image {side} px, {tiles_painted} tiles painted, "
        f"{sum(k.count for k in kinds):,} plants in {len(kinds)} kinds")

    name = files.name
    half = terrain.size / 2
    water = {"name": f"water:{name}",
             "v": np.array([[-half, 0, -half], [half, 0, -half], [half, 0, half], [-half, 0, half]], np.float32),
             "f": np.array([[0, 3, 1], [1, 3, 2]], np.int64)}
    parts = [{"name": f"ground:{name}", "v": tv, "f": tf, "uv": uv}]
    parts.append(water)

    folder = out / name
    extras = {"source": source, "game": "wows", "gameBuild": files.game_build, "level": name,
              "coordinates": COORDINATES, "waterLevel": 0.0}
    t = time.time()
    glb_bytes = write_glb(folder / f"{name}.glb", parts, image, extras, list(kinds) + prop_kinds, name)
    secs["write"] = round(time.time() - t, 2)
    if files.minimap:
        (folder / f"{name}_minimap.png").write_bytes(files.minimap)
    area = play_area(name, settings.bounds, terrain)
    b = settings.bounds
    doc = {
        "format": FORMAT,
        "source": source,
        "gameBuild": files.game_build,
        "level": name,
        "title": files.title,
        "coordinates": COORDINATES,
        "detail": detail,
        "waterLevel": 0.0,
        "bounds": {
            "terrain": {"x": [terrain.x0, terrain.x0 + terrain.size], "z": [terrain.z0, terrain.z0 + terrain.size],
                        "height": [terrain.low, terrain.high], "cell": terrain.cell, "chunks": terrain.chunks},
            "space": None if b is None else {"x": [b.min_x * space.CHUNK, (b.max_x + 1) * space.CHUNK],
                                             "z": [b.min_z * space.CHUNK, (b.max_z + 1) * space.CHUNK]},
            "playable": area,
        },
        "maps": [] if not files.minimap else [{
            "kind": "minimap", "file": f"{name}_minimap.png", "gameRect": area, "imageTopIs": "north (game z max)"}],
        "parts": {
            "terrain": {"triangles": int(len(tf)), "grid": int(terrain.heights.shape[0]), "step": step,
                        "underTiles": sunk},
            "groundColour": {"pixels": side, "trees": int(len(land_trees)), "tilesPainted": tiles_painted,
                             "paintedShare": round(float(cov.mean()), 4),
                             "landColour": None if tile_mean is None else [int(x) for x in tile_mean]},
            "plants": {"kinds": [{"name": k.name, "family": k.family, "trees": k.count,
                                  "height": round(k.height, 3), "nearTriangles": int(len(k.near[1])),
                                  "farTriangles": int(len(k.far[1])),
                                  "levels": k.levels or ["built near", "built far"],
                                  "triangles": [int(len(_tris(s))) for s in (k.lods or [k.near, k.far])],
                                  "lodDistances": None if not k.lod_distances else
                                  [round(float(d), 2) for d in k.lod_distances]} for k in kinds],
                       "trees": int(sum(k.count for k in kinds)), "leftOut": dict(sorted(plants_left.items()))},
            "rocks": {"models": groups["rocks"].models,
                      "kinds": sum(1 for k in prop_kinds if k.family == "rock"),
                      "finestTriangles": sum(k.triangles[0] for k in prop_kinds if k.family == "rock")},
            "buildings": {"models": groups["buildings"].models,
                          "kinds": sum(1 for k in prop_kinds if k.family != "rock"),
                          "finestTriangles": sum(k.triangles[0] for k in prop_kinds if k.family != "rock")},
            "placed models": {"placements": int(sum(k.count for k in prop_kinds)), "byFamily": dict(sorted(families.items())),
                              "kinds": [{"name": k.name, "family": k.family, "placed": k.count,
                                         "triangles": k.triangles, "lodDistances": k.lod_distances}
                                        for k in prop_kinds]},
            "leftOut": dict(sorted(left_out.items())),
            "unresolved": unknown,
            "placed": len(instances),
        },
        "trianglesTotal": int(sum(len(p["f"]) for p in parts)),
        "trianglesStored": int(sum(len(p["f"]) for p in parts) + sum(sum(k.triangles) for k in prop_kinds)
                               + sum(sum(len(_tris(s)) for s in (k.lods or [k.near, k.far])) for k in kinds)),
        "glbBytes": glb_bytes,
        "secondsBy": secs,
        "seconds": round(time.time() - t0, 2),
    }
    (folder / f"{name}.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return doc
