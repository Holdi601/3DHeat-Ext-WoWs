"""
A map's placed models (island tiles, rocks, buildings, wharves, wrecks, cars) as instanced kinds for the 3DHeat level.

The game places a few models many times: on Trap (19_OC_prey) 983 rock and tile placements are 13 models, the 172
buildings 70. Each model becomes one kind: its levels of detail as the game has them (`Visual.lods`: the render sets
of each level and the distance up to which the game draws it), finest first, each a shape in the model's own frame
with per-vertex colours; every placement its spot, rotation and (per-axis) size. The viewer draws each placement in
the shape its distance asks for (the game's own distances), so the islands are as fine as the game's close up and
cheap far off, and the file holds each model once.

Shapes are in the glb frame's mirror of the model frame (z negated, faces turned back), so a placement's rotation in
the glb frame keeps a positive determinant: glb matrix A = F M F with F = diag(1, 1, -1) and M the game's (column
vectors) - the shape's corner p_glb = F p lands at F (M p + t), as the triangles of a melted level did.

Most placements are a rotation and a size along the model's own axes (glTF's translation, rotation and scale), but
many island tiles are stretched along the world's axes after turning, which glTF's three attributes cannot say: each
placement's exact matrix is written beside them as `_ROW0`, `_ROW1`, `_ROW2` (EXT_mesh_gpu_instancing's own
attributes, an underscore before their names), the three rows of the affine placement, which 3DHeat reads first. The
translation, rotation and scale stay the nearest turn and size (a viewer that knows only them draws the tile a little
off, never missing).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from . import assetsbin, geometry, mapcolour

F = np.diag([1.0, 1.0, -1.0])


@dataclass
class PropKind:
    """One kind as the level carries it (`maplevel.write_glb`): name, family, its shapes finest first (v, f, colour
    bytes), the distance up to which each but the last is drawn, and its placements' instance attributes."""

    name: str
    family: str
    lods: list[tuple]
    lod_distances: list[float] | None
    translation: np.ndarray  # (n, 3) glb frame
    rotation: np.ndarray  # (n, 4) float32 quaternions x y z w
    scale: np.ndarray  # (n, 3) float32
    height: float  # the tallest placement's height, glb units
    prefix: str = "props"
    rows: np.ndarray | None = None  # (n, 3, 4) float32: each placement's exact affine rows, glb frame
    #: key -> (encoded image, mime type, cut-out cutoff or None, double sided) its textured shapes name
    images: dict | None = None

    @property
    def count(self) -> int:
        return len(self.translation)

    @property
    def triangles(self) -> list[int]:
        return [int(len(s["f"] if isinstance(s, dict) else s[1])) for s in self.lods]


def lod_chain(vis: assetsbin.Visual, geo: geometry.Geometry) -> list[tuple[float, list[str], int]]:
    """The model's levels of detail that have triangles, finest first: (distance it is drawn up to, render sets,
    triangles). A level with as many triangles as the one before it is left out (the same shape again)."""
    levels = vis.lods or [(1e9, list(vis.render_sets))]
    out: list[tuple[float, list[str], int]] = []
    for d, names in levels:
        n = 0
        for rn in names:
            rs = vis.render_sets.get(rn)
            if rs is not None and geo.has(rs.vertices, rs.indices):
                n += geo.imaps[rs.indices][2] // 3
        if n > 0 and (not out or n != out[-1][2]):
            out.append((float(d), list(names), n))
        elif n > 0 and out:
            out[-1] = (float(d), out[-1][1], out[-1][2])  # the same shape drawn farther out
    return out


#: detail -> the most triangles a model's finest kept level may have (its finer levels are left out; the
#: coarsest level is always kept). A wreck's or a harbour's game LOD0 reaches 40,000-80,000 triangles for the few
#: metres the game draws it at; an island tile's is about 12,000.
FINEST = {"low": 4_000, "medium": 16_000, "high": 1 << 30}


