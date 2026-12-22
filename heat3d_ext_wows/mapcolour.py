"""
The colour of a map's land as the game paints it, for `maplevel`.

Islands are built of tile models (`content/location/nature/tile`) whose material (`pbs_tiled/landscape_*`) mixes
up to four ground layers - snow, rock, moss, sand ... - from a texture array (`AHArray`: albedo, height in alpha;
`g_tilesIndex` picks the four layers) by a per-tile weight image (`blendMap`, red green blue alpha = the four
layers, on the tile's own texture coordinates) over the tile's own colour map (`ODMap`: grass, soil, rock as
painted for that tile; each layer takes it by its `g_overlayOpacity`, and it shows alone where the weights are 0). The space's weather (`space.ubersettings`: the first `Weather`'s
`falloutAH` and `falloutIntensity`) adds snow on faces that look up, as the game does on winter maps.

`TileLook` turns one such material into each vertex's colour, and `GroundSplat` paints the tiles from above into
the ground picture, so the terrain under and between the tiles carries the same colours instead of computed ones.
"""

from __future__ import annotations

import io
import re
import struct
from dataclasses import dataclass

import numpy as np

#: DXGI format -> bytes per 4x4 block (block-compressed formats) the texture arrays use.
_BLOCK = {70: 8, 71: 8, 72: 8, 73: 16, 74: 16, 75: 16, 76: 16, 77: 16, 78: 16, 79: 8, 80: 8, 81: 8, 82: 16, 83: 16,
          84: 16, 94: 16, 95: 16, 96: 16, 97: 16, 98: 16, 99: 16}
#: DXGI format -> bytes per pixel (uncompressed formats).
_PIXEL = {28: 4, 29: 4, 87: 4, 88: 4, 91: 4}


