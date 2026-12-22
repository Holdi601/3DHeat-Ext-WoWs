"""
A ship's materials as the game paints them: each render set's material file (`.mfm`, a material prototype in the
asset database: shader, flags, numbers and texture paths) and its base colour (`diffuseMap`, the albedo the game
draws before camouflage), read from the game's DDS files and written into the model pack as JPEG (PNG where the
material is alpha-tested); on the finest level also its normal map and its metal/gloss map (glTF
`normalTexture` and `metallicRoughnessTexture`, `occlusionTexture` where the material has its own ambient-occlusion
map).

The game's maps as read from the files: `_n` (BC7) holds the normal's x in red and y in green, +y up as glTF
(checked on the real maps: the height field they describe only adds up that way), its blue channel is not the
normal's z (z is rebuilt as sqrt(1 - x^2 - y^2)); `_mg` holds gloss in red (roughness = 1 - gloss), metalness in
green and the camouflage paint mask in blue (`camouflage`); `_ao` the ambient occlusion (grey). glTF's
metal/roughness image is written as R = ambient occlusion (255 without one), G = roughness, B = metalness.

A texture is stored as `<name>.dds` (the smaller levels with their mips) plus `<name>.dd0`, `.dd1`, ... (one larger
level each, the last one twice the `.dds`, the one before it four times, ...); each a whole DDS file. The level
picked is the largest not over the size asked for, else the `.dds` scaled down.

Flags read: `alphaTestEnable` / `alphaReference` (0-255) or an alpha-testing shader (`grid_alpha`) -> glTF `MASK`
with that cutoff, `doubleSided`; the wire
shaders (rigging, rails) and alpha-tested materials are drawn from both sides; glass is `BLEND`; the emissive
shaders are marked `emissive`. Detail maps (`ship_atlas_detail`) are not written.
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


def resize_bands(im, size: tuple[int, int]):
    """An RGBA image resized channel by channel (box filter). Pillow weights an RGBA image's colour by its alpha
    when it resizes, so where alpha is 0 the colour came out black: wrong for pictures whose alpha is data, such
    as a ground tile's weight picture (its fourth layer's weight)."""
    from PIL import Image

    if im.mode != "RGBA":
        return im.resize(size, Image.BOX)
    return Image.merge("RGBA", [band.resize(size, Image.BOX) for band in im.split()])


@dataclass
class Material:
    path: str
    fx: str
    props: dict = field(default_factory=dict)  # name -> value (textures as their path)

    @property
    def diffuse(self) -> str:
        v = self.props.get("diffuseMap")
        return v if isinstance(v, str) else ""

    def _map(self, name: str) -> str:
        v = self.props.get(name)
        return v if isinstance(v, str) else ""

    @property
    def normal(self) -> str:
        return self._map("normalMap")

    @property
    def gloss(self) -> str:
        """The metal/gloss map (`_mg`: gloss, metalness, camouflage mask)."""
        return self._map("metallicGlossMap")

    @property
    def occlusion(self) -> str:
        """The material's own ambient-occlusion map ('' for none or the shared plain one)."""
        v = self._map("ambientOcclusionMap")
        return "" if not v or "default_ao" in v.lower() else v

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
                    im = resize_bands(im, (max(1, round(im.size[0] * f)), max(1, round(im.size[1] * f))))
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
        return self._cached(("a", path, side, alpha), lambda: self.image(path, side), alpha, 85)

    def _cached(self, key: tuple, make, alpha: bool, quality: int) -> bytes | None:
        if key in self._encoded:
            self._encoded.move_to_end(key)
            return self._encoded[key]
        img = make()
        if img is None:
            return None
        data = encode(img, alpha, quality)
        self._encoded[key] = data
        while len(self._encoded) > self.keep:
            self._encoded.popitem(last=False)
        return data

    def normal(self, path: str, side: int) -> np.ndarray | None:
        """A normal map as glTF stores it (RGB bytes: x, y, z; +y up), longest side at most `side`."""
        img = self.image(path, side) if path else None
        return None if img is None else normal_rgb(img)

    def metal_rough(self, gloss: str, occlusion: str, side: int) -> np.ndarray | None:
        """glTF's metal/roughness image of a material (R = ambient occlusion or 255, G = roughness, B = metalness)."""
        mg = self.image(gloss, side) if gloss else None
        if mg is None:
            return None
        ao = self.image(occlusion, side) if occlusion else None
        return metal_rough_rgb(mg, ao)

    def encoded_normal(self, path: str, side: int) -> bytes | None:
        return self._cached(("n", path, side), lambda: self.normal(path, side), False, 90)

    def encoded_metal_rough(self, gloss: str, occlusion: str, side: int) -> bytes | None:
        return self._cached(("mr", gloss, occlusion, side), lambda: self.metal_rough(gloss, occlusion, side), False, 90)


