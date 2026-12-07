"""
A ship's permanent camouflage as the game puts it on: the ship's native permoflage (parameter table: the ship's
`nativePermoflage` -> an `Exterior` entry with `camouflage`, and where `isModifiedGeometry` its own hull and mount
models in `hullConfig` / `nodesConfig`), drawn from `camouflages.xml`:

- `shipgroups.xml`: named groups of ships; `colorschemes.xml`: colour schemes of four linear RGBA colours.
- `camouflage` entries (several may share a name: the one for the ship is the one naming it in `targetShip`, else
  the one naming one of its groups in `shipGroups`, else one naming neither): `tiled`, `useColorScheme`, `UV` (per
  part category: scale u v, offset u v, rotate in radians) and `Textures` (per part category: a texture; `Tile` for
  every category without its own), `colorSchemes` (the first is the one the game shows first).
- Part categories: `Hull` (the ship's own material), `DeckHouse`, `Bulge` (ship materials named so), `Gun` (gun
  and torpedo mounts), `Director` (directors, range finders, radars), `Misc` (the rest: catapults, boats, common
  parts), `Wire` (rigging, where the camouflage has a `Wire` texture), `Plane`, `Float`.

Where the camouflage goes: the blue channel of the material's metal/gloss map (`metallicGlossMap`, `_mg`) is the
paint mask (painted hull sides and superstructure white; decks, waterline and bare metal black). With a colour
scheme the camouflage texture is a colour index (black = colour 0, red = colour 1, green = colour 2, blue =
colour 3; alpha of the colour = how much it covers); without one its colour is the paint itself. The texture is
sampled at the part's texture coordinates times the category's scale plus its offset (tiled patterns repeat).
The result is baked into one base-colour image per material: the paint colour, shaded by the base texture's own
light and dark (dirt, panel lines) so the details stay. Metal/gloss swaps of a camouflage (`_mgn`) are not baked.
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import numpy as np

CATEGORIES = ("Hull", "DeckHouse", "Bulge", "Gun", "Director", "Misc", "Wire", "Plane", "Float")
#: Base texture brightness relative to its painted mean, kept as shade on the paint (detail stays, colour changes).
SHADE = (0.6, 1.4)


@dataclass
class Camo:
    name: str
    tiled: bool = False
    color_scheme: bool = False
    uv: dict[str, tuple[float, float, float, float, float]] = field(default_factory=dict)
    textures: dict[str, str] = field(default_factory=dict)
    schemes: list[str] = field(default_factory=list)
    targets: set[str] = field(default_factory=set)
    groups: list[str] = field(default_factory=list)
    realm: str = ""

    def texture(self, cat: str) -> str:
        """The texture of a part category: its own, else the `Tile` one ('' where the category stays as it is)."""
        return self.textures.get(cat) or self.textures.get("Tile", "")

    def transform(self, cat: str) -> tuple[float, float, float, float, float]:
        """Scale u, v, offset u, v, rotation of a category: its own, else `Tile`'s, else none."""
        return self.uv.get(cat) or self.uv.get("Tile") or (1.0, 1.0, 0.0, 0.0, 0.0)


def _text(e: ET.Element | None) -> str:
    return (e.text or "").strip() if e is not None else ""


def _floats(s: str) -> list[float]:
    out = []
    for w in s.split():
        try:
            out.append(float(w))
        except ValueError:
            pass
    return out


