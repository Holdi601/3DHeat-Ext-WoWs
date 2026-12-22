"""
The install's maps for `maplevel`: which spaces are maps, their names, and each placed model's visual, geometry and
colour from the asset database (`content/assets.bin`) or the space's own `models.bin` / `models.geometry`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from . import assetsbin, gamefiles, geometry, mapcolour, mapplants, maplevel, space

NEEDS = ("space.settings", "terrain.bin")


@dataclass
class MapInfo:
    name: str  # the space's folder, as replays name the map (`spaces/<name>`)
    title: str  # the game's English name, or the folder's
    kind: str  # "battle" (random/ranked/co-op maps), "operation" (scenarios), "event", "training"


def kind_of(name: str) -> str:
    if re.match(r"^\d\d_", name):
        return "training" if name.startswith("00_") else "battle"
    if re.match(r"^s\d\d_", name):
        return "operation"
    return "event"


def list_maps(pk: gamefiles.Packages, texts: dict[str, str] | None = None) -> list[MapInfo]:
    """Every space with a terrain that is a map (not the port, the ship-yard or the hangar backdrop)."""
    names = sorted({p.split("/")[1] for p in pk.files if p.startswith("spaces/") and p.count("/") >= 2})
    out = []
    for n in names:
        if space.NOT_MAPS.match(n) or not all(f"spaces/{n}/{f}" in pk.files for f in NEEDS):
            continue
        title = (texts or {}).get(f"IDS_SPACES/{n.upper()}") or n
        out.append(MapInfo(n, title, kind_of(n)))
    return out


def map_sources(game: Path, name: str) -> list[Path]:
    """The package files a map is read from (for the up-to-date check): its space's package(s) and the index."""
    pk = gamefiles.Packages(game)
    pkgs = sorted({pk.files[p].package for p in pk.files if p.startswith(f"spaces/{name}/")})
    return [game / "res_packages" / p for p in pkgs] + sorted((pk.build / "idx").glob("*.idx"))[:1]


def material_look(m, array: Callable[[str], list], image: Callable[[str, int], np.ndarray | None],
                  weather: mapcolour.Weather) -> mapcolour.TileLook | None:
    """An island material's colours (`mapcolour.TileLook`), None for any other material. `array(path)` gives a
    texture array's layers, `image(path, size)` a texture as RGB(A).

    - Island tiles (`pbs_tiled/landscape_*`): four ground layers (`AHArray`, picked by `g_tilesIndex`) mixed by the
      tile's weight picture (`blendMap`) over its own colour picture (`ODMap`, by `g_overlayOpacity`).
    - The older maps' islands and cliffs (`landscape_detail`, `landscape_multidetail`, `PBS_landscape_detail`): one
      colour picture of their own (`diffuseMap`, a detail map tiled over it). They get that picture per vertex and
      the weather's snow like the tiles; without this a map built only of them (Islands of Ice, Archipelago, ...)
      had no ground colours at all and a winter map stayed green."""
    if m is None:
        return None
    arr, blend = m.props.get("AHArray"), m.props.get("blendMap")
    if isinstance(arr, str) and isinstance(blend, str):
        layers = array(arr)
        idx = m.props.get("g_tilesIndex")
        idx = [int(i) for i in idx] if isinstance(idx, list) else list(range(len(layers)))
        pick = [layers[i] for i in idx if 0 <= i < len(layers)]
        bimg = image(blend, 512)
        od = m.props.get("ODMap")
        oimg = image(od, 1024) if isinstance(od, str) else None
        op = m.props.get("g_overlayOpacity")
        if pick and bimg is not None:
            return mapcolour.TileLook(pick, bimg, weather, oimg, op if isinstance(op, list) else None,
                                      m.props.get("g_tilesScale"))
        return None
    if "landscape" in (m.fx or "").lower() and m.diffuse:
        img = image(m.diffuse, 256)
        if img is not None and np.asarray(img).ndim == 3 and np.asarray(img).size:
            # No layers and no weights: the colour picture itself, then the snow.
            return mapcolour.TileLook([], np.zeros((1, 1, 4), np.float32), weather, img, None)
    return None


