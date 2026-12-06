"""
A ship's materials as the game paints them: each render set's material file (`.mfm`, a material prototype in the
asset database: shader, flags, numbers and texture paths) and its base colour (`diffuseMap`, the albedo the game
draws before camouflage), read from the game's DDS files and written into the model pack as JPEG (PNG where the
material is alpha-tested).

A texture is stored as `<name>.dds` (the smaller levels with their mips) plus `<name>.dd0`, `.dd1`, ... (one larger
level each, the last one twice the `.dds`, the one before it four times, ...); each a whole DDS file. The level
picked is the largest not over the size asked for, else the `.dds` scaled down.

Flags read: `alphaTestEnable` / `alphaReference` (0-255) or an alpha-testing shader (`grid_alpha`) -> glTF `MASK`
with that cutoff, `doubleSided`; the wire
shaders (rigging, rails) and alpha-tested materials are drawn from both sides; glass is `BLEND`; the emissive
shaders are marked `emissive`. Normal, metal/gloss, ambient-occlusion and detail maps are not written.
"""

from __future__ import annotations

import io
import struct
from collections import OrderedDict
from dataclasses import dataclass, field

import numpy as np

from . import assetsbin, gamefiles

MATERIAL_SIZE = 120  # bytes per material prototype record (table 0)
# A property's type is its id's low 4 bits; its slot in that type's value array the rest.
BOOL, INT, UINT, FLOAT, TEXTURE, VEC2, VEC3, VEC4 = range(8)
_SIZES = {BOOL: (1, "<?"), INT: (4, "<i"), UINT: (4, "<I"), FLOAT: (4, "<f"), TEXTURE: (8, "<Q"),
          VEC2: (8, "<2f"), VEC3: (12, "<3f"), VEC4: (16, "<4f")}


@dataclass
class Material:
    path: str
    fx: str
    props: dict = field(default_factory=dict)  # name -> value (textures as their path)

    @property
    def diffuse(self) -> str:
        v = self.props.get("diffuseMap")
        return v if isinstance(v, str) else ""

    @property
    def wire(self) -> bool:
        return "wire" in self.fx.rsplit("/", 1)[-1].lower()

    @property
    def glass(self) -> bool:
        return "glass" in self.fx.rsplit("/", 1)[-1].lower()

    @property
    def emissive(self) -> bool:
        return "emissive" in self.fx.rsplit("/", 1)[-1].lower()

    @property
    def alpha_test(self) -> bool:
        """Alpha-tested: the flag, or a shader that always tests (`grid_alpha`: grilles, nets)."""
        return bool(self.props.get("alphaTestEnable")) or "alpha" in self.fx.rsplit("/", 1)[-1].lower()

    @property
    def cutoff(self) -> float:
        ref = self.props.get("alphaReference")
        return round(min(max(float(ref) / 255.0, 0.05), 0.95), 3) if isinstance(ref, (int, float)) and ref else 0.5

    @property
    def double_sided(self) -> bool:
        return bool(self.props.get("doubleSided")) or self.wire or self.alpha_test


def read_material(assets: assetsbin.Assets, path: str) -> Material | None:
    """A material file's shader and properties, from its prototype in the asset database (table 0)."""
    got = assets.prototype(path)
    if not got or got[0] != 0:
        return None
    _magic, base, cnt = assets.tables[0]
    if got[1] >= cnt:
        return None
    b = assets.b
    r = base + MATERIAL_SIZE * got[1]
    (n,) = struct.unpack_from("<H", b, r)
    ptrs = struct.unpack_from("<10q", b, r + 16)  # names, ids, then a value array per type
    (fx,) = struct.unpack_from("<Q", b, r + 0x68)
    props: dict = {}
    if n:
        names = struct.unpack_from(f"<{n}I", b, r + ptrs[0])
        ids = struct.unpack_from(f"<{n}H", b, r + ptrs[1])
        for sid, pid in zip(names, ids):
            kind, slot = pid & 15, pid >> 4
            if kind not in _SIZES or not ptrs[2 + kind]:
                continue
            size, fmt = _SIZES[kind]
            v = struct.unpack_from(fmt, b, r + ptrs[2 + kind] + size * slot)
            v = v[0] if len(v) == 1 else list(v)
            if kind == TEXTURE:
                v = assets.path_of.get(v, "")
            props[assets.name(sid)] = v
    return Material(path, assets.path_of.get(fx, ""), props)


def _side(data: bytes) -> int:
    if data[:4] != b"DDS ":
        return 0
    h, w = struct.unpack_from("<II", data, 12)
    return max(h, w)