def encode(img: np.ndarray, alpha: bool, quality: int = 85) -> bytes:
    """RGBA or RGB bytes as JPEG (`quality`), or PNG with its alpha where `alpha`."""
    from PIL import Image

    out = io.BytesIO()
    if alpha:
        Image.fromarray(np.ascontiguousarray(img), "RGBA").save(out, "PNG", optimize=False, compress_level=6)
    else:
        Image.fromarray(np.ascontiguousarray(img[..., :3]), "RGB").save(out, "JPEG", quality=quality)
    return out.getvalue()


def normal_rgb(img: np.ndarray) -> np.ndarray:
    """The game's normal map (x red, y green; blue not z) as a full glTF normal image: z rebuilt."""
    x = img[..., 0].astype(np.float64) / 127.5 - 1.0
    y = img[..., 1].astype(np.float64) / 127.5 - 1.0
    ln = np.sqrt(x * x + y * y)
    over = ln > 1.0
    x = np.where(over, x / np.maximum(ln, 1e-9), x)
    y = np.where(over, y / np.maximum(ln, 1e-9), y)
    z = np.sqrt(np.clip(1.0 - x * x - y * y, 0.0, 1.0))
    n = np.stack([x, y, z], -1)
    return np.clip(np.round((n * 0.5 + 0.5) * 255.0), 0, 255).astype(np.uint8)


def metal_rough_rgb(mg: np.ndarray, ao: np.ndarray | None = None) -> np.ndarray:
    """glTF metal/roughness bytes from the game's metal/gloss map (gloss red, metalness green) and its ambient
    occlusion (grey; None = 255)."""
    h, w = mg.shape[:2]
    out = np.empty((h, w, 3), np.uint8)
    if ao is not None and ao.shape[:2] != (h, w):
        from PIL import Image

        ao = np.asarray(Image.fromarray(ao).resize((w, h), Image.BILINEAR), np.uint8)
    out[..., 0] = 255 if ao is None else ao[..., 0]
    out[..., 1] = 255 - mg[..., 0]
    out[..., 2] = mg[..., 1]
    return out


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
#: Normal and metal/roughness maps (finest level only): longest side, the least they are halved to, their budget.
MAP_SIDE = 512
MAP_MIN_SIDE = 64
MAP_BUDGET = 2_000_000
#: Each camouflage variant's own base-colour images.
LOOK_BUDGET = 3_000_000


