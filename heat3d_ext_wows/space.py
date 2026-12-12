"""
A World of Warships map (a "space", `spaces/<name>/` in the packages) read from its own files. Read-only.

- `space.settings` (text XML): the space's bounds in chunks (`<bounds>` with minX/maxX/minY/maxY, as attributes or
  as child elements; Y is the game's z, north), a chunk being 100 units (`chunkSize` where a space gives one).
- `terrain.bin`: magic `trb\\0`, u32 width and height in samples, u16 chunks per side (C), u16 samples per chunk
  side (S: 131 or 67, i.e. 128 or 64 cells plus a border of three). Then f32 the lowest and highest height, a
  (lowest, highest) f32 pair per chunk (C x C, row by row), then the samples, run-length coded: a value that
  comes twice in a row is followed by a u32 count (2 or more) saying how often it stands there in all. A word
  that reads as a count is never a height (a denormal float), so the stream is unambiguous. Decoded, the samples
  are rows of `width` from south to north (game z rising), west to east (x rising), chunk by chunk; each chunk's
  first sample is a border sample, its next S - 3 samples its own, the following one shared with the next chunk
  (its first own sample). Checked on every space of the install: each chunk's decoded lowest and highest equal
  its header pair. The terrain covers C chunks centred on the origin (it may be larger than the bounds).
- `space.bin`: u32 counts, the first one the number of placed models; at the offset in the header's second u64
  slot, one 176-byte record each: a 4x4 f32 matrix (row vectors, translation in the last row, in game units) and
  a u64 id - a path id in the asset database (`content/assets.bin`, a `.model`) or the id of a model of this
  space's own `models.bin`.
- `models.bin`: u32 count, u32, u64 header size, u64; then a 168-byte record per model: u64 id, u64, 32 bytes,
  then a visual prototype as in the asset database (112 bytes, `assetsbin`); its geometry is `models.geometry`.
- `minimap.png`, `minimap_water.png`: the in-game minimap of the playable square (north up).

Coordinates are the game's (x east, y up, z north), the same units as the replays' positions.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field

import numpy as np

from . import assetsbin

CHUNK = 100.0
INSTANCE_SIZE = 176
LOCAL_SIZE = 168
LOCAL_VISUAL_AT = 0x30
#: Not battle maps: the port and its event versions, the ship-yard, the hangar backdrop.
NOT_MAPS = re.compile(r"^(dock|shipyard|exterior)", re.I)


@dataclass
class Bounds:
    """The space's bounds in chunks (inclusive), x east and z north."""

    min_x: int
    max_x: int
    min_z: int
    max_z: int

    @property
    def chunks(self) -> int:
        return max(self.max_x - self.min_x + 1, self.max_z - self.min_z + 1)


@dataclass
class Settings:
    bounds: Bounds | None
    chunk: float = CHUNK


def read_settings(data: bytes) -> Settings:
    """`space.settings`: the bounds (attributes `minX="-10"` or elements `<minX>-10</minX>`) and the chunk size."""
    text = data.decode("latin-1", "replace")
    vals: dict[str, int] = {}
    block = re.search(r"<bounds\b(.*?)(?:/>|</bounds>)", text, re.S)
    if block:
        for k in ("minX", "maxX", "minY", "maxY"):
            m = re.search(rf'{k}\s*=\s*"\s*(-?\d+)', block.group(0)) or re.search(
                rf"<{k}>\s*(-?\d+)\s*</{k}>", block.group(0))
            if m:
                vals[k] = int(m.group(1))
    bounds = Bounds(vals["minX"], vals["maxX"], vals["minY"], vals["maxY"]) if len(vals) == 4 else None
    m = re.search(r"<chunkSize>\s*([0-9.]+)\s*</chunkSize>", text)
    return Settings(bounds, float(m.group(1)) if m else CHUNK)


@dataclass
class Terrain:
    """Heights on a square grid: `heights[i, j]` at x = x0 + j * cell, z = z0 + i * cell (row 0 the south edge)."""

    heights: np.ndarray
    x0: float
    z0: float
    cell: float
    chunks: int
    low: float
    high: float

    @property
    def size(self) -> float:
        return self.cell * (self.heights.shape[0] - 1)

    def sample(self, x: np.ndarray, z: np.ndarray) -> np.ndarray:
        """Bilinear height at game (x, z); outside the grid, its edge."""
        n = self.heights.shape[0] - 1
        fx = np.clip((np.asarray(x, np.float64) - self.x0) / self.cell, 0, n)
        fz = np.clip((np.asarray(z, np.float64) - self.z0) / self.cell, 0, n)
        ix = np.minimum(fx.astype(np.int64), n - 1)
        iz = np.minimum(fz.astype(np.int64), n - 1)
        tx, tz = fx - ix, fz - iz
        h = self.heights
        return ((h[iz, ix] * (1 - tx) + h[iz, ix + 1] * tx) * (1 - tz)
                + (h[iz + 1, ix] * (1 - tx) + h[iz + 1, ix + 1] * tx) * tz)