class Camouflages:
    """`camouflages.xml` read: ship groups, colour schemes and every camouflage entry by name."""

    def __init__(self, data: bytes):
        root = ET.fromstring(data)
        self.groups: dict[str, set[str]] = {}
        self.schemes: dict[str, np.ndarray] = {}
        self.by_name: dict[str, list[Camo]] = {}
        sg = root.find("shipgroups.xml")
        for g in (sg if sg is not None else []):
            self.groups[g.tag] = set(_text(g.find("ships")).split())
        cs = root.find("colorschemes.xml")
        for s in (cs if cs is not None else []):
            cols = []
            for k in range(4):
                v = _floats(_text(s.find(f"color{k}")))
                cols.append((v + [0.0, 0.0, 0.0, 0.0])[:4])
            self.schemes[_text(s.find("name"))] = np.array(cols, np.float64)
        for e in root.iter("camouflage"):
            c = Camo(_text(e.find("name")))
            c.tiled = _text(e.find("tiled")).lower() == "true"
            c.color_scheme = _text(e.find("useColorScheme")).lower() == "true"
            c.targets = set(_text(e.find("targetShip")).split())
            c.groups = _text(e.find("shipGroups")).split()
            c.realm = _text(e.find("realm")).lower()
            for u in (e.find("UV") if e.find("UV") is not None else []):
                sc = (_floats(_text(u.find("scale"))) + [1.0, 1.0])[:2]
                of = (_floats(_text(u.find("offset"))) + [0.0, 0.0])[:2]
                ro = (_floats(_text(u.find("rotate"))) + [0.0])[0]
                c.uv[u.tag] = (sc[0], sc[1], of[0], of[1], ro)
            for t in (e.find("Textures") if e.find("Textures") is not None else []):
                if t.tag in CATEGORIES or t.tag == "Tile":
                    path = _text(t)
                    if path:
                        c.textures[t.tag] = path
            for s in e.findall("colorSchemes"):
                name = (s.text or "").strip()
                if name:
                    c.schemes.append(name)
            if c.name:
                self.by_name.setdefault(c.name, []).append(c)

    def pick(self, name: str, ship: str) -> Camo | None:
        """The entry of camouflage `name` for `ship`: the one naming the ship, else one of its groups, else the
        general one (entries for the Chinese realm only are left out)."""
        cands = [c for c in self.by_name.get(name, []) if c.realm in ("", "all", "notcn")] or \
            self.by_name.get(name, [])
        for c in cands:
            if ship in c.targets:
                return c
        for c in cands:
            if any(ship in self.groups.get(g, ()) for g in c.groups):
                return c
        for c in cands:
            if not c.targets and not c.groups:
                return c
        return None

    def colours(self, camo: Camo) -> np.ndarray | None:
        """The colour scheme the game shows first for `camo` (4 linear RGBA), or None without one."""
        if not camo.color_scheme:
            return None
        for s in camo.schemes:
            if s in self.schemes:
                return self.schemes[s]
        return None


def category(mfm: str, fx: str = "", camo: Camo | None = None) -> str:
    """A material's part category for the camouflage, from where its file lies and its name."""
    p = mfm.lower()
    name = p.rsplit("/", 1)[-1]
    if "wire" in fx.rsplit("/", 1)[-1].lower() and camo is not None and "Wire" in camo.textures:
        return "Wire"
    if "/ship/" in p:
        if "deckhouse" in name:
            return "DeckHouse"
        if "bulge" in name:
            return "Bulge"
        return "Hull"
    if "/gun/" in p:
        return "Gun"
    if any(w in p for w in ("/director/", "/finder/", "/radar/")):
        return "Director"
    if any(w in p for w in ("/airplane/", "/aircraft/", "/plane/")):
        return "Plane"
    return "Misc"


def srgb_to_linear(c: np.ndarray) -> np.ndarray:
    c = np.asarray(c, np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(c: np.ndarray) -> np.ndarray:
    c = np.clip(np.asarray(c, np.float64), 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1 / 2.4) - 0.055)


