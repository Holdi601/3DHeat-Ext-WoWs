"""
A map's trees and bushes (`forest.bin`) as instanced plants for the 3DHeat level.

`forest.bin`: u32 kinds, u32, u64 offset of the kinds' names, u64 offset of the trees (16 bytes before them), u64
trees; at 0x20 each kind's (first tree, count); the names as (u64 length, u64 offset from the pair) pairs then the paths of the
kinds' SpeedTree files (`content/location/speedtree/<Kind>/<Kind>.stsdk`); each tree 16 bytes: x y z (game frame)
and two half floats, the low one its size, the high one its turn about the up axis (radians).

Each kind is drawn in three shapes, finest first (`tree_lods`):

1. the game's own tree: the `.stsdk` file's mesh (`read_stsdk`: one vertex stream "Primary" of 40 bytes a vertex -
   half4 position + texture u, half4 normal + texture v, half4 tangent + ambient occlusion, half4 branch, ubyte4
   wind, ubyte4 colour - then u16/u32 triangles; most kinds hold one level, a few several, the first is the finest)
   with its albedo atlas `<Kind>_spt_a.dds` (alpha = the leaf cards' cut-out), drawn with `alphaMode` MASK;
2. the same tree thinned: its bark whole, about a third of its leaf cards, each grown about its middle so the crown
   keeps its fullness (what SpeedTree's own lower levels do);
3. a built shape of its family (conifer, broad-leaved tree, palm, bush, cactus) at the kind's own size in the kind's
   own colours (the atlas' brighter opaque pixels for the leaves, the darker ones for the trunk): far off, and the
   whole tree where the file has no mesh.

The kind's size is the bounding box the `.stsdk` file stores at byte 199 (six floats: min x y z, max x y z). A
kind's size times a tree's size times `UNIT` is its height in game units (measured against the map's houses and
cars, which the game places at 1:1). The switch distances (`extras.lodDistances`) are where the tree is
`FULL_PX` and `THIN_PX` pixels tall on the reference screen (1080 px, 60 degrees).
"""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field

import numpy as np

#: SpeedTree units to game units (at a tree's size 1).
UNIT = 0.1
#: Where `.stsdk` files keep their bounding box.
BBOX_AT = 199
#: Bytes a vertex in a `.stsdk` "Primary" stream.
STRIDE = 40
#: The reference screen's focal length in pixels (1080 px high, 60 degrees): where `lodDistances` hold.
FOCAL_PX = 540 / math.tan(math.pi / 6)
#: A tree is drawn whole while at least this many pixels tall, thinned down to `THIN_PX`, then as its built shape.
FULL_PX = 110.0
THIN_PX = 40.0
#: The thinned tree keeps this share of its leaf cards, each grown by `THIN_GROW` about its middle.
THIN_KEEP = 0.35
THIN_GROW = 1.45
#: The atlas' longest side in the level (its `.dds` is 512 px for most kinds; finer mips are `.dd0`).
ATLAS_PX = 512


@dataclass
class Kind:
    path: str  # the kind's `.stsdk`
    first: int
    count: int

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]

    @property
    def underwater(self) -> bool:
        return "/underwater/" in self.path


@dataclass
class Forest:
    kinds: list[Kind] = field(default_factory=list)
    xyz: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), np.float32))  # game frame
    size: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))
    turn: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))


def read_forest(data: bytes | None) -> Forest:
    """The trees of `forest.bin` with their kinds; an empty Forest where the file is missing or not as expected."""
    if not data or len(data) < 40:
        return Forest()
    nk, _x, names, at, count = struct.unpack_from("<IIQQQ", data, 0)
    at += 16
    if count <= 0 or at + 16 * count > len(data) or nk > 4096 or 0x20 + 8 * nk > len(data):
        return Forest()
    rec = np.frombuffer(data, "<u4", 4 * count, at).reshape(-1, 4)
    xyz = rec[:, :3].copy().view("<f4")
    packed = rec[:, 3]
    size = (packed & 0xFFFF).astype(np.uint16).view(np.float16).astype(np.float32)
    turn = (packed >> 16).astype(np.uint16).view(np.float16).astype(np.float32)
    kinds = []
    for k in range(nk):
        first, n = struct.unpack_from("<II", data, 0x20 + 8 * k)
        path = ""
        if names and names + 16 * (k + 1) <= len(data):
            at_k = names + 16 * k
            ln, off = struct.unpack_from("<QQ", data, at_k)  # the offset counts from the pair itself
            if 0 < ln < 1024 and at_k + off + ln <= len(data):
                path = data[at_k + off:at_k + off + ln].split(b"\0")[0].decode("utf-8", "replace")
        if first + n > count:
            n = max(0, count - first)
        kinds.append(Kind(path, int(first), int(n)))
    if not kinds or sum(k.count for k in kinds) != count:  # no usable kind table: one unknown kind
        kinds = [Kind("", 0, int(count))]
    return Forest(kinds, np.ascontiguousarray(xyz, np.float32), np.nan_to_num(size, nan=0.0),
                  np.nan_to_num(turn, nan=0.0))


