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

from . import assetsbin, gamefiles, geometry, maplevel, space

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

    def files(self, name: str) -> maplevel.MapFiles:
        def get(f: str) -> bytes | None:
            p = f"spaces/{name}/{f}"
            return self.pk.read(p) if p in self.pk.files else None

        title = self.texts.get(f"IDS_SPACES/{name.upper()}") or name
        return maplevel.MapFiles(name, get("space.settings") or b"", get("terrain.bin") or b"", get("space.bin"),
                                 get("forest.bin"), get("minimap.png"), title, self.build)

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
                log: Callable[[str], None] = lambda _t: None) -> dict:
        return maplevel.build(self.files(name), out, detail=detail, sources=self.sources(name), colour=self.colour,
                              source=source, log=log)