def sample_wrapped(img: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Bilinear samples (float RGBA 0..255) of `img` at texture coordinates u, v (0..1 repeats; v 0 = top row)."""
    h, w = img.shape[:2]
    x = np.mod(u * w - 0.5, w)
    y = np.mod(v * h - 0.5, h)
    x0 = np.floor(x).astype(np.int64)
    y0 = np.floor(y).astype(np.int64)
    fx = (x - x0)[..., None]
    fy = (y - y0)[..., None]
    x1 = (x0 + 1) % w
    y1 = (y0 + 1) % h
    im = img.astype(np.float64)
    top = im[y0, x0] * (1 - fx) + im[y0, x1] * fx
    bot = im[y1, x0] * (1 - fx) + im[y1, x1] * fx
    return top * (1 - fy) + bot * fy


def bake(albedo: np.ndarray, mask: np.ndarray | None, camo_tex: np.ndarray,
         transform: tuple[float, float, float, float, float], colours: np.ndarray | None) -> np.ndarray:
    """The base colour (RGBA bytes, h x w) with the camouflage painted on where `mask` (h x w, 0..1) is set."""
    h, w = albedo.shape[:2]
    su, sv, ou, ov, rot = transform
    u, v = np.meshgrid((np.arange(w) + 0.5) / w, (np.arange(h) + 0.5) / h)
    if rot:
        c, s = math.cos(rot), math.sin(rot)
        u, v = u * c - v * s, u * s + v * c
    t = sample_wrapped(camo_tex, u * su + ou, v * sv + ov) / 255.0
    if colours is not None:
        r, g, b = t[..., 0], t[..., 1], t[..., 2]
        w0 = np.clip(1.0 - r - g - b, 0.0, 1.0)
        wts = np.stack([w0, r, g, b], -1)
        mix = wts @ colours  # (h, w, 4) linear RGB + cover
        col, cover = mix[..., :3], np.clip(mix[..., 3], 0.0, 1.0)
    else:
        col, cover = srgb_to_linear(t[..., :3]), np.ones((h, w))
    base = srgb_to_linear(albedo[..., :3] / 255.0)
    m = np.ones((h, w)) if mask is None else np.clip(mask, 0.0, 1.0)
    lum = base @ np.array([0.2126, 0.7152, 0.0722])
    sel = m > 0.5
    ref = float(lum[sel].mean()) if sel.any() else float(lum.mean())
    shade = np.clip(lum / max(ref, 1e-4), *SHADE)[..., None]
    k = (m * cover)[..., None]
    out = base * (1 - k) + col * shade * k
    rgb = np.round(linear_to_srgb(out) * 255.0)
    res = albedo.copy()
    res[..., :3] = np.clip(rgb, 0, 255).astype(np.uint8)
    return res


@dataclass
class Native:
    """A ship's native permoflage: its parameter entry, the camouflage drawn for it and that camouflage's colours."""
    key: str
    label: str
    entry: dict
    camo: Camo | None
    colours: np.ndarray | None

    @property
    def geometry(self) -> bool:
        return bool(self.entry.get("isModifiedGeometry")) and bool(self.entry.get("hullConfig") or
                                                                    self.entry.get("nodesConfig"))


def native(gp: dict, ship_key: str, ship: dict, camos: Camouflages | None, texts: dict[str, str] | None = None
           ) -> Native | None:
    """The ship's native permoflage (the look the game gives it by default), or None without one."""
    key = ship.get("nativePermoflage")
    entry = gp.get(key) if isinstance(key, str) and key else None
    if not isinstance(entry, dict):
        return None
    camo = None
    name = entry.get("camouflage")
    if camos is not None and isinstance(name, str) and name:
        camo = camos.pick(name, ship_key)
        if camo is not None and not camo.textures:
            camo = None
    texts = texts or {}
    label = texts.get(f"IDS_{key.upper()}") or texts.get(f"IDS_{entry.get('index', '')}") or ""
    if label.strip().lower() in ("", "default", "special", "standard"):
        label = "Permanent camouflage"  # the game's generic names say nothing beside the base paint
    return Native(key, label, entry, camo, camos.colours(camo) if camo is not None and camos is not None else None)


def with_models(ship: dict, entry: dict) -> dict:
    """The ship's parameters with the permoflage's own hull and mount models (`hullConfig`, `nodesConfig`)."""
    out = dict(ship)
    for hk, conf in (entry.get("hullConfig") or {}).items():
        if isinstance(out.get(hk), dict) and isinstance(conf, dict) and conf.get("model"):
            out[hk] = {**out[hk], "model": conf["model"]}
    for ck, nodes in (entry.get("nodesConfig") or {}).items():
        if not isinstance(out.get(ck), dict) or not isinstance(nodes, dict):
            continue
        comp = dict(out[ck])
        for hp, conf in nodes.items():
            if isinstance(comp.get(hp), dict) and isinstance(conf, dict) and conf.get("model"):
                comp[hp] = {**comp[hp], "model": conf["model"]}
        out[ck] = comp
    return out


class Look:
    """One camouflage on one ship (a glTF material variant): which materials it repaints and their baked base
    colour. `tex` is the install's `textures.Textures`."""

    def __init__(self, tex, camo: Camo, colours: np.ndarray | None, name: str, extras: dict, keep: int = 32):
        self.tex, self.camo, self.colours, self.name, self.extras = tex, camo, colours, name, extras
        self.keep = keep
        self._baked: dict[tuple, np.ndarray | None] = {}
        self._order: list[tuple] = []

    def category(self, m) -> str:
        return category(m.path, m.fx, self.camo)

    def changes(self, m) -> bool:
        """Whether the camouflage repaints material `m` (a painted material: it has a base colour and a paint mask)."""
        return bool(m is not None and m.diffuse and m.gloss and not (m.glass or m.emissive)
                    and self.camo.texture(self.category(m)))

    def image(self, m, side: int) -> np.ndarray | None:
        """Material `m`'s base colour with the camouflage on (RGBA bytes, longest side at most `side`)."""
        if not self.changes(m):
            return None
        cat = self.category(m)
        key = (m.diffuse, m.gloss, cat, side)
        if key in self._baked:
            return self._baked[key]
        out = None
        base = self.tex.image(m.diffuse, side)
        camo = self.tex.image(self.camo.texture(cat), 1024)
        if base is not None and camo is not None:
            mask = None
            if cat != "Wire":
                mg = self.tex.image(m.gloss, max(base.shape[:2]))
                if mg is not None:
                    if mg.shape[:2] != base.shape[:2]:
                        from PIL import Image

                        mg = np.asarray(Image.fromarray(mg).resize(base.shape[1::-1], Image.BILINEAR), np.uint8)
                    mask = mg[..., 2].astype(np.float64) / 255.0
            out = bake(base, mask, camo, self.camo.transform(cat), self.colours)
        self._baked[key] = out
        self._order.append(key)
        while len(self._order) > self.keep:
            self._baked.pop(self._order.pop(0), None)
        return out