def stsdk_box(data: bytes | None) -> tuple[np.ndarray, np.ndarray] | None:
    """The (min, max) corners a `.stsdk` file stores, in SpeedTree units (y up), or None."""
    if not data or not data.startswith(b"SpeedTreeSDK") or len(data) < BBOX_AT + 24:
        return None
    b = np.array(struct.unpack_from("<6f", data, BBOX_AT), np.float64)
    lo, hi = b[:3], b[3:]
    if not np.all(np.isfinite(b)) or not np.all(hi > lo) or hi[1] - lo[1] > 5000:
        return None
    return lo, hi


@dataclass
class TreeMesh:
    """A `.stsdk` file's finest mesh in SpeedTree units (y up): positions, normals, texture coordinates (top-left
    origin, as glTF's), ambient occlusion and triangles."""

    v: np.ndarray  # (n, 3) float32
    n: np.ndarray  # (n, 3) float32
    uv: np.ndarray  # (n, 2) float32
    ao: np.ndarray  # (n,) float32
    f: np.ndarray  # (m, 3) int64


_STRIDE_AT = re.compile(rb"(?=.{4}\x28\x00\x00\x00)", re.S)


def stsdk_streams(data: bytes) -> list[tuple[int, int, int, int]]:
    """Every vertex block of a `.stsdk` file, in file order: (offset, vertices, index count, index size). A block is
    u32 vertices, u32 `STRIDE`, the vertices, u32 index count, u32 index size (2 or 4), the indices; it is taken
    only where every index lies below its vertex count."""
    out: list[tuple[int, int, int, int]] = []
    start = max(data.find(b"SpeedTreeVertexPacker"), 0)
    nxt = 0
    for m in _STRIDE_AT.finditer(data, start):
        p = m.start()
        if p < nxt or p + 16 > len(data):
            continue
        n = struct.unpack_from("<I", data, p)[0]
        if not 3 <= n < 2_000_000 or p + 16 + n * STRIDE > len(data):
            continue
        ic, isz = struct.unpack_from("<II", data, p + 8 + n * STRIDE)
        end = p + 16 + n * STRIDE + ic * isz
        if isz not in (2, 4) or ic < 3 or ic % 3 or end > len(data):
            continue
        idx = np.frombuffer(data, "<u2" if isz == 2 else "<u4", ic, p + 16 + n * STRIDE)
        if int(idx.max()) >= n:
            continue
        out.append((p, n, ic, isz))
        nxt = end
    return out


def read_stsdk(data: bytes | None) -> TreeMesh | None:
    """The finest mesh of a `.stsdk` file (its first vertex block), or None where there is none."""
    if not data or not data.startswith(b"SpeedTreeSDK"):
        return None
    blocks = stsdk_streams(data)
    if not blocks:
        return None
    p, n, ic, isz = blocks[0]
    raw = np.frombuffer(data, np.uint8, n * STRIDE, p + 8).reshape(n, STRIDE)
    half = raw[:, :24].copy().view("<f2").astype(np.float32).reshape(n, 3, 4)
    pos, nrm, tan = half[:, 0], half[:, 1], half[:, 2]
    f = np.frombuffer(data, "<u2" if isz == 2 else "<u4", ic, p + 16 + n * STRIDE).astype(np.int64).reshape(-1, 3)
    v = np.ascontiguousarray(pos[:, :3])
    if not np.isfinite(v).all():
        return None
    ln = np.linalg.norm(nrm[:, :3], axis=1, keepdims=True)
    nn = np.where(ln > 1e-6, nrm[:, :3] / np.maximum(ln, 1e-6), [0.0, 1.0, 0.0]).astype(np.float32)
    uv = np.nan_to_num(np.stack([pos[:, 3], nrm[:, 3]], 1)).astype(np.float32)
    ao = np.clip(np.nan_to_num(tan[:, 3], nan=1.0), 0, 1).astype(np.float32)
    return TreeMesh(v, nn, uv, ao, f)


