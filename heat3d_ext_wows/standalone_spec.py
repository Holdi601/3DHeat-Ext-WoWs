"""
The standalone app's description of this tool (app/spec.py): the World of
Warships install (Steam on any system, the launcher's Games folders, or the
folder you choose), its `replays` folder, and the conversions as tasks:
replays into matches, the ship catalogue and the local model pack from the
install. Its maps are the install's spaces (battle maps, operations, events), each
extracted as a 3DHeat level (`maplevel`); its other content (kit contract 2026-11-28) is the
catalogue (ships, shells, consumables, upgrades) and the model pack, both made
from the build's package index, so a game update shows them as changed and the
catalogue's new ships, consumables and upgrades are listed by id. `python -m heat3d_ext_wows.standalone_spec`
runs the app from a checkout; the release executables run the same.
"""

from __future__ import annotations

from pathlib import Path

from . import __version__
from .app import paths
from .app.spec import GameSpec, Input, MapSource, Replays, Spec, Task, game_folders


def _find(given: str | None) -> Path | None:
    from .gamefiles import find_install

    try:
        return find_install(given)
    except (FileNotFoundError, OSError):
        return None


def _build(game: Path) -> str | None:
    from .gamefiles import builds

    found = builds(game)
    return found[0].name if found else None


def _game() -> Path | None:
    return game_folders(SPEC).get("wows")


def _replays(levels: Path) -> str:
    game = _game()
    return str(game / "replays") if game and (game / "replays").is_dir() else ""


def _with_game(argv: list[str]) -> list[str]:
    game = _game()
    return argv + (["--game", str(game)] if game else [])

def _replay_info(path: Path) -> dict:
    """`info <replay> --json`: the header only (replay_info.py)."""
    from .replay_info import info

    return info(path)


# ------------------------------------------------------------- content (kit contract 2026-11-28)


def _content_source(cid: str, title: str, sources: list[Path], kind: str, note: str = "") -> MapSource:
    """A MapSource with `kind`, also with a kit that has no `kind` field yet (it is then an attribute)."""
    try:
        return MapSource(cid, title, sources, note=note, kind=kind)  # type: ignore[call-arg]
    except TypeError:
        m = MapSource(cid, title, sources, note=note)
        m.kind = kind  # type: ignore[attr-defined]
        return m


def _content_files(game: Path) -> list[Path]:
    """What the catalogue and the models are made from: the newest build's package index and English texts."""
    from .gamefiles import builds

    found = builds(game)
    if not found:
        return []
    b = found[0]
    files = sorted((b / "idx").glob("*.idx"))
    mo = b / "res" / "texts" / "en" / "LC_MESSAGES" / "global.mo"
    return files + ([mo] if mo.is_file() else [])


def _contents(game: Path) -> list[MapSource]:
    files = _content_files(game)
    if not files:
        return []
    return [_content_source("catalog", "Ships, shells, consumables and upgrades", files, "catalog", "catalog.json"),
            _content_source("models", "Ship models (local model pack)", files, "models", "model-packs/wows")]


def _extract_content(game: Path, m: MapSource, out: Path, log) -> list[Path]:
    """`catalog` -> <out>/catalog.json; `models` -> <levels>/model-packs/wows (out is <levels>/wows)."""
    from . import shippack

    source = f"heat3d-wows-replay {__version__}"
    if m.id == "catalog":
        target = out / "catalog.json"
        c = shippack.write_catalog(game, target, source=source)
        log(f"catalogue: {len(c['items'])} items, build {c['gameBuild']}")
        return [target]
    if m.id == "models":
        pack = out.parent / "model-packs" / "wows"
        pack.mkdir(parents=True, exist_ok=True)
        r = shippack.write_pack(game, pack, source=source, say=log)
        return sorted(pack.glob("*.glb")) + [p for p in (pack / "model-pack.json",) if p.is_file()] if r["units"] else []
    raise ValueError(f"unknown content {m.id}")


def _catalog_items(game: Path) -> dict[str, list[str]]:
    """The item ids the install holds now, by kind (vehicle = ship, weapon, gadget = consumable, equipment = upgrade)."""
    from . import shippack

    return shippack.item_ids(shippack.install_catalog(game))