def fit(keys: list, make, dims, area: dict, budget: int, start: int, low: int) -> dict:
    """Each key's encoded image (`make(key, side)`), the ones with the most pixels per square metre (`dims(key,
    side)` -> shape, `area[key]`) halved first until all fit `budget` bytes."""
    side = {k: start for k in keys}
    data = {k: make(k, side[k]) for k in keys}
    while sum(len(d) for d in data.values() if d) > budget:
        live = [k for k in data if data[k] and side[k] > low]
        if not live:
            break
        shape = {k: dims(k, side[k]) for k in live}
        k = max(live, key=lambda k: shape[k][0] * shape[k][1] / max(area.get(k, 0.0), 1e-3))
        side[k] = max(low, max(shape[k][:2]) // 2)
        data[k] = make(k, side[k])
    return data


class Paint:
    """One ship's materials: a material index per material file as its pieces come, each piece's colours (the
    blurred texture of the look drawn by default at its texture coordinates), and at the end the materials and
    images for `packglb.Built`: base colour images at most `MAX_SIDE` within `BUDGET` bytes, normal and
    metal/roughness maps at most `MAP_SIDE` within `MAP_BUDGET`, each camouflage look's repainted images within
    `LOOK_BUDGET` (the ones with the most pixels per square metre halved first).

    `looks` (`camouflage.Look`): the ship's camouflages; with any, the unit gets glTF material variants: the looks
    (the first drawn by default) and the base paint last."""

    def __init__(self, tex: Textures, looks: list | None = None, maps: bool = True):
        self.tex = tex
        self.looks = list(looks or [])
        self.maps = maps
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

    def _shown(self, m: Material, side: int) -> np.ndarray | None:
        """The base colour drawn by default (the first look's where it repaints the material)."""
        if self.looks and self.looks[0].changes(m):
            img = self.looks[0].image(m, side)
            if img is not None:
                return img
        return self.tex.image(m.diffuse, side) if m.diffuse else None

    def attrs(self, v: np.ndarray, f: np.ndarray, uv: np.ndarray | None, mfm: str, finest: bool = False) -> dict:
        """A piece's materials for `packglb.fit_parts`: {uv, col, mat}."""
        k = self._material(mfm)
        m = self.tex.material(mfm) if k >= 0 else None
        img = self._shown(m, 64) if m is not None else None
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
        """The materials, the images and what was read ({materials, images, imageBytes, unreadable, ...}); the
        variants in `facts['variants']` (glTF variant objects) where the ship has looks."""
        tex = self.tex
        mats = [tex.material(p) for p in self.order]
        alpha_of: dict[str, bool] = {}
        area: dict[str, float] = {}
        for p, m in zip(self.order, mats):
            if m.diffuse:
                alpha_of[m.diffuse] = alpha_of.get(m.diffuse, False) or m.alpha_test or m.glass
                area[m.diffuse] = area.get(m.diffuse, 0.0) + self.area.get(p, 0.0)
        data = fit(list(alpha_of), lambda t, s: tex.encoded(t, s, alpha_of[t]), lambda t, s: tex.image(t, s).shape,
                   area, BUDGET, MAX_SIDE, MIN_SIDE)
        images: list[tuple[bytes, str]] = []
        image_of: dict[str, int] = {}
        for t, d in data.items():
            if d:
                image_of[t] = len(images)
                images.append((d, "image/png" if alpha_of[t] else "image/jpeg"))
        base_bytes = sum(len(d) for d, _m in images)
        # Each look's repainted images: one per (base colour, paint mask, part category).
        look_of: list[dict[str, int]] = []  # per look: material file -> image index
        look_bytes = 0
        for look in self.looks:
            rep: dict[tuple, Material] = {}
            key_of: dict[str, tuple] = {}
            larea: dict[tuple, float] = {}
            for p, m in zip(self.order, mats):
                if look.changes(m) and m.diffuse in image_of:
                    key = (m.diffuse, m.gloss, look.category(m))
                    rep.setdefault(key, m)
                    key_of[p] = key
                    larea[key] = larea.get(key, 0.0) + self.area.get(p, 0.0)

            def make(key, s, look=look, rep=rep):
                img = look.image(rep[key], s)
                return None if img is None else encode(img, alpha_of[key[0]], 85)

            ldata = fit(list(rep), make, lambda key, s: tex.image(key[0], s).shape, larea, LOOK_BUDGET, MAX_SIDE,
                        MIN_SIDE)
            at: dict[tuple, int] = {}
            for key, d in ldata.items():
                if d:
                    at[key] = len(images)
                    images.append((d, "image/png" if alpha_of[key[0]] else "image/jpeg"))
                    look_bytes += len(d)
            look_of.append({p: at[key] for p, key in key_of.items() if key in at})
        # Normal and metal/roughness maps for the finest level.
        normal_at: dict[str, int] = {}
        mr_at: dict[tuple[str, str], int] = {}
        map_bytes = 0
        if self.maps:
            keys: list[tuple] = []
            marea: dict[tuple, float] = {}
            for p, m in zip(self.order, mats):
                if m.glass:
                    continue
                for key in ((("n", m.normal),) if m.normal else ()) + ((("mr", m.gloss, m.occlusion),) if m.gloss else ()):
                    if key not in marea:
                        keys.append(key)
                    marea[key] = marea.get(key, 0.0) + self.area.get(p, 0.0)

            def mmake(key, s):
                return tex.encoded_normal(key[1], s) if key[0] == "n" else tex.encoded_metal_rough(key[1], key[2], s)

            mdata = fit(keys, mmake, lambda key, s: tex.image(key[1], s).shape, marea, MAP_BUDGET, MAP_SIDE,
                        MAP_MIN_SIDE)
            for key, d in mdata.items():
                if d:
                    (normal_at if key[0] == "n" else mr_at)[key[1] if key[0] == "n" else key[1:]] = len(images)
                    images.append((d, "image/jpeg"))
                    map_bytes += len(d)
        # The variants: the looks (the first drawn by default), then the base paint.
        variants: list[dict] = []
        if self.looks:
            variants = [{"name": lk.name, "extras": dict(lk.extras)} for lk in self.looks]
            variants[0]["extras"]["default"] = True
            variants.append({"name": "base", "extras": {"label": "Standard paint", "source": "default"}})
        out = []
        for p, m in zip(self.order, mats):
            kind = "glass" if m.glass else "emissive" if m.emissive else ""
            base = image_of.get(m.diffuse)
            per = [lk.get(p, base) for lk in look_of] + [base]  # image per variant
            shown = per[0] if variants else base
            mat = {"name": p.rsplit("/", 1)[-1].rsplit(".", 1)[0], "image": shown,
                   "alpha": "BLEND" if m.glass else "MASK" if m.alpha_test else "OPAQUE",
                   "cutoff": m.cutoff, "double": m.double_sided, "kind": kind, "factor": [1.0, 1.0, 1.0, 1.0]}
            g = tex.image(m.gloss, 64) if m.gloss else None
            if g is not None:
                mat["roughness"] = round(1.0 - float(g[..., 0].mean()) / 255.0, 3)
                mat["metallic"] = round(float(g[..., 1].mean()) / 255.0, 3)
            if m.normal in normal_at:
                mat["normal"] = normal_at[m.normal]
            if (m.gloss, m.occlusion) in mr_at:
                mat["mr"] = mr_at[(m.gloss, m.occlusion)]
                mat["occlusion"] = bool(m.occlusion)
            alt = {}
            if variants and shown is not None:
                ref = self._shown(m, 64)
                for vi in range(1, len(variants)):
                    if per[vi] is not None and per[vi] != shown:
                        img = self.looks[vi].image(m, 64) if vi < len(self.looks) else tex.image(m.diffuse, 64)
                        fac = [1.0, 1.0, 1.0, 1.0]
                        if img is not None and ref is not None:
                            a, b = average(img, m.alpha_test)[:3], average(ref, m.alpha_test)[:3]
                            fac = [round(float(min(1.0, x / max(float(y), 1.0))), 4) for x, y in zip(a, b)] + [1.0]
                        alt[vi] = {"image": per[vi], "factor": fac}
            if alt:
                mat["alt"] = alt
            out.append(mat)
        unread = sorted(t for t in alpha_of if not data[t])
        facts = {"materials": len(out), "images": len(images), "imageBytes": sum(len(d) for d, _m in images),
                 "unreadable": len(unread), "baseBytes": base_bytes, "mapBytes": map_bytes}
        if variants:
            facts.update(variants=variants, lookBytes=look_bytes,
                         repainted=sum(1 for mt in out if mt.get("alt")))
        return out, images, facts