def array_layers(data: bytes, side: int = 64) -> list[np.ndarray]:
    """Every layer of a DDS texture array (DX10 header, block-compressed), RGBA bytes at the first mip level not
    over `side` pixels. A plain (one-layer) DDS gives one image. [] where the file is not such a DDS."""
    from PIL import Image

    if len(data) < 148 or data[:4] != b"DDS ":
        return []
    h, w = struct.unpack_from("<II", data, 12)
    (mips,) = struct.unpack_from("<I", data, 28)
    mips = max(1, mips)
    if data[84:88] != b"DX10":
        im = Image.open(io.BytesIO(data))
        im.load()
        from .textures import resize_bands

        return [np.asarray(resize_bands(im.convert("RGBA"), (min(side, im.size[0]), min(side, im.size[1]))))]
    fmt, _dim, _misc, count, _misc2 = struct.unpack_from("<5I", data, 128)
    bs, pb = _BLOCK.get(fmt), _PIXEL.get(fmt)
    if (bs is None and pb is None) or count < 1:
        return []
    if bs is not None:
        sizes = [max(1, (max(1, w >> k) + 3) // 4) * max(1, (max(1, h >> k) + 3) // 4) * bs for k in range(mips)]
    else:
        sizes = [max(1, w >> k) * max(1, h >> k) * pb for k in range(mips)]
    stride = sum(sizes)
    k = 0
    while k < mips - 1 and max(w >> k, h >> k) > side:
        k += 1
    out = []
    for layer in range(count):
        at = 148 + layer * stride + sum(sizes[:k])
        if at + sizes[k] > len(data):
            break
        head = bytearray(data[:148])
        struct.pack_into("<II", head, 12, max(1, h >> k), max(1, w >> k))
        struct.pack_into("<I", head, 28, 1)
        struct.pack_into("<I", head, 140, 1)
        im = Image.open(io.BytesIO(bytes(head) + data[at:at + sizes[k]]))
        im.load()
        out.append(np.asarray(im.convert("RGBA"), np.uint8))
    return out


def mean_rgb(img: np.ndarray) -> np.ndarray:
    return np.asarray(img[..., :3], np.float64).reshape(-1, 3).mean(0)


@dataclass
class Weather:
    """The space's default weather: how much snow falls on upward faces, and its colour."""

    snow: float = 0.0
    snow_colour: tuple[float, float, float] = (225.0, 228.0, 235.0)


def read_weather(ubersettings: bytes | None) -> tuple[float, str]:
    """(fallout intensity, fallout albedo texture) of the first `Weather` block of `space.ubersettings`."""
    if not ubersettings:
        return 0.0, ""
    text = ubersettings.decode("utf-8", "replace")
    m = re.search(r"<Weather>(.*?)</Weather>", text, re.S)
    if not m:
        return 0.0, ""
    block = m.group(1)

    def val(tag: str) -> str:
        g = re.search(rf"<{tag}>\s*<value>\s*([^<]*?)\s*</value>", block, re.S)
        return g.group(1).strip() if g else ""

    try:
        snow = float(val("falloutIntensity") or 0)
    except ValueError:
        snow = 0.0
    return max(0.0, min(1.0, snow)), val("falloutAH")


class TileLook:
    """One tile material's colours: the four layers' mean albedo, the weight image, the tile's own colour map
    (`ODMap`, the overlay) and how strongly each layer takes the overlay (`g_overlayOpacity`)."""

    def __init__(self, layers: list[np.ndarray], blend: np.ndarray, weather: Weather,
                 overlay: np.ndarray | None = None, opacity: list | None = None, scale: float | None = None):
        self.layers = np.array([mean_rgb(x) for x in layers], np.float32).reshape(-1, 3)
        #: The layers' own pictures (RGB) and how often they repeat across the tile (`g_tilesScale`), for `bake`.
        self.textures = [np.asarray(x, np.uint8)[..., :3] for x in layers]
        self.scale = float(scale) if isinstance(scale, (int, float)) and scale > 0 else 8.0
        b = np.asarray(blend, np.float32)
        self.blend = b[..., :4] / 255.0 if b.ndim == 3 else np.zeros((1, 1, 4), np.float32)
        self.overlay = None if overlay is None else np.asarray(overlay, np.float32)[..., :3]
        op = [float(x) for x in (opacity or [])][:4]
        self.opacity = np.array(op + [0.0] * (4 - len(op)), np.float32)
        self.weather = weather

    @staticmethod
    def _at(img: np.ndarray, uv: np.ndarray) -> np.ndarray:
        h, w = img.shape[:2]
        u = np.mod(np.nan_to_num(uv[:, 0]), 1.0)
        v = np.mod(np.nan_to_num(uv[:, 1]), 1.0)
        return img[np.minimum((v * h).astype(np.int64), h - 1), np.minimum((u * w).astype(np.int64), w - 1)]

    def weights(self, uv: np.ndarray) -> np.ndarray:
        """Each point's four layer weights (n, 4) from the weight image at its texture coordinates, at most 1 in
        all; what they leave to 1 is the tile's own colour map."""
        wt = self._at(self.blend, uv)
        s = wt.sum(1, keepdims=True)
        return np.where(s > 1, wt / np.maximum(s, 1e-6), wt)

    def colour(self, uv: np.ndarray, up: np.ndarray | None = None) -> np.ndarray:
        """Each point's colour (n, 3) bytes: each layer's albedo taking the tile's colour map by its overlay
        opacity, mixed by the weights, the colour map itself where the weights leave room (without a colour map,
        the weights' own share); then the weather's snow on faces whose normal's up part is `up` (1 = flat)."""
        wt = self.weights(uv)
        n = min(4, len(self.layers))
        if self.overlay is not None:
            od = self._at(self.overlay, uv)
            rgb = od * (1 - wt[:, :n].sum(1, keepdims=True))
            for i in range(n):
                rgb = rgb + wt[:, i:i + 1] * (self.layers[i] + (od - self.layers[i]) * self.opacity[i])
        else:
            s = wt[:, :n].sum(1, keepdims=True)
            rgb = np.where(s > 1e-4, (wt[:, :n] @ self.layers[:n]) / np.maximum(s, 1e-4),
                           self.layers[:n].mean(0) if n else 128.0)
        if self.weather.snow > 0 and up is not None:
            # The fallout settles on faces that look up, the more the stronger the weather (an approximation of the
            # game's shader: two thirds of its full strength covers flat ground).
            cover = np.clip((np.asarray(up, np.float32) - 0.35) / 0.4, 0, 1) * min(1.0, self.weather.snow * 1.5)
            rgb = rgb + (np.asarray(self.weather.snow_colour, np.float32) - rgb) * cover[:, None]
        return np.clip(rgb, 0, 255).astype(np.uint8)


    def bake(self, uv: np.ndarray, f: np.ndarray, up: np.ndarray, y: np.ndarray, side: int = 1024,
             under_water=None) -> np.ndarray:
        """The material's picture on its texture coordinates, (side, side, 3) bytes, as the game paints it: each
        layer's own picture repeating `scale` times across the tile, mixed by the weight image with the tile's colour
        map as `colour` mixes their means; then snow on texels whose face looks up and, with `under_water(rgb, y)`,
        the sea floor's colour below the sea. `uv`, `up` and `y` are per vertex of the mesh `f` (its finest level):
        the faces are drawn into texture space to know each texel's up part and height."""
        n = side * side
        g = (np.arange(side, dtype=np.float32) + 0.5) / side
        uu, vv = np.meshgrid(g, g)
        tuv = np.stack([uu.ravel(), vv.ravel()], 1)
        wt = self.weights(tuv)
        k = min(4, len(self.layers), len(self.textures))
        lay = []
        for i in range(k):
            t = self.textures[i]
            if t.ndim != 3 or not t.size:
                lay.append(np.tile(self.layers[i], (n, 1)))
                continue
            th, tw = t.shape[:2]
            fu = np.mod(tuv[:, 0] * self.scale, 1.0)
            fv = np.mod(tuv[:, 1] * self.scale, 1.0)
            lay.append(t[np.minimum((fv * th).astype(np.int64), th - 1),
                         np.minimum((fu * tw).astype(np.int64), tw - 1)].astype(np.float32))
        if self.overlay is not None:
            od = self._at(self.overlay, tuv)
            rgb = od * (1 - wt[:, :k].sum(1, keepdims=True))
            for i in range(k):
                rgb = rgb + wt[:, i:i + 1] * (lay[i] + (od - lay[i]) * self.opacity[i])
        else:
            s = wt[:, :k].sum(1, keepdims=True)
            mix = sum(wt[:, i:i + 1] * lay[i] for i in range(k)) if k else np.zeros((n, 3), np.float32)
            mean = np.mean(lay, 0) if k else np.full((n, 3), 128.0, np.float32)
            rgb = np.where(s > 1e-4, mix / np.maximum(s, 1e-4), mean)
        tex_up, tex_y = uv_raster(uv, f, np.stack([up, y], 1).astype(np.float32), side, fill=(1.0, 1e9))
        if self.weather.snow > 0:
            cover = np.clip((tex_up.ravel() - 0.35) / 0.4, 0, 1) * min(1.0, self.weather.snow * 1.5)
            rgb = rgb + (np.asarray(self.weather.snow_colour, np.float32) - rgb) * cover[:, None]
        rgb = np.clip(rgb, 0, 255).astype(np.uint8)
        if under_water is not None:
            rgb = under_water(rgb, tex_y.ravel())
        return rgb.reshape(side, side, 3)


def uv_raster(uv: np.ndarray, f: np.ndarray, values: np.ndarray, side: int, fill=None) -> list[np.ndarray]:
    """Per-vertex values (n, k) drawn over the mesh's faces into texture space (side x side, row 0 at v = 0, a
    face outside 0..1 moved in by whole repeats): one (side, side) picture per value, `fill[k]` (default 0) where
    no face lies."""
    k = values.shape[1]
    out = np.zeros((k, side, side), np.float32)
    if fill is not None:
        out[:] = np.asarray(fill, np.float32)[:, None, None]
    U = np.nan_to_num(np.asarray(uv, np.float64))
    for t in np.asarray(f, np.int64):
        tu = U[t]
        # A face outside 0..1 is drawn where it repeats into the picture (by its lowest corner's whole part).
        p = (tu - np.floor(tu.min(0) + 1e-9)) * side - 0.5
        if np.ptp(p[:, 0]) > side or np.ptp(p[:, 1]) > side:
            continue
        lo = np.maximum(np.floor(p.min(0)).astype(int), 0)
        hi = np.minimum(np.ceil(p.max(0)).astype(int), side - 1)
        if (hi < lo).any():
            continue
        xs, ys = np.meshgrid(np.arange(lo[0], hi[0] + 1), np.arange(lo[1], hi[1] + 1))
        a, b, c = p
        d = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(d) < 1e-12:
            continue
        l0 = ((b[1] - c[1]) * (xs - c[0]) + (c[0] - b[0]) * (ys - c[1])) / d
        l1 = ((c[1] - a[1]) * (xs - c[0]) + (a[0] - c[0]) * (ys - c[1])) / d
        l2 = 1 - l0 - l1
        inside = (l0 >= -0.02) & (l1 >= -0.02) & (l2 >= -0.02)
        if not inside.any():
            continue
        vals = values[t]
        for j in range(k):
            out[j, ys[inside], xs[inside]] = (l0 * vals[0, j] + l1 * vals[1, j] + l2 * vals[2, j])[inside]
    return list(out)


def vertex_normals_up(v: np.ndarray, f: np.ndarray) -> np.ndarray:
    """The up part (y) of each vertex's area-weighted normal, glb frame (faces counter-clockwise from outside)."""
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    fn = np.cross(b - a, c - a)
    vn = np.zeros_like(v, dtype=np.float64)
    for k in range(3):
        np.add.at(vn, f[:, k], fn)
    ln = np.linalg.norm(vn, axis=1)
    return np.where(ln > 0, vn[:, 1] / np.maximum(ln, 1e-12), 1.0)


class GroundSplat:
    """The tiles' colours painted from above into a `side` x `side` picture over the terrain (row 0 north), the
    highest surface winning; `coverage` says where a tile was painted. Points below `floor` (the sea) are not
    painted: the sea floor keeps its colour by depth."""

    def __init__(self, x0: float, z0: float, size: float, side: int, floor: float = -0.5):
        self.x0, self.z0, self.size, self.side, self.floor = x0, z0, size, side, floor
        self.rgb = np.zeros((side, side, 3), np.float32)
        self.top = np.full((side, side), -np.inf, np.float32)
        # The tiles' highest surface per pixel, under water too (`sink_terrain`).
        self.roof = np.full((side, side), -np.inf, np.float32)

    def add(self, v: np.ndarray, f: np.ndarray, col: np.ndarray, samples: int = 6_000_000) -> None:
        """A mesh in the glb frame (x, y, -game z) with per-vertex colours: points spread over every triangle (as
        many as it covers pixels, at least one) carry the interpolated colour down to the picture."""
        if not len(f):
            return
        px = self.size / self.side
        a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
        area = 0.5 * np.abs((b[:, 0] - a[:, 0]) * (c[:, 2] - a[:, 2]) - (c[:, 0] - a[:, 0]) * (b[:, 2] - a[:, 2]))
        n = np.clip(np.ceil(area / (px * px) * 2.0), 1, 4096).astype(np.int64)
        if n.sum() > samples:
            n = np.maximum(1, (n * (samples / n.sum())).astype(np.int64))
        tri = np.repeat(np.arange(len(f)), n)
        rng = np.random.default_rng(len(f))
        r1, r2 = rng.random(len(tri)), rng.random(len(tri))
        flip = r1 + r2 > 1
        r1[flip], r2[flip] = 1 - r1[flip], 1 - r2[flip]
        w0 = 1 - r1 - r2
        ia, ib, ic = f[tri, 0], f[tri, 1], f[tri, 2]
        p = v[ia] * w0[:, None] + v[ib] * r1[:, None] + v[ic] * r2[:, None]
        cc = (col[ia].astype(np.float32) * w0[:, None] + col[ib] * r1[:, None] + col[ic] * r2[:, None])
        gx, gz = p[:, 0], -p[:, 2]
        ix = ((gx - self.x0) / self.size * self.side).astype(np.int64)
        iy = ((self.z0 + self.size - gz) / self.size * self.side).astype(np.int64)
        inside = (ix >= 0) & (ix < self.side) & (iy >= 0) & (iy < self.side)
        np.maximum.at(self.roof, (iy[inside], ix[inside]), p[inside, 1].astype(np.float32))
        ok = inside & (p[:, 1] > self.floor)
        ix, iy, y, cc = ix[ok], iy[ok], p[ok, 1].astype(np.float32), cc[ok]
        # The highest point per pixel wins: sort by height, the last write of each pixel stays.
        order = np.argsort(y, kind="stable")
        ix, iy, y, cc = ix[order], iy[order], y[order], cc[order]
        higher = y >= self.top[iy, ix]
        self.top[iy[higher], ix[higher]] = y[higher]
        self.rgb[iy[higher], ix[higher]] = cc[higher]

    def floor_under(self, xs: np.ndarray, zs: np.ndarray, reach: float) -> np.ndarray:
        """The lowest tile surface (`roof`) within about `reach` game units of each point (game x, z), the points
        with no tile that near +inf: a terrain vertex kept below it stays below the tiles over both its triangles.
        The picture is first gathered into blocks of about half `reach` (each its lowest), then a block's
        neighbours within `reach` are taken in."""
        px = self.size / self.side
        k = max(1, int(reach / px / 2))
        n = self.side // k * k
        roof = np.where(np.isfinite(self.roof[:n, :n]), self.roof[:n, :n], np.inf).astype(np.float32)
        block = roof.reshape(n // k, k, n // k, k).min(axis=(1, 3))
        r = int(np.ceil(reach / (px * k)))
        low = block.copy()
        for d in range(1, r + 1):  # a square minimum, rows then columns
            np.minimum(low[d:], block[:-d], out=low[d:])
            np.minimum(low[:-d], block[d:], out=low[:-d])
        band = low.copy()
        for d in range(1, r + 1):
            np.minimum(band[:, d:], low[:, :-d], out=band[:, d:])
            np.minimum(band[:, :-d], low[:, d:], out=band[:, :-d])
        m = n // k
        ix = np.clip(((xs - self.x0) / self.size * self.side / k).astype(np.int64), 0, m - 1)
        iy = np.clip(((self.z0 + self.size - zs) / self.size * self.side / k).astype(np.int64), 0, m - 1)
        return band[iy, ix]

    @property
    def coverage(self) -> np.ndarray:
        return np.isfinite(self.top)

    def over(self, base: np.ndarray, grow: int = 2) -> np.ndarray:
        """`base` (RGB bytes, the same side) with the tiles' colours where painted; small gaps between painted
        points are filled from their neighbours (`grow` pixels)."""
        cov = self.coverage.astype(np.float32)
        rgb = self.rgb * cov[..., None]
        for _ in range(grow):
            s = cov.copy()
            acc = rgb.copy()
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                s += np.roll(cov, (dy, dx), (0, 1))
                acc += np.roll(rgb, (dy, dx), (0, 1))
            fill = (cov == 0) & (s > 0)
            rgb[fill] = acc[fill] / s[fill][:, None]
            cov = np.where(fill, 1.0, cov)
        out = np.where(cov[..., None] > 0, rgb, base.astype(np.float32))
        return np.clip(out, 0, 255).astype(np.uint8)