class Textures:
    """Materials and base-colour images of one install, cached across ships (modules share theirs)."""

    def __init__(self, pk: gamefiles.Packages, assets: assetsbin.Assets, keep: int = 96):
        self.pk, self.assets, self.keep = pk, assets, keep
        self.materials: dict[str, Material | None] = {}
        self._images: OrderedDict[tuple[str, int], np.ndarray | None] = OrderedDict()
        self._encoded: OrderedDict[tuple[str, int, bool], bytes] = OrderedDict()
        self.failed: dict[str, str] = {}  # texture path -> why it could not be read

    def material(self, path: str) -> Material | None:
        if path not in self.materials:
            try:
                self.materials[path] = read_material(self.assets, path) if path and self.assets is not None else None
            except struct.error:
                self.materials[path] = None
        return self.materials[path]

    def _pick(self, path: str, side: int) -> bytes | None:
        """The DDS level of `path` best for `side` pixels: the largest not over it, else the smallest."""
        stem = path[:-4] if path.lower().endswith(".dds") else path
        if f"{stem}.dds" not in self.pk.files:
            return None
        base = self.pk.read(f"{stem}.dds")
        s = _side(base)
        extra = sorted((p for p in (f"{stem}.dd{k}" for k in range(8)) if p in self.pk.files), reverse=True)
        # The last `.ddN` is twice the `.dds`, the one before it four times, ...
        best, best_side = base, s
        for k, p in enumerate(extra):
            ps = s << (k + 1)
            if s and ps <= side:
                best, best_side = p, ps
        if best is base:
            return base
        data = self.pk.read(best)
        return data if _side(data) else base

    def image(self, path: str, side: int) -> np.ndarray | None:
        """A texture as RGBA bytes (h, w, 4), longest side at most `side`, or None where it cannot be read."""
        key = (path, side)
        if key in self._images:
            self._images.move_to_end(key)
            return self._images[key]
        img = None
        try:
            from PIL import Image

            data = self._pick(path, side)
            if data is None:
                self.failed[path] = "not in the install"
            else:
                im = Image.open(io.BytesIO(data))
                im.load()
                im = im.convert("RGBA")
                if max(im.size) > side:
                    f = side / max(im.size)
                    im = im.resize((max(1, round(im.size[0] * f)), max(1, round(im.size[1] * f))), Image.BOX)
                img = np.asarray(im, np.uint8)
        except Exception as e:  # noqa: BLE001 - an unreadable texture leaves the material its colour only
            self.failed[path] = f"{type(e).__name__}: {e}"
            img = None
        self._images[key] = img
        while len(self._images) > self.keep:
            self._images.popitem(last=False)
        return img

    def encoded(self, path: str, side: int, alpha: bool) -> bytes | None:
        """The image as JPEG (quality 85), or PNG with its alpha where `alpha`."""
        key = (path, side, alpha)
        if key in self._encoded:
            self._encoded.move_to_end(key)
            return self._encoded[key]
        img = self.image(path, side)
        if img is None:
            return None
        from PIL import Image

        out = io.BytesIO()
        if alpha:
            Image.fromarray(img, "RGBA").save(out, "PNG", optimize=False, compress_level=6)
        else:
            Image.fromarray(np.ascontiguousarray(img[..., :3]), "RGB").save(out, "JPEG", quality=85)
        data = out.getvalue()
        self._encoded[key] = data
        while len(self._encoded) > self.keep:
            self._encoded.popitem(last=False)
        return data


def average(img: np.ndarray, alpha: bool) -> np.ndarray:
    """An image's mean colour (RGBA bytes); where `alpha`, of the texels the alpha test keeps."""
    px = img.reshape(-1, 4).astype(np.float64)
    if alpha:
        keep = px[:, 3] >= 128
        if keep.any():
            px = px[keep]
    out = px.mean(0)
    out[3] = 255
    return np.clip(np.round(out), 0, 255).astype(np.uint8)


def sample(img: np.ndarray, uv: np.ndarray, size: int = 32) -> np.ndarray:
    """Each vertex's colour (RGBA bytes) from a blurred copy of the image (`size` px): the colour of its place."""
    from PIL import Image

    small = np.asarray(Image.fromarray(img, "RGBA").resize((size, size), Image.BOX), np.uint8)
    u = np.mod(np.nan_to_num(uv[:, 0]), 1.0)
    v = np.mod(np.nan_to_num(uv[:, 1]), 1.0)
    x = np.minimum((u * size).astype(np.int64), size - 1)
    y = np.minimum((v * size).astype(np.int64), size - 1)
    out = small[y, x].copy()
    out[:, 3] = 255
    return out