class Install:
    """One install opened once for many maps: the packages, the asset database and the materials' colours."""

    def __init__(self, game: Path):
        self.game = game
        self.pk = gamefiles.Packages(game)
        self.assets = assetsbin.Assets(self.pk.read("content/assets.bin"))
        self.texts = gamefiles.messages(self.pk)
        self._geo: dict[str, geometry.Geometry | None] = {}
        self._colour: dict[str, tuple[int, int, int]] = {}
        self._tex = None
        self._looks: dict[tuple, mapcolour.TileLook | None] = {}
        self._layers: dict[str, list] = {}
        self._plants: dict[str, tuple] = {}
        self._no_tex: set[str] = set()

    @property
    def build(self) -> str:
        return self.pk.build.name

    def maps(self) -> list[MapInfo]:
        return list_maps(self.pk, self.texts)

    def geometry(self, path: str) -> geometry.Geometry | None:
        if path not in self._geo:
            try:
                self._geo[path] = geometry.Geometry(self.pk.read(path)) if path in self.pk.files else None
            except (ValueError, KeyError, IndexError):
                self._geo[path] = None
        return self._geo[path]

    def colour(self, mfm: str) -> tuple[int, int, int]:
        """A material's mean base colour (its diffuse map), grey where it has none."""
        if mfm not in self._colour:
            rgb = (140, 136, 128)
            try:
                from . import textures

                if self._tex is None:
                    self._tex = textures.Textures(self.pk, self.assets, keep=8)
                m = self._tex.material(mfm) if mfm else None
                img = self._tex.image(m.diffuse, 16) if m is not None and m.diffuse else None
                if img is not None and img.size:
                    rgb = tuple(int(x) for x in np.asarray(img[..., :3], np.float64).reshape(-1, 3).mean(0))
            except Exception:  # noqa: BLE001 - a colour never stops a map
                pass
            self._colour[mfm] = rgb
        return self._colour[mfm]

    def _textures(self):
        from . import textures

        if self._tex is None:
            self._tex = textures.Textures(self.pk, self.assets, keep=8)
        return self._tex

    def _array(self, path: str) -> list:
        if path not in self._layers:
            try:
                # 256 px: enough for `TileLook.bake` (a layer repeats about ten times across a 1024 px picture).
                self._layers[path] = mapcolour.array_layers(self.pk.read(path), 256) if path in self.pk.files else []
            except Exception:  # noqa: BLE001 - an unreadable array leaves the tile its mean colour
                self._layers[path] = []
        return self._layers[path]

    def weather(self, name: str) -> mapcolour.Weather:
        p = f"spaces/{name}/space.ubersettings"
        snow, ah = mapcolour.read_weather(self.pk.read(p) if p in self.pk.files else None)
        w = mapcolour.Weather(snow)
        layers = self._array(ah) if ah else []
        if layers:
            w.snow_colour = tuple(float(x) for x in mapcolour.mean_rgb(layers[0]))
        return w

    def looks(self, name: str):
        """mfm -> the island tile material's colours (`mapcolour.TileLook`), None for any other material."""
        weather = self.weather(name)

        def get(mfm: str) -> mapcolour.TileLook | None:
            key = (mfm, weather.snow)
            if key not in self._looks:
                tl = None
                try:
                    m = self._textures().material(mfm) if mfm else None
                    tl = material_look(m, self._array, self._textures().image, weather)
                except Exception:  # noqa: BLE001 - a colour never stops a map
                    tl = None
                self._looks[key] = tl
            return self._looks[key]

        return get

    def _plant(self, path: str, name: str) -> tuple:
        if path not in self._plants:
            box = None
            try:
                box = mapplants.stsdk_box(self.pk.read(path)) if path in self.pk.files else None
            except Exception:  # noqa: BLE001
                box = None
            stem = path.rsplit("/", 1)[0] + "/" + name + "_spt_a.dds" if path else ""
            img = None
            try:
                img = self._textures().image(stem, 64) if stem else None
            except Exception:  # noqa: BLE001
                img = None
            self._plants[path] = (box, mapplants.kind_colours(img, name))
        return self._plants[path]

    def prop_texture(self, name: str, images: dict, tile_px: int = 1024, model_px: int = 512):
        """The placed models' pictures for `mapprops.Builder.texture` on map `name`, filling `images`: an island
        tile's material baked from its layers (`TileLook.bake`, `tile_px`), any other material's own base colour
        (`model_px`; cut out where the material tests alpha)."""
        from . import textures

        looks = self.looks(name)
        weather = self.weather(name)

        def get(mfm: str, uv, f, up, y):
            tl = looks(mfm)
            key = f"tile {mfm} {weather.snow:.2f}" if tl is not None else f"model {mfm}"
            if key in images:
                return key
            if key in self._no_tex:
                return None
            try:
                if tl is not None:
                    pic = tl.bake(uv, f, up, y, tile_px, maplevel.under_water)
                    images[key] = (textures.encode(pic, False, 88), "image/jpeg", None, False)
                    return key
                m = self._textures().material(mfm)
                img = self._textures().image(m.diffuse, model_px) if m is not None and m.diffuse else None
                if img is None or m.glass:
                    self._no_tex.add(key)
                    return None
                cut = m.cutoff if m.alpha_test and img.shape[-1] == 4 else None
                images[key] = (textures.encode(img, cut is not None, 85),
                               "image/png" if cut is not None else "image/jpeg", cut, m.double_sided)
                return key
            except Exception:  # noqa: BLE001 - a picture that cannot be made leaves the colour
                self._no_tex.add(key)
                return None

        return get

    def plant_tree(self, path: str, name: str):
        """The game's tree of a kind: (`mapplants.TreeMesh`, atlas RGBA, atlas PNG) or None."""
        key = ("tree", path)
        if key not in self._plants:
            got = None
            try:
                from . import textures

                mesh = mapplants.read_stsdk(self.pk.read(path)) if path in self.pk.files else None
                stem = path.rsplit("/", 1)[0] + "/" + name + "_spt_a.dds"
                img = self._textures().image(stem, mapplants.ATLAS_PX) if mesh is not None else None
                if mesh is not None and img is not None and img.ndim == 3 and img.shape[-1] == 4:
                    got = (mesh, img, textures.encode(img, True))
            except Exception:  # noqa: BLE001 - a tree that cannot be read is drawn as its built shape
                got = None
            self._plants[key] = got
        return self._plants[key]

    def plant_box(self, path: str):
        return self._plant(path, path.rsplit("/", 1)[-1].rsplit(".", 1)[0])[0]

    def plant_colours(self, path: str, name: str):
        return self._plant(path, name)[1]

    def files(self, name: str) -> maplevel.MapFiles:
        def get(f: str) -> bytes | None:
            p = f"spaces/{name}/{f}"
            return self.pk.read(p) if p in self.pk.files else None

        title = self.texts.get(f"IDS_SPACES/{name.upper()}") or name
        return maplevel.MapFiles(name, get("space.settings") or b"", get("terrain.bin") or b"", get("space.bin"),
                                 get("forest.bin"), get("minimap.png"), title, self.build, get("space.ubersettings"))

    def sources(self, name: str) -> Callable[[int], maplevel.Source | None]:
        """id -> the placed model's Source: a `.model` path of the asset database, or one of the space's own."""
        a = self.assets
        local_bin = f"spaces/{name}/models.bin"
        local = space.read_local_models(self.pk.read(local_bin), a) if local_bin in self.pk.files else space.LocalModels()
        local_geo_path = f"spaces/{name}/models.geometry"
        cache: dict[int, maplevel.Source | None] = {}

        def get(pid: int) -> maplevel.Source | None:
            if pid in cache:
                return cache[pid]
            src = None
            path = a.path_of.get(pid)
            if path and path.endswith(".model"):
                vp = a.model_visual(path)
                vis = a.visual(vp) if vp else None
                geo = self.geometry(vis.geometry) if vis is not None and vis.geometry else None
                if vis is not None and geo is not None:
                    src = maplevel.Source(path, vis, geo)
            elif pid in local.visuals:
                vis = local.visuals[pid]
                geo = self.geometry(local_geo_path)
                mfm = next((rs.mfm for rs in vis.render_sets.values() if rs.mfm), "")
                if geo is not None:
                    src = maplevel.Source(mfm or f"spaces/{name}/models.bin", vis, geo)
            cache[pid] = src
            return src

        return get

    def extract(self, name: str, out: Path, *, detail: str = "medium", source: str = "heat3d-wows-replay",
                plants: bool = True, log: Callable[[str], None] = lambda _t: None) -> dict:
        images: dict = {}  # the placed models' pictures, this map's (`prop_texture`)
        return maplevel.build(self.files(name), out, detail=detail, sources=self.sources(name), colour=self.colour,
                              source=source, look=self.looks(name), plant_box=self.plant_box,
                              plant_colours=self.plant_colours, plants=plants,
                              plant_tree=self.plant_tree, texture=self.prop_texture(name, images),
                              images=images, log=log)