def decode_runs(words: np.ndarray) -> np.ndarray:
    """The run-length coded samples (u32 words) as float32: a count word stretches the value before it (which
    stands twice) to that many."""
    words = np.asarray(words, "<u4")
    count = (words > 0) & (words < 0x00800000)
    rep = np.ones(len(words), np.int64)
    rep[count] = 0
    at = np.nonzero(count)[0]
    if len(at) and at[0] < 2:
        raise ValueError("terrain: a run count with no value before it")
    if (words[at] < 2).any():
        raise ValueError("terrain: a run count below 2")
    rep[at - 1] += words[at].astype(np.int64) - 2
    return np.repeat(words.view("<f4"), rep)


def read_terrain(data: bytes, chunk: float = CHUNK) -> Terrain:
    if data[:4] != b"trb\0":
        raise ValueError("not a terrain file (terrain.bin)")
    w, h = struct.unpack_from("<2I", data, 4)
    c, s = struct.unpack_from("<2H", data, 12)
    if w != h or w != c * s or s < 4:
        raise ValueError(f"terrain: {w} x {h} samples is not {c} chunks of {s}")
    head = 2 + 2 * c * c
    words = np.frombuffer(data, "<u4", (len(data) - 16) // 4, 16)
    low, high = words[:2].view("<f4").tolist()
    pairs = words[2:head].view("<f4").reshape(c * c, 2)
    samples = decode_runs(words[head:])
    if len(samples) != w * h:
        raise ValueError(f"terrain: {len(samples)} samples decoded, {w * h} expected")
    grid = samples.reshape(h, w)
    per = grid.reshape(c, s, c, s)
    lo, hi = per.min(axis=(1, 3)).reshape(-1), per.max(axis=(1, 3)).reshape(-1)
    if not (np.allclose(lo, pairs[:, 0], atol=1e-3) and np.allclose(hi, pairs[:, 1], atol=1e-3)):
        raise ValueError("terrain: decoded heights do not match the chunks' lowest and highest")
    own = s - 3
    keep = np.concatenate([np.arange(k * s + 1, k * s + 1 + own) for k in range(c)] + [np.array([(c - 1) * s + 1 + own])])
    heights = np.ascontiguousarray(grid[np.ix_(keep, keep)], np.float32)
    half = c * chunk / 2
    return Terrain(heights, -half, -half, chunk / own, c, float(low), float(high))


@dataclass
class Placed:
    """A model placed in the space: its matrix (row vectors) and the id of what it shows."""

    matrix: np.ndarray
    id: int


def read_instances(data: bytes) -> list[Placed]:
    """`space.bin`'s placed models."""
    (n,) = struct.unpack_from("<I", data, 0)
    (at,) = struct.unpack_from("<Q", data, 0x20)
    if n and (at <= 0 or at + n * INSTANCE_SIZE > len(data)):
        raise ValueError("space.bin: the model table is outside the file")
    rec = np.frombuffer(data, np.dtype([("m", "<f4", (4, 4)), ("id", "<u8"), ("rest", "u1", INSTANCE_SIZE - 72)]),
                        n, at)
    return [Placed(np.array(m, np.float64), int(i)) for m, i in zip(rec["m"], rec["id"])]


@dataclass
class LocalModels:
    """A space's own models (`models.bin`): id -> visual, all on `models.geometry`."""

    visuals: dict[int, assetsbin.Visual] = field(default_factory=dict)


def read_local_models(data: bytes, assets: assetsbin.Assets) -> LocalModels:
    (n,) = struct.unpack_from("<I", data, 0)
    (head,) = struct.unpack_from("<Q", data, 8)
    out = LocalModels()
    for k in range(n):
        o = head + LOCAL_SIZE * k
        if o + LOCAL_SIZE > len(data):
            break
        (mid,) = struct.unpack_from("<Q", data, o)
        v = assets.read_visual_at(data, o + LOCAL_VISUAL_AT, f"models.bin#{mid}", "models.geometry")
        if v is not None:
            out.visuals[mid] = v
    return out
