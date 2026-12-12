"""
A World of Warships map as a 3DHeat level: `<out>/<map>/<map>.glb` with `<map>.json` and the minimap beside it.

The `.glb` (glTF 2.0, one buffer) holds, in the replay tables' frame (glb x = game x east, y = game y up, z = -game z:
the tables' `flipZ`, so a ship's row lands where it sailed):

- `ground:<map>`: the terrain (heights from `terrain.bin`, simplified where it is flat) with a baked colour image:
  the island tiles' own colours painted from above (`mapcolour`: the game's ground layers mixed by each tile's
  weight image, the weather's snow on upward faces), and where no tile lies a colour from heights and slopes
  (`ground_colour`: sea floor by depth, beach, land in the tiles' mean colour, rock on steep slopes, the trees'
  colour where they stand).
- `ground:<map> rocks`: the space's rock and cliff models (`nature/tile`), one level of detail picked per model by
  a triangle budget; island tiles coloured per vertex as above, other models in their material's mean colour
  (COLOR_0).
- `plants:<map> <kind>`: each kind of tree or bush of `forest.bin` as one instanced node (`EXT_mesh_gpu_instancing`:
  every tree's place, turn and size) with a near and a far shape (`mapplants`).
- `structure:<map> buildings`: buildings, lighthouses, landmarks, wharves, as the rocks.
- `water:<map>`: the sea at height 0 over the whole terrain.

Underwater models and plants, animals, birds, vehicles and boats are left out (`skip_reason`), and so is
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

from . import assetsbin, geometry, mapcolour, mapplants, space
from .packglb import _Bin, simplify

FORMAT = "heat3d-wows-level"
COORDINATES = ("game units (the replays' own); glb (x, y, z) = game (x east, y up, -z north): z mirrored, "
               "matching heat3d-wows-replay tables with their flipZ hint")

#: detail -> (terrain grid step in native cells, terrain triangle budget, rock LOD budget, building LOD budget,
#: ground image side).
DETAIL = {
    "low": (4, 250_000, 160, 500, 2048),
    "medium": (2, 700_000, 320, 1500, 4096),
    "high": (1, 2_000_000, 1300, 5000, 8192),
}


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


SKIP = (("/underwater/", "under water"), ("/animals/", "animal"), ("/vehicle/", "vehicle"), ("/ship/", "boat"),
        ("/misc/fence", "fence"), ("YMC0", "editor marker"), ("/speedtree/", "tree"), ("/effects/", "effect"))


def skip_reason(path: str) -> str | None:
    """Why a placed model is left out (under water, an animal, a vehicle, a boat ...), or None when it is drawn."""
    for key, why in SKIP:
        if key in path:
            return why
    return None


def group_of(path: str) -> str:
    """`rocks` (the natural tiles islands are built of) or `buildings` (everything else drawn)."""
    return "rocks" if "/nature/" in path else "buildings"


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

    def shape_mesh(name: str, shape: tuple) -> int:
        v, f, c = shape
        v = np.ascontiguousarray(v, np.float32)
        n = _normals(v, np.asarray(f, np.int64))
        acc = []
        for data, comp, typ, extra in ((v, 5126, "VEC3", {"min": v.min(0).tolist(), "max": v.max(0).tolist()}),
                                       (n, 5126, "VEC3", {}), (np.ascontiguousarray(c, np.uint8), 5121, "VEC3",
                                                              {"normalized": True})):
            b.accessors.append({"bufferView": b.add(data.tobytes(), 34962), "componentType": comp,
                                "count": len(data), "type": typ, **extra})
            acc.append(len(b.accessors) - 1)
        fi = np.ascontiguousarray(f, np.uint32).reshape(-1)
        b.accessors.append({"bufferView": b.add(fi.tobytes(), 34963), "componentType": 5125, "count": len(fi),
                            "type": "SCALAR"})
        meshes.append({"name": name, "primitives": [{"attributes": {"POSITION": acc[0], "NORMAL": acc[1],
                                                                    "COLOR_0": acc[2]},
                                                     "indices": len(b.accessors) - 1, "material": plain, "mode": 4}]})
        return len(meshes) - 1

    for pk in plants or []:
        label = f"plants:{map_name} {pk.name}"
        near = shape_mesh(label, pk.near)
        far = shape_mesh(f"{label} far", pk.far)
        t = np.ascontiguousarray(pk.translation, np.float32)
        r = np.ascontiguousarray(pk.rotation, np.int16)
        sc = np.ascontiguousarray(np.repeat(np.asarray(pk.scale, np.float32)[:, None], 3, 1))
        ids = []
        for data, comp, typ, extra in ((t, 5126, "VEC3", {"min": t.min(0).tolist(), "max": t.max(0).tolist()}),
                                       (r, 5122, "VEC4", {"normalized": True}), (sc, 5126, "VEC3", {})):
            b.accessors.append({"bufferView": b.add(data.tobytes(), 0), "componentType": comp, "count": len(data),
                                "type": typ, **extra})
            b.views[b.accessors[-1]["bufferView"]].pop("target", None)
            ids.append(len(b.accessors) - 1)
        nodes.append({"name": label, "mesh": near,
                      "extensions": {"EXT_mesh_gpu_instancing": {"attributes": {
                          "TRANSLATION": ids[0], "ROTATION": ids[1], "SCALE": ids[2]}}},
                      "extras": {"kind": pk.name, "family": pk.family, "lods": [far], "height": round(pk.height, 4),
                                 "count": pk.count}})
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
          log: Callable[[str], None] = lambda _t: None) -> dict:
    """Writes `<out>/<map>/<map>.glb`, `<map>.json` and `<map>_minimap.png`; returns the JSON document.
    `sources(id)` gives a placed model's visual and geometry (None: not drawn); `look(mfm)` an island tile
    material's colours (None: not a tile); `plant_box(stsdk)` and `plant_colours(stsdk, kind)` a plant kind's size
    and (leaves, trunk) colours; `plants=False` leaves the trees out."""
    t0 = time.time()
    step, budget, rock_budget, building_budget, side = DETAIL[detail]
    settings = space.read_settings(files.settings)
    terrain = space.read_terrain(files.terrain, settings.chunk)
    secs: dict[str, float] = {}

    t = time.time()
    tv, tf = terrain_mesh(terrain, step, budget)
    uv = np.stack([(tv[:, 0] - terrain.x0) / terrain.size, (tv[:, 2] + terrain.z0 + terrain.size) / terrain.size], 1)
    secs["terrain"] = round(time.time() - t, 2)
    t = time.time()
    forest = mapplants.read_forest(files.forest)
    on_land = np.ones(len(forest.xyz), bool)
    for k in forest.kinds:
        if k.underwater:
            on_land[k.first:k.first + k.count] = False
    land_trees = forest.xyz[on_land & (forest.xyz[:, 1] > 0.2)] if len(forest.xyz) else forest.xyz
    splat = mapcolour.GroundSplat(terrain.x0, terrain.z0, terrain.size, side)
    tiles_painted = 0
    log(f"{files.name}: terrain {len(tf):,} triangles")

    t = time.time()
    groups = {"rocks": Group(), "buildings": Group()}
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
        got = placed_mesh(src, inst.matrix, rock_budget if g == "rocks" else building_budget,
                          colour or (lambda _m: (140, 136, 128)), look if g == "rocks" else None)
        if got is not None and not within(got[0], terrain):
            left_out["outside the map"] = left_out.get("outside the map", 0) + 1
            continue
        if got is not None:
            groups[g].add(*got)
            if g == "rocks" and look is not None and any(look(rs.mfm) for rs in src.visual.render_sets.values()
                                                         if rs.mfm):
                splat.add(*got)
                tiles_painted += 1
    secs["models"] = round(time.time() - t, 2)

    t = time.time()
    kinds, plants_left = [], {}
    if plants and len(forest.xyz):
        def keep(xyz):
            return ((xyz[:, 0] >= terrain.x0) & (xyz[:, 0] <= terrain.x0 + terrain.size)
                    & (xyz[:, 2] >= terrain.z0) & (xyz[:, 2] <= terrain.z0 + terrain.size))

        kinds, plants_left = mapplants.plant_kinds(
            forest, plant_box or (lambda _p: None),
            plant_colours or (lambda _p, n: mapplants.kind_colours(None, n)), keep)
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
    if groups["rocks"].n:
        v, f, c = groups["rocks"].arrays()
        parts.append({"name": f"ground:{name} rocks", "v": v, "f": f, "col": c})
    if groups["buildings"].n:
        v, f, c = groups["buildings"].arrays()
        parts.append({"name": f"structure:{name} buildings", "v": v, "f": f, "col": c})
    parts.append(water)

    folder = out / name
    extras = {"source": source, "game": "wows", "gameBuild": files.game_build, "level": name,
              "coordinates": COORDINATES, "waterLevel": 0.0}
    t = time.time()
    glb_bytes = write_glb(folder / f"{name}.glb", parts, image, extras, kinds, name)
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
            "terrain": {"triangles": int(len(tf)), "grid": int(terrain.heights.shape[0]), "step": step},
            "groundColour": {"pixels": side, "trees": int(len(land_trees)), "tilesPainted": tiles_painted,
                             "paintedShare": round(float(cov.mean()), 4),
                             "landColour": None if tile_mean is None else [int(x) for x in tile_mean]},
            "plants": {"kinds": [{"name": k.name, "family": k.family, "trees": k.count,
                                  "height": round(k.height, 3), "nearTriangles": int(len(k.near[1])),
                                  "farTriangles": int(len(k.far[1]))} for k in kinds],
                       "trees": int(sum(k.count for k in kinds)), "leftOut": dict(sorted(plants_left.items()))},
            "rocks": {"models": groups["rocks"].models, "triangles": groups["rocks"].tris, "lodBudget": rock_budget},
            "buildings": {"models": groups["buildings"].models, "triangles": groups["buildings"].tris,
                          "lodBudget": building_budget},
            "leftOut": dict(sorted(left_out.items())),
            "unresolved": unknown,
            "placed": len(instances),
        },
        "trianglesTotal": int(sum(len(p["f"]) for p in parts)),
        "glbBytes": glb_bytes,
        "secondsBy": secs,
        "seconds": round(time.time() - t0, 2),
    }
    (folder / f"{name}.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return doc