def _components(f: np.ndarray, n: int) -> np.ndarray:
    """Each triangle's connected piece (triangles sharing a vertex), numbered from 0."""
    parent = np.arange(n)

    def root(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, c in f:
        ra, rb, rc = root(a), root(b), root(c)
        r = min(ra, rb, rc)
        parent[ra] = parent[rb] = parent[rc] = r
    roots = np.array([root(x) for x in range(n)])
    _, comp = np.unique(roots[f[:, 0]], return_inverse=True)
    return comp


def alpha_at(img: np.ndarray, uv: np.ndarray) -> np.ndarray:
    """The atlas' alpha (0..1) at texture coordinates (wrapped), nearest texel."""
    h, w = img.shape[:2]
    u = np.mod(uv[:, 0], 1.0)
    v = np.mod(uv[:, 1], 1.0)
    a = img[np.minimum((v * h).astype(np.int64), h - 1), np.minimum((u * w).astype(np.int64), w - 1)]
    return a[..., 3].astype(np.float32) / 255.0 if img.shape[-1] == 4 else np.ones(len(uv), np.float32)


def thin(mesh: TreeMesh, atlas: np.ndarray | None, keep: float = THIN_KEEP, grow: float = THIN_GROW) -> TreeMesh:
    """The tree with fewer leaf cards: pieces whose texture is partly cut out (the cards; bark is opaque) are kept
    about one in `1/keep`, each grown by `grow` about its middle; the opaque pieces (trunk, branches) all stay."""
    comp = _components(mesh.f, len(mesh.v))
    k = int(comp.max()) + 1 if len(comp) else 0
    if atlas is not None and atlas.ndim == 3 and atlas.shape[-1] == 4:
        cen = mesh.uv[mesh.f].mean(1)
        a = alpha_at(atlas, (mesh.uv[mesh.f] * 0.5 + cen[:, None, :] * 0.5).reshape(-1, 2)).reshape(-1, 3).mean(1)
        opaque = np.bincount(comp, a, k) / np.maximum(np.bincount(comp, minlength=k), 1) > 0.97
    else:
        opaque = np.zeros(k, bool)
    # A fixed spread (golden ratio), so a kind thins the same way in every map.
    pick = (np.mod(np.arange(k) * 0.6180339887, 1.0) < keep) | opaque
    tri = pick[comp]
    f = mesh.f[tri]
    v = mesh.v.copy()
    used = np.unique(f)
    for c in np.flatnonzero(pick & ~opaque):
        vs = np.unique(mesh.f[comp == c])
        mid = v[vs].mean(0)
        v[vs] = mid + (v[vs] - mid) * grow
    remap = -np.ones(len(v), np.int64)
    remap[used] = np.arange(len(used))
    return TreeMesh(v[used], mesh.n[used], mesh.uv[used], mesh.ao[used], remap[f])


def tree_shape(mesh: TreeMesh, atlas: np.ndarray | None, image: str, fallback) -> dict:
    """A tree mesh as a textured shape in game units, the glb frame's mirror of its own (z negated, faces turned
    back): {v, f, c, n, uv, image}; `c` the atlas' colour at each vertex (opaque texels), `fallback` without one."""
    v = mesh.v.astype(np.float64) * UNIT
    v[:, 2] = -v[:, 2]
    nn = mesh.n.copy()
    nn[:, 2] = -nn[:, 2]
    f = mesh.f[:, ::-1].copy()
    if atlas is not None and atlas.ndim == 3 and atlas.size:
        h, w = atlas.shape[:2]
        u = np.mod(mesh.uv[:, 0], 1.0)
        vv = np.mod(mesh.uv[:, 1], 1.0)
        c = atlas[np.minimum((vv * h).astype(np.int64), h - 1), np.minimum((u * w).astype(np.int64), w - 1), :3]
    else:
        c = np.tile(np.asarray(fallback, np.uint8), (len(v), 1))
    shade = (0.55 + 0.45 * mesh.ao)[:, None]
    c = np.clip(c.astype(np.float32) * shade, 0, 255).astype(np.uint8)
    return {"v": v.astype(np.float32), "f": f, "c": c, "n": nn.astype(np.float32), "uv": mesh.uv, "image": image}


#: The billboard picture's width in pixels (its height follows the tree's).
BILLBOARD_PX = 128


def billboard_image(mesh: TreeMesh, atlas: np.ndarray, px: int = BILLBOARD_PX) -> tuple[np.ndarray, tuple]:
    """A picture of the tree seen from the side (along its z axis, orthographic): RGBA, alpha 255 where the tree
    is, and the box it shows (x0, x1, y0, y1, SpeedTree units). Triangles are painted farthest first, each texel of
    the atlas at its pixel; cut-out texels leave what lies behind."""
    v = mesh.v
    x0, x1 = float(v[:, 0].min()), float(v[:, 0].max())
    y0, y1 = float(v[:, 1].min()), float(v[:, 1].max())
    w = px
    h = int(min(4 * px, max(16, round(px * (y1 - y0) / max(x1 - x0, 1e-6)))))
    out = np.zeros((h, w, 4), np.uint8)
    sx = (w - 1) / max(x1 - x0, 1e-6)
    sy = (h - 1) / max(y1 - y0, 1e-6)
    P = np.stack([(v[:, 0] - x0) * sx, (y1 - v[:, 1]) * sy], 1)
    ah, aw = atlas.shape[:2]
    order = np.argsort(-mesh.v[mesh.f].mean(1)[:, 2])  # farthest (largest z) first, the viewer at -z
    for t in mesh.f[order]:
        p = P[t]
        lo = np.floor(p.min(0)).astype(int)
        hi = np.ceil(p.max(0)).astype(int)
        lo = np.maximum(lo, 0)
        hi = np.minimum(hi, [w - 1, h - 1])
        if (hi < lo).any():
            continue
        xs, ys = np.meshgrid(np.arange(lo[0], hi[0] + 1) + 0.5, np.arange(lo[1], hi[1] + 1) + 0.5)
        a, b, c = p
        d = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(d) < 1e-9:
            continue
        l0 = ((b[1] - c[1]) * (xs - c[0]) + (c[0] - b[0]) * (ys - c[1])) / d
        l1 = ((c[1] - a[1]) * (xs - c[0]) + (a[0] - c[0]) * (ys - c[1])) / d
        l2 = 1 - l0 - l1
        inside = (l0 >= -1e-3) & (l1 >= -1e-3) & (l2 >= -1e-3)
        if not inside.any():
            continue
        uv = mesh.uv[t]
        u = l0 * uv[0, 0] + l1 * uv[1, 0] + l2 * uv[2, 0]
        vv = l0 * uv[0, 1] + l1 * uv[1, 1] + l2 * uv[2, 1]
        tx = np.minimum((np.mod(u, 1.0) * aw).astype(np.int64), aw - 1)
        ty = np.minimum((np.mod(vv, 1.0) * ah).astype(np.int64), ah - 1)
        texel = atlas[ty, tx]
        ok = inside & (texel[..., 3] >= 128)
        if not ok.any():
            continue
        oy = ys[ok].astype(int)
        ox = xs[ok].astype(int)
        out[oy, ox, :3] = texel[ok][:, :3]
        out[oy, ox, 3] = 255
    return out, (x0, x1, y0, y1)


def billboard_shape(box: tuple, image: str, colour) -> dict:
    """Two crossed upright quads the size of the tree's side view (`billboard_image`'s box), textured with it
    (texture coordinates 0..1 exactly), in game units in the glb frame; seen from both sides (the material is
    double sided)."""
    x0, x1, y0, y1 = (float(b) * UNIT for b in box)
    v = np.array([[x0, y0, 0], [x1, y0, 0], [x1, y1, 0], [x0, y1, 0],
                  [0, y0, x0], [0, y0, x1], [0, y1, x1], [0, y1, x0]], np.float32)
    uv = np.array([[0, 1], [1, 1], [1, 0], [0, 0]] * 2, np.float32)
    f = np.array([[0, 1, 2], [0, 2, 3], [4, 6, 5], [4, 7, 6]], np.int64)
    n = np.array([[0, 0, 1]] * 4 + [[1, 0, 0]] * 4, np.float32)
    c = np.tile(np.asarray(colour, np.uint8), (8, 1))
    return {"v": v, "f": f, "c": c, "n": n, "uv": uv, "image": image}


def tree_lods(mesh: TreeMesh | None, atlas: np.ndarray | None, image: str, far: tuple, height: float,
              leaves, billboard: str | None = None) -> tuple[list, list[float] | None, list[str], np.ndarray | None]:
    """A kind's shapes finest first, the distances up to which each but the last is drawn, their names
    (`extras.levels`) and the billboard's picture: the game's tree, thinned, then two crossed quads with its picture
    (named `billboard`, the key of the picture); the built `far` shape where there is no atlas, only `far` without
    a mesh."""
    if mesh is None or not len(mesh.f):
        return [far], None, ["built"], None
    full = tree_shape(mesh, atlas, image, leaves)
    lean = tree_shape(thin(mesh, atlas), atlas, image, leaves)
    h = max(height, 1e-3)
    dists = [h * FOCAL_PX / FULL_PX, h * FOCAL_PX / THIN_PX]
    if atlas is None or billboard is None:
        return [full, lean, far], dists, ["speedtree", "speedtree thinned", "built"], None
    pic, box = billboard_image(mesh, atlas)
    last = billboard_shape(box, billboard, leaves)
    return [full, lean, last], dists, ["speedtree", "speedtree thinned", "billboard"], pic


def family(name: str) -> str:
    n = name.lower()
    if any(k in n for k in ("spruce", "pine", "fir", "cypress", "juniper", "cedar", "araucaria", "larch", "thuja")):
        return "conifer"
    if any(k in n for k in ("palm", "dracaena", "yucca", "bamboo", "banana")):
        return "palm"
    if any(k in n for k in ("cactus", "aloe")):
        return "cactus"
    if any(k in n for k in ("bush", "fern", "grass", "shrub", "mushroom", "barberry", "algae")):
        return "bush"
    return "broadleaf"


def kind_colours(img: np.ndarray | None, name: str) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """(leaves, trunk) colours from a kind's albedo atlas (RGBA): its opaque pixels, the brighter three quarters
    for the leaves, the darkest quarter for the trunk; a plain green and brown where there is none."""
    winter = "winter" in name.lower()
    leaves, trunk = ((205, 212, 215) if winter else (62, 88, 46)), (78, 64, 50)
    if img is None or not img.size:
        return leaves, trunk
    px = np.asarray(img, np.float64).reshape(-1, img.shape[-1])
    if px.shape[1] == 4:
        px = px[px[:, 3] > 128] if (px[:, 3] > 128).sum() > 16 else px
    rgb = px[:, :3]
    lum = rgb @ np.array([0.3, 0.59, 0.11])
    cut = np.quantile(lum, 0.25)
    dark, bright = rgb[lum <= cut], rgb[lum > cut]
    if len(bright):
        leaves = tuple(int(x) for x in bright.mean(0))
    if len(dark):
        trunk = tuple(int(x) for x in dark.mean(0))
    return leaves, trunk


# ------------------------------------------------------------------ shapes


class _Mesh:
    def __init__(self):
        self.v: list = []
        self.f: list = []
        self.c: list = []

    def add(self, v, f, colour):
        base = sum(len(x) for x in self.v)
        self.v.append(np.asarray(v, np.float32))
        self.f.append(np.asarray(f, np.int64) + base)
        self.c.append(np.tile(np.asarray(colour, np.uint8), (len(v), 1)))

    def cone(self, r, y0, y1, sides, colour, base=True, tip_r=0.0):
        """A cone (or a frustum with `tip_r`) around the y axis from y0 to y1, faces outward."""
        a = np.arange(sides) * 2 * math.pi / sides
        ring0 = np.stack([r * np.cos(a), np.full(sides, y0), r * np.sin(a)], 1)
        if tip_r > 0:
            ring1 = np.stack([tip_r * np.cos(a), np.full(sides, y1), tip_r * np.sin(a)], 1)
            v = np.concatenate([ring0, ring1])
            f = []
            for i in range(sides):
                j = (i + 1) % sides
                f += [[i, sides + i, j], [j, sides + i, sides + j]]
        else:
            v = np.concatenate([ring0, [[0, y1, 0]]])
            f = [[i, sides, (i + 1) % sides] for i in range(sides)]
        if base:
            c = len(v)
            v = np.concatenate([v, [[0, y0, 0]]])
            f += [[i, (i + 1) % sides, c] for i in range(sides)]
        self.add(v, f, colour)

    def blob(self, rx, ry, cy, colour, rings=3, sides=8):
        """A rounded crown: an ellipsoid of `rings` bands around the y axis, centred at height cy."""
        verts = [[0, cy + ry, 0]]
        for k in range(1, rings + 1):
            t = math.pi * k / (rings + 1)
            r, y = rx * math.sin(t), cy + ry * math.cos(t)
            for i in range(sides):
                a = 2 * math.pi * (i + 0.5 * (k % 2)) / sides
                verts.append([r * math.cos(a), y, r * math.sin(a)])
        verts.append([0, cy - ry, 0])
        f = [[0, 1 + (i + 1) % sides, 1 + i] for i in range(sides)]
        for k in range(rings - 1):
            a0, a1 = 1 + k * sides, 1 + (k + 1) * sides
            for i in range(sides):
                j = (i + 1) % sides
                f += [[a0 + i, a0 + j, a1 + i], [a0 + j, a1 + j, a1 + i]] if k % 2 == 0 else \
                     [[a0 + i, a0 + j, a1 + j], [a0 + i, a1 + j, a1 + i]]
        last, bottom = 1 + (rings - 1) * sides, len(verts) - 1
        f += [[last + i, last + (i + 1) % sides, bottom] for i in range(sides)]
        self.add(verts, f, colour)

    def fronds(self, r, y, droop, n, width, colour):
        """Palm leaves: `n` flat blades from the top of the trunk, drooping at the tips, seen from both sides."""
        v, f = [], []
        for i in range(n):
            a = 2 * math.pi * i / n
            d = np.array([math.cos(a), 0, math.sin(a)])
            s = np.array([-d[2], 0, d[0]]) * width
            base = len(v)
            v += [[0, y, 0], (d * r * 0.5 + s + [0, y + droop * 0.2, 0]).tolist(),
                  (d * r * 0.5 - s + [0, y + droop * 0.2, 0]).tolist(), (d * r + [0, y - droop, 0]).tolist()]
            f += [[base, base + 1, base + 3], [base, base + 3, base + 2],
                  [base, base + 3, base + 1], [base, base + 2, base + 3]]
        self.add(v, f, colour)

    def arrays(self):
        v = np.concatenate(self.v).astype(np.float32)
        f = np.concatenate(self.f)
        c = np.concatenate(self.c)
        return v, f, c  # faces counter-clockwise seen from outside, as glTF wants


def shapes(fam: str, height: float, radius: float, leaves, trunk) -> tuple[tuple, tuple]:
    """(near, far) meshes (v, f, colour bytes) of a plant `height` tall and `radius` wide, base at the origin."""
    h, r = max(height, 1e-3), max(radius, 1e-3)
    near, far = _Mesh(), _Mesh()
    if fam == "conifer":
        near.cone(r * 0.08, 0, h * 0.3, 5, trunk, base=False, tip_r=r * 0.06)
        for k, (y0, y1, rr) in enumerate(((0.18, 0.62, 1.0), (0.4, 0.82, 0.74), (0.62, 1.0, 0.46))):
            near.cone(r * rr, h * y0, h * y1, 8, leaves)
        far.cone(r * 0.85, h * 0.12, h, 4, leaves, base=False)
    elif fam == "palm":
        near.cone(r * 0.07, 0, h * 0.86, 5, trunk, base=False, tip_r=r * 0.05)
        near.fronds(r, h * 0.86, h * 0.18, 7, r * 0.18, leaves)
        far.cone(r * 0.06, 0, h * 0.86, 3, trunk, base=False, tip_r=r * 0.05)
        far.cone(r * 0.8, h * 0.7, h, 4, leaves)
    elif fam == "cactus":
        near.cone(r * 0.35, 0, h * 0.92, 6, leaves, base=False, tip_r=r * 0.3)
        near.cone(r * 0.3, h * 0.92, h, 6, leaves, base=False)
        far.cone(r * 0.35, 0, h, 3, leaves, base=False, tip_r=r * 0.2)
    elif fam == "bush":
        near.blob(r, h * 0.5, h * 0.5, leaves, rings=3, sides=8)
        far.cone(r, 0, h, 4, leaves, base=False)
    else:
        near.cone(r * 0.09, 0, h * 0.5, 5, trunk, base=False, tip_r=r * 0.06)
        near.blob(r, h * 0.36, h * 0.62, leaves, rings=3, sides=8)
        far.cone(r * 0.08, 0, h * 0.4, 3, trunk, base=False, tip_r=r * 0.05)
        far.blob(r * 0.9, h * 0.34, h * 0.64, leaves, rings=1, sides=4)
    return near.arrays(), far.arrays()


@dataclass
class PlantKind:
    """One kind as the level carries it: name, family, both shapes and its trees' instance attributes."""

    name: str
    family: str
    near: tuple
    far: tuple
    translation: np.ndarray  # (n, 3) glb frame
    rotation: np.ndarray  # (n, 4) int16 normalised quaternions
    scale: np.ndarray  # (n,) float32
    height: float  # the tallest tree's height, glb units
    #: The shapes finest first when the kind has the game's own tree (`tree_lods`), else None (near, far).
    lods: list | None = None
    lod_distances: list[float] | None = None
    levels: list[str] | None = None
    #: image key -> encoded PNG (with alpha) the textured shapes name.
    images: dict | None = None

    @property
    def count(self) -> int:
        return len(self.translation)


def quaternions(turn_game: np.ndarray) -> np.ndarray:
    """glTF rotations (x y z w, normalised shorts) of turns about the up axis given in the game frame; the glb's
    mirrored z turns them the other way."""
    half = -np.asarray(turn_game, np.float64) / 2
    q = np.zeros((len(half), 4), np.float64)
    q[:, 1], q[:, 3] = np.sin(half), np.cos(half)
    return np.round(q * 32767).astype(np.int16)


def encode_png(img: np.ndarray) -> bytes:
    """RGBA bytes as PNG."""
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(img), "RGBA").save(out, "PNG", compress_level=6)
    return out.getvalue()