def _extracted_items(out: Path) -> dict[str, list[str]]:
    import json

    from . import shippack

    try:
        return shippack.item_ids(json.loads((out / "catalog.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------- maps (each space as a 3DHeat level)


def _maps(game: Path) -> list[MapSource]:
    """Every map of the install (battle maps, operations, events; not the port): its id is the space's folder, as
    replays name it; its sources the space's own package files."""
    from . import gamefiles, mapinstall

    pk = gamefiles.Packages(game)
    texts = gamefiles.messages(pk)
    pkgs: dict[str, set[str]] = {}
    for p, f in pk.files.items():
        if p.startswith("spaces/"):
            pkgs.setdefault(p.split("/")[1], set()).add(f.package)
    out = []
    for m in mapinstall.list_maps(pk, texts):
        files = [game / "res_packages" / x for x in sorted(pkgs.get(m.name, ())) if x]
        out.append(MapSource(m.name, m.title, files, note=f"{m.kind} {m.name}"))
    return out


_INSTALL: dict[str, object] = {}


def _extract(game: Path, m: MapSource, out: Path, log) -> list[Path]:
    """One map -> <out>/<map>/<map>.glb, .json and _minimap.png (out is <levels>/wows)."""
    from . import mapinstall

    key = str(game)
    if key not in _INSTALL:  # the asset database is read once for every map of a run
        _INSTALL.clear()
        _INSTALL[key] = mapinstall.Install(game)
    inst = _INSTALL[key]
    doc = inst.extract(m.id, out, source=f"heat3d-wows-replay {__version__}", log=log)  # type: ignore[attr-defined]
    log(f"{m.id}: {doc['trianglesTotal']:,} triangles, {doc['glbBytes'] / 1e6:.0f} MB, {doc['seconds']:.0f} s")
    return _map_outputs(out, m.id)


def _map_outputs(out: Path, name: str) -> list[Path]:
    folder = out / name
    return [p for p in (folder / f"{name}.glb", folder / f"{name}.json", folder / f"{name}_minimap.png") if p.is_file()]


def _existing_outputs(out: Path, m: MapSource) -> list[Path]:
    return _map_outputs(out, m.id)


def _hooks(**hooks) -> dict:
    """The contract's GameSpec fields this kit knows (all of them once the kit is synced)."""
    known = getattr(GameSpec, "__dataclass_fields__", {})
    return {k: v for k, v in hooks.items() if k in known}


HOOKS = dict(contents=_contents, extract_content=_extract_content, catalog_items=_catalog_items,
             extracted_items=_extracted_items, maps=_maps, extract=_extract, existing_outputs=_existing_outputs)


SPEC = Spec(
    id="heat3d-wows",
    name="3DHeat WoWs",
    repo="Holdi601/3DHeat-Ext-WoWs",
    version=__version__,
    tools={"heat3d-wows-replay": "heat3d_ext_wows.cli:main"},
    default_tool="heat3d-wows-replay",
    description="World of Warships replays and maps for the 3DHeat viewer",
    module="heat3d_ext_wows.standalone_spec",
    games=[GameSpec(key="wows", label="World of Warships", find=_find, subdir="wows", build=_build,
                    # 0.8.0: ship unit files v3; a pack (or catalogue) of an older version is outdated.
                    # 0.15.0: maps with trees in their own shape and placed models in their pictures
                    output_version="0.15.0",
                    platforms=("windows-x64", "linux-x64", "macos-arm64"), **_hooks(**HOOKS))],
    tasks=[
        Task("replays", "Convert replays",
             [Input("src", "Folder with .wowsreplay replays", "folder", default=_replays),
              Input("out", "Where the matches go", "folder",
                    default=lambda levels: str(paths.data_dir() / "matches" / "wows"))],
             lambda v, levels: ["heat3d-wows-replay", v["src"], "-o", v["out"]],
             help="each battle becomes a table and match document the viewer opens"),
        Task("catalog", "Ship catalogue from the install",
             [Input("out", "Catalogue file", "text", default=lambda levels: str(levels / "wows" / "catalog.json"))],
             lambda v, levels: _with_game(["heat3d-wows-replay", "catalog", "-o", v["out"]]),
             help="every ship, shell, torpedo, consumable and upgrade with names and numbers, from your install"),
        Task("maps", "Maps from the install",
             [Input("maps", "Maps (space names, or all)", "text", default="all",
                    hint="e.g. 44_Path_warrior 45_Zigzag; all = every map"),
              Input("out", "Levels folder for World of Warships", "folder",
                    default=lambda levels: str(levels / "wows"))],
             lambda v, levels: _with_game(["heat3d-wows-replay", "map", *(v["maps"].split() or ["all"]),
                                           "-o", v["out"]]),
             help="each map as a 3DHeat level: islands, sea floor, rocks and buildings; your replays find it by themselves"),
        Task("models", "Ship models from the install",
             [Input("out", "Model pack folder", "folder",
                    default=lambda levels: str(levels / "model-packs" / "wows"))],
             lambda v, levels: _with_game(["heat3d-wows-replay", "models", "-o", v["out"]]),
             help="each ship as the game draws it, with its armour plates, as a local model pack; it stays on your machine"),
    ],
    min_free_gb=2.0,
    replays=Replays("wows", (".wowsreplay",), lambda r, out: ["heat3d-wows-replay", str(r), "-o", str(out)], info=_replay_info),
    notice="Not affiliated with or endorsed by Wargaming.",
)

if __name__ == "__main__":
    from . import update
    from .app.entry import main

    raise SystemExit(main(SPEC, apply_source=update.apply))