def pick_levels(chain: list, detail: str) -> list:
    """Which of a chain's levels the level keeps: from the finest with at most `FINEST[detail]` triangles on, and
    for `low` also never the two finest. Always the coarsest."""
    if not chain:
        return chain
    if detail == "low" and len(chain) > 2:
        chain = chain[2:]
    cap = FINEST.get(detail, FINEST["medium"])
    first = next((i for i, (_d, _names, n) in enumerate(chain) if n <= cap), len(chain) - 1)
    return chain[first:]


def shape_of(vis: assetsbin.Visual, geo: geometry.Geometry, names: list[str],
             colour: Callable[[str], tuple[int, int, int]],
             look: Callable[[str], "mapcolour.TileLook | None"] | None,
             bake: np.ndarray | None = None, parts: list | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """One level of a model as a shape in the glb frame's mirror of its own frame (see the module): vertices,
    triangles (counter-clockwise from outside), per-vertex colours (RGB bytes). `bake` (a row-vector 4x4 game matrix)
    places it instead, for a sheared placement. Island tile materials are coloured from their textures and the up
    part of their normals, others take their material's colour. `parts`, when given, gets each render set's
    (first face, faces, first vertex, vertices, material, texture coordinates or None)."""
    vs, fs, cs, tiles = [], [], [], []
    nf = 0
    base = 0
    for rn in names:
        rs = vis.render_sets.get(rn)
        if rs is None or not geo.has(rs.vertices, rs.indices):
            continue
        pos, idx, _bones = geo.mesh(rs.vertices, rs.indices)
        if not len(idx):
            continue
        node = vis.node(rs.nodes[0]) if rs.nodes else None
        m = node if node is not None else np.eye(4)
        if bake is not None:
            m = m @ bake
        p = (np.c_[pos, np.ones(len(pos))] @ m)[:, :3]
        vs.append(p)
        fs.append(idx + base)
        cs.append(np.tile(np.asarray(colour(rs.mfm), np.uint8), (len(pos), 1)))
        tl = look(rs.mfm) if look is not None and rs.mfm else None
        uv = geo.uv(rs.vertices) if tl is not None or parts is not None else None
        if tl is not None and uv is not None and len(uv) == len(pos):
            tiles.append((base, len(pos), tl, uv))
        if parts is not None:
            parts.append((nf, len(idx), base, len(pos), rs.mfm, uv if uv is not None and len(uv) == len(pos) else None))
        nf += len(idx)
        base += len(pos)
    if not vs:
        return None
    v = np.concatenate(vs)
    f = np.concatenate(fs).astype(np.int64)
    m3 = (np.eye(4) if bake is None else bake)[:3, :3]
    if np.linalg.det(m3) < 0:  # a mirrored placement keeps its faces outward
        f = f[:, ::-1]
    v[:, 2] = -v[:, 2]
    f = f[:, ::-1].copy()
    c = np.concatenate(cs)
    if tiles:
        from .maplevel import under_water  # (maplevel imports this module)

        up = mapcolour.vertex_normals_up(v, f)
        for at, n, tl, uv in tiles:
            # A tile's skirt below the sea fades into the sea floor's colour, as the game's shallows. The shape is
            # shared by every placement, so its own height stands for the placed one: island tiles stand with
            # their foot near the sea (median placement height about 0 units), so it is close where it shows.
            c[at:at + n] = under_water(tl.colour(uv, up[at:at + n]), v[at:at + n, 1])
    return v.astype(np.float32), f, c


def placement(matrix: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """A game placement (row-vector 4x4) in the glb frame: its 3x3 part A (column vectors, acting on the mirrored
    shape) and translation; None for a mirroring or flat one."""
    a = F @ matrix[:3, :3].T @ F
    if not np.isfinite(a).all() or np.linalg.det(a) <= 1e-12:
        return None
    return a, F @ matrix[3, :3]


def nearest_trs(a: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The rotation (x y z w) and per-axis scale nearest to `a` (exact where `a` is a rotation times a size along
    the model's axes): the rotation of its polar decomposition, the scale of the model's axes through `a`."""
    u, _sig, vt = np.linalg.svd(a)
    r = u @ vt
    if np.linalg.det(r) < 0:
        u[:, -1] = -u[:, -1]
        r = u @ vt
    s = np.diag(r.T @ a)
    return quaternion(r), np.where(np.abs(s) > 1e-9, s, 1e-9)


def decompose(matrix: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """A game placement in the glb frame as glTF's translation, rotation (x y z w) and per-axis scale, or None when
    it is not exactly a rotation times a per-axis size (stretched along the world's axes, or mirrored)."""
    p = placement(matrix)
    if p is None:
        return None
    a, t = p
    s = np.linalg.norm(a, axis=0)
    r = a / s
    if np.abs(r.T @ r - np.eye(3)).max() > 2e-3:
        return None
    return t, quaternion(r), s


def quaternion(r: np.ndarray) -> np.ndarray:
    """A rotation matrix (column vectors) as a unit quaternion x y z w."""
    tr = r[0, 0] + r[1, 1] + r[2, 2]
    if tr > 0:
        k = math.sqrt(tr + 1.0) * 2
        q = [(r[2, 1] - r[1, 2]) / k, (r[0, 2] - r[2, 0]) / k, (r[1, 0] - r[0, 1]) / k, 0.25 * k]
    elif r[0, 0] > r[1, 1] and r[0, 0] > r[2, 2]:
        k = math.sqrt(1.0 + r[0, 0] - r[1, 1] - r[2, 2]) * 2
        q = [0.25 * k, (r[0, 1] + r[1, 0]) / k, (r[0, 2] + r[2, 0]) / k, (r[2, 1] - r[1, 2]) / k]
    elif r[1, 1] > r[2, 2]:
        k = math.sqrt(1.0 + r[1, 1] - r[0, 0] - r[2, 2]) * 2
        q = [(r[0, 1] + r[1, 0]) / k, 0.25 * k, (r[1, 2] + r[2, 1]) / k, (r[0, 2] - r[2, 0]) / k]
    else:
        k = math.sqrt(1.0 + r[2, 2] - r[0, 0] - r[1, 1]) * 2
        q = [(r[0, 2] + r[2, 0]) / k, (r[1, 2] + r[2, 1]) / k, 0.25 * k, (r[1, 0] - r[0, 1]) / k]
    q = np.asarray(q, np.float64)
    return q / np.linalg.norm(q)


def placed_height(shape_v: np.ndarray, a: np.ndarray) -> float:
    """The height a shape reaches above its foot as placed by `a` (the top of its box along +y)."""
    return float((shape_v @ a[1]).max())


@dataclass
class Builder:
    """Collects placements by model; `kinds()` makes the PropKinds."""

    detail: str = "medium"
    colour: Callable[[str], tuple[int, int, int]] = lambda _m: (140, 136, 128)
    look: Callable[[str], "mapcolour.TileLook | None"] | None = None
    #: (material, uv, faces, up, height) -> the key of its picture in `images`, None for its colour only. The
    #: arrays are the shape's part of that material (its finest level kept), so a tile's picture is baked once.
    texture: Callable | None = None
    #: key -> (encoded image, mime type, cut-out cutoff or None, double sided)
    images: dict = field(default_factory=dict)
    groups: dict = field(default_factory=dict)  # path -> [family, vis, geo, [(a, t)], use look]
    baked: list = field(default_factory=list)  # (path, family, vis, geo, matrix, use look): mirrored ones

    def add(self, path: str, family: str, vis: assetsbin.Visual, geo: geometry.Geometry, matrix: np.ndarray,
            tiles: bool) -> None:
        p = placement(matrix)
        if p is None:
            self.baked.append((path, family, vis, geo, matrix, tiles))
            return
        g = self.groups.setdefault(path, [family, vis, geo, [], tiles])
        g[3].append(p)

    @property
    def placements(self) -> int:
        return sum(len(g[3]) for g in self.groups.values()) + len(self.baked)

    def _shapes(self, vis, geo, tiles, bake=None):
        chain = pick_levels(lod_chain(vis, geo), self.detail)
        shapes, dists = [], []
        for d, names, _n in chain:
            parts: list | None = [] if self.texture is not None else None
            s = shape_of(vis, geo, names, self.colour, self.look if tiles else None, bake, parts)
            if s is not None:
                shapes.append(self._textured(s, parts) if parts else s)
                dists.append(d)
        return shapes, dists[:-1]

    def _textured(self, s: tuple, parts: list):
        """The shape as {v, f, c, uv, prims}: each render set a primitive (first face, faces, image key or None)
        drawing its material's picture (`texture`); the plain tuple where no part has one."""
        v, f, c = s
        uv = np.full((len(v), 2), -1.0, np.float32)
        prims = []
        up = None
        for f0, nfaces, v0, nv, mfm, puv in parts:
            key = None
            if puv is not None and mfm:
                if up is None:
                    up = mapcolour.vertex_normals_up(v, f)
                sub = f[f0:f0 + nfaces] - v0
                key = self.texture(mfm, puv, sub, up[v0:v0 + nv], v[v0:v0 + nv, 1])
                if key is not None:
                    uv[v0:v0 + nv] = puv
            prims.append((f0, nfaces, key))
        if not any(p[2] for p in prims):
            return s
        return {"v": v, "f": f, "c": c, "uv": uv, "prims": prims}

    def kinds(self) -> list[PropKind]:
        out = []
        for path, (family, vis, geo, places, tiles) in sorted(self.groups.items()):
            shapes, dists = self._shapes(vis, geo, tiles)
            if not shapes:
                continue
            t = np.array([p[1] for p in places], np.float32)
            trs = [nearest_trs(p[0]) for p in places]
            q = np.array([x[0] for x in trs], np.float32)
            s = np.array([x[1] for x in trs], np.float32)
            rows = np.array([np.c_[p[0], p[1]] for p in places], np.float32)
            h = max(placed_height(_v(shapes[0]), p[0]) for p in places)
            out.append(PropKind(kind_name(path), family, shapes, dists or None, t, q, s, h, rows=rows,
                                images=self._images_of(shapes)))
        for i, (path, family, vis, geo, matrix, tiles) in enumerate(self.baked):
            shapes, dists = self._shapes(vis, geo, tiles, matrix)
            if not shapes:
                continue
            # The foot at the shape's lowest centre, so the viewer's patches know where it stands.
            v0 = _v(shapes[0])
            foot = np.array([(v0[:, 0].min() + v0[:, 0].max()) / 2, v0[:, 1].min(), (v0[:, 2].min() + v0[:, 2].max()) / 2],
                            np.float32)
            shapes = [{**sh, "v": sh["v"] - foot} if isinstance(sh, dict) else (sh[0] - foot, sh[1], sh[2])
                      for sh in shapes]
            out.append(PropKind(f"{kind_name(path)} {i}", family, shapes, dists or None, foot[None, :],
                                np.array([[0, 0, 0, 1]], np.float32), np.ones((1, 3), np.float32),
                                float(_v(shapes[0])[:, 1].max()), images=self._images_of(shapes)))
        return out

    def _images_of(self, shapes: list) -> dict | None:
        keys = {p[2] for sh in shapes if isinstance(sh, dict) for p in sh["prims"] if p[2]}
        return {k: self.images[k] for k in sorted(keys)} or None


def _v(shape) -> np.ndarray:
    return shape["v"] if isinstance(shape, dict) else shape[0]


def kind_name(path: str) -> str:
    """A model's name for its kind: its file name without the extension (`LNT019_OC_Prey_04`)."""
    return path.rsplit("/", 1)[-1].rsplit(".", 1)[0] or "model"