def plant_kinds(forest: Forest, box_of, colours_of, keep=None, tree_of=None) -> tuple[list[PlantKind], dict]:
    """The forest's kinds as PlantKinds. `box_of(path)` gives a kind's (min, max) in SpeedTree units or None,
    `colours_of(path, name)` its (leaves, trunk) colours; `keep(xyz)` says which trees (game frame) stay;
    `tree_of(path, name)` the game's tree: (TreeMesh, atlas RGBA, atlas PNG bytes) or None (built shapes only).
    Returns the kinds and what was left out {reason: trees}."""
    out, left = [], {}
    for k in forest.kinds:
        if not k.count:
            continue
        if k.underwater:
            left["under water"] = left.get("under water", 0) + k.count
            continue
        sl = slice(k.first, k.first + k.count)
        xyz, size, turn = forest.xyz[sl], forest.size[sl], forest.turn[sl]
        ok = np.isfinite(xyz).all(1) & (size > 0)
        if keep is not None:
            ok &= keep(xyz)
        if (~ok).sum():
            left["outside the map"] = left.get("outside the map", 0) + int((~ok).sum())
        if not ok.any():
            continue
        xyz, size, turn = xyz[ok], size[ok], turn[ok]
        box = box_of(k.path) if k.path else None
        if box is None:
            lo, hi = np.array([-10.0, 0, -10.0]), np.array([10.0, 40.0, 10.0])
        else:
            lo, hi = box
        height = float(hi[1] - max(lo[1], 0.0)) * UNIT
        radius = float(((hi[0] - lo[0]) + (hi[2] - lo[2])) / 4) * UNIT
        fam = family(k.name)
        leaves, trunk = colours_of(k.path, k.name)
        near, far = shapes(fam, height, radius, leaves, trunk)
        t = np.stack([xyz[:, 0], xyz[:, 1], -xyz[:, 2]], 1).astype(np.float32)
        pk = PlantKind(k.name or "tree", fam, near, far, t, quaternions(turn), size.astype(np.float32),
                       float(height * size.max()))
        got = tree_of(k.path, k.name) if tree_of is not None and k.path else None
        if got is not None:
            mesh, atlas, png = got
            key = k.name or k.path
            lods, dists, levels, pic = tree_lods(mesh, atlas, key, far, height, leaves, f"{key} billboard")
            if len(lods) > 1:
                pk.lods, pk.lod_distances, pk.levels, pk.images = lods, dists, levels, {key: png}
                if pic is not None:
                    pk.images[f"{key} billboard"] = encode_png(pic)
        out.append(pk)
    return out, left
