"""
A map's trees and bushes (`forest.bin`) as instanced plants for the 3DHeat level.

`forest.bin`: u32 kinds, u32, u64 offset of the kinds' names, u64 offset of the trees (16 bytes before them), u64
trees; at 0x20 each kind's (first tree, count); the names as (u64 length, u64 offset from the pair) pairs then the paths of the
kinds' SpeedTree files (`content/location/speedtree/<Kind>/<Kind>.stsdk`); each tree 16 bytes: x y z (game frame)
and two half floats, the low one its size, the high one its turn about the up axis (radians).

The SpeedTree files' meshes are not read: each kind is drawn as a built shape of its family (conifer, broad-leaved
tree, palm, bush, cactus) at the kind's own size - the bounding box the `.stsdk` file stores at byte 199 (six
floats: min x y z, max x y z) - in the kind's own colours (the mean of its albedo atlas `<Kind>_spt_a.dds`: the
leaves from its brighter opaque pixels, the trunk from the darker ones). A kind's size times a tree's size times
`UNIT` is its height in game units (measured against the map's houses and cars, which the game places at 1:1).
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

import numpy as np

#: SpeedTree units to game units (at a tree's size 1).
UNIT = 0.1
#: Where `.stsdk` files keep their bounding box.
BBOX_AT = 199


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


def plant_kinds(forest: Forest, box_of, colours_of, keep=None) -> tuple[list[PlantKind], dict]:
    """The forest's kinds as PlantKinds. `box_of(path)` gives a kind's (min, max) in SpeedTree units or None,
    `colours_of(path, name)` its (leaves, trunk) colours; `keep(xyz)` says which trees (game frame) stay. Returns
    the kinds and what was left out {reason: trees}."""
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
        out.append(PlantKind(k.name or "tree", fam, near, far, t, quaternions(turn), size.astype(np.float32),
                             float(height * size.max())))
    return out, left