#: Longest side of a ship's images, and the most their encoded bytes may add up to per ship file.
MAX_SIDE = 1024
MIN_SIDE = 128
BUDGET = 3_000_000


class Paint:
    """One ship's materials: a material index per material file as its pieces come, each piece's colours (the
    blurred texture at its texture coordinates), and at the end the materials and images for `packglb.Built`:
    each image at most `MAX_SIDE`, the ones with the most pixels per square metre halved first until all fit
    `BUDGET` bytes."""

    def __init__(self, tex: Textures):
        self.tex = tex
        self.index: dict[str, int] = {}
        self.order: list[str] = []
        self.area: dict[str, float] = {}  # material file -> its surface on the finest level (m^2)
        self.facts: dict = {}  # what `finish` wrote

    def _material(self, mfm: str) -> int:
        if not mfm:
            return -1
        if mfm not in self.index:
            m = self.tex.material(mfm)
            if m is None:
                self.index[mfm] = -1
            else:
                self.index[mfm] = len(self.order)
                self.order.append(mfm)
        return self.index[mfm]

    def attrs(self, v: np.ndarray, f: np.ndarray, uv: np.ndarray | None, mfm: str, finest: bool = False) -> dict:
        """A piece's materials for `packglb.fit_parts`: {uv, col, mat}."""
        k = self._material(mfm)
        m = self.tex.material(mfm) if k >= 0 else None
        img = self.tex.image(m.diffuse, 64) if m is not None and m.diffuse else None
        if finest and k >= 0 and len(f):
            a = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
            self.area[mfm] = self.area.get(mfm, 0.0) + float(np.sqrt((a * a).sum(1)).sum() / 2)
        if img is None:
            col = np.repeat(np.array([[160, 160, 160, 255]], np.uint8), len(v), axis=0)
        elif uv is not None:
            col = sample(img, uv)
        else:
            col = np.repeat(average(img, m.alpha_test)[None, :], len(v), axis=0)
        return {"uv": uv, "col": col, "mat": k}

    def finish(self) -> tuple[list[dict], list[tuple[bytes, str]], dict]:
        """The materials, the images and what was read ({materials, images, imageBytes, unreadable})."""
        mats = [self.tex.material(p) for p in self.order]
        alpha_of: dict[str, bool] = {}
        area: dict[str, float] = {}
        for p, m in zip(self.order, mats):
            if m.diffuse:
                alpha_of[m.diffuse] = alpha_of.get(m.diffuse, False) or m.alpha_test or m.glass
                area[m.diffuse] = area.get(m.diffuse, 0.0) + self.area.get(p, 0.0)
        side = {t: MAX_SIDE for t in alpha_of}
        data: dict[str, bytes | None] = {t: self.tex.encoded(t, side[t], alpha_of[t]) for t in alpha_of}
        while sum(len(d) for d in data.values() if d) > BUDGET:
            live = [t for t in data if data[t] and side[t] > MIN_SIDE]
            if not live:
                break
            dims = {t: self.tex.image(t, side[t]).shape for t in live}
            t = max(live, key=lambda t: dims[t][0] * dims[t][1] / max(area.get(t, 0.0), 1e-3))
            side[t] = max(MIN_SIDE, max(dims[t][:2]) // 2)
            data[t] = self.tex.encoded(t, side[t], alpha_of[t])
        images: list[tuple[bytes, str]] = []
        image_of: dict[str, int] = {}
        for t, d in data.items():
            if d:
                image_of[t] = len(images)
                images.append((d, "image/png" if alpha_of[t] else "image/jpeg"))
        out = []
        for p, m in zip(self.order, mats):
            kind = "glass" if m.glass else "emissive" if m.emissive else ""
            out.append({"name": p.rsplit("/", 1)[-1].rsplit(".", 1)[0], "image": image_of.get(m.diffuse),
                        "alpha": "BLEND" if m.glass else "MASK" if m.alpha_test else "OPAQUE",
                        "cutoff": m.cutoff, "double": m.double_sided, "kind": kind, "factor": [1.0, 1.0, 1.0, 1.0]})
        unread = sorted(t for t in alpha_of if not data[t])
        return out, images, {"materials": len(out), "images": len(images),
                             "imageBytes": sum(len(d) for d, _m in images), "unreadable": len(unread)}
