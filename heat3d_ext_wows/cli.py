"""
heat3d-wows-replay <replays or folders> -o <out>
heat3d-wows-replay --again <converted battles or folders> -o <out>
heat3d-wows-replay catalog [-o catalog.json] [--game <folder>]
heat3d-wows-replay models [-o <folder>] [--game <folder>] [--only <name> ...] [--no-textures] [--no-permoflages]
heat3d-wows-replay maps [--json] [--game <folder>]
heat3d-wows-replay map <map ...|all> [-o <folder>] [--detail low|medium|high] [--force] [--no-plants]
                       [--game <folder>]

Each World of Warships replay into `<out>/<map>/<match>.parquet`,
`<match>.match.json` and the sidecar `<match>.messages.parquet` (everything
the two do not hold whole; see docs/converters.md of 3DHeat). A match already written is skipped unless `--force`.
Exit status: 0 when every replay was converted (or skipped), 1 when any
failed, 2 when no replay was found.
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import sys
from pathlib import Path

from . import __version__, gamefiles
from . import again, heat3d_check
from .match_name import find_in, held, ids, is_held, settle, stem_of
from .replay import COLUMNS, HINTS, read, read_file
from .sidecar import WHAT
from .table import write, write_sidecar

SUFFIX = ".wowsreplay"
#: The subcommands beside converting replays, with what each does (shown under `--help`; the docs' command
#: reference documents each one's own `--help`).
VERBS = {
    "catalog": "the ship catalogue from your install: ships, shells, torpedoes, consumables, upgrades",
    "models": "each ship's 3D model with its armour from your install, as a local model pack",
    "maps": "list the maps of your install",
    "map": "maps from your install as 3DHeat levels: islands in the game's colours, rocks, buildings, trees",
}


def find(inputs: list[str]) -> list[Path]:
    out: list[Path] = []
    for i in inputs:
        p = Path(i)
        if p.is_dir():
            out += sorted(q for q in p.rglob(f"*{SUFFIX}") if q.is_file())
        elif p.is_file():
            out.append(p)
    return out


def _levels(*parts: str) -> Path:
    """Under HEAT3D_LEVELS when it is set, else the current folder."""
    import os

    home = os.environ.get("HEAT3D_LEVELS")
    return Path(home, *parts) if home else Path(parts[-1])


def _install_verb(argv: list[str]) -> int:
    """`catalog` and `models`: the ship catalogue and the local model pack, from the installed game."""
    from . import gamefiles, shippack

    verb = argv[0]
    ap = argparse.ArgumentParser(prog=f"heat3d-wows-replay {verb}", description=(
        "every ship, shell, torpedo, consumable and upgrade with names and numbers (catalog.json)" if verb == "catalog" else
        "each ship as the game draws it (hull, turrets, every mount, the game's levels of detail, its base-colour "
        "textures) with its armour plates, as a local model pack for the viewer (model-pack.json + one .glb each)"))
    ap.add_argument("-o", "--out", help="where to write (default under $HEAT3D_LEVELS, else the current folder)")
    ap.add_argument("--game", help="the World of Warships folder (default: found in the Steam libraries and X:/Games)")
    if verb == "models":
        ap.add_argument("--only", nargs="+", help="just the ships whose parameter name contains these")
        ap.add_argument("--no-textures", action="store_true", help="shapes only: no materials, colours or images "
                        "(a smaller pack)")
        ap.add_argument("--no-permoflages", action="store_true", help="every ship in its base paint and base models "
                        "(no native permanent camouflage, no material variants)")
    args = ap.parse_args(argv[1:])
    try:
        game = gamefiles.find_install(args.game)
    except FileNotFoundError as e:
        print(f"heat3d-wows-replay: {e}", file=sys.stderr)
        return 2
    source = f"heat3d-wows-replay {__version__}"
    if verb == "catalog":
        out = Path(args.out) if args.out else _levels("wows", "catalog.json")
        c = shippack.write_catalog(game, out, source=source)
        n = {k: len(v) for k, v in shippack.item_ids(c).items()}
        print(f"{out}: {n.get('vehicle', 0)} ships, {n.get('weapon', 0)} shells, torpedoes and bombs, "
              f"{n.get('gadget', 0)} consumables, {n.get('equipment', 0)} upgrades (build {c['gameBuild']})")
        return 0
    out = Path(args.out) if args.out else _levels("model-packs", "wows")
    out.mkdir(parents=True, exist_ok=True)
    r = shippack.write_pack(game, out, source=source, only=args.only, say=lambda t: print(t, file=sys.stderr),
                            textures_on=not args.no_textures, permoflages=not args.no_permoflages)
    size = sum(f.stat().st_size for f in out.glob("*.glb"))
    print(f"{out}: {len(r['units'])} ships, {size / 1e6:.0f} MB; {len(r['missing'])} without a model in this install")
    return 0 if r["units"] else 1


def _map_verb(argv: list[str]) -> int:
    """`maps`: the install's maps; `map`: each one as a 3DHeat level (`maplevel`)."""
    from . import gamefiles, mapinstall, maplevel

    verb = argv[0]
    ap = argparse.ArgumentParser(prog=f"heat3d-wows-replay {verb}", description=(
        "the maps of the installed game (battle maps, operations, events)" if verb == "maps" else
        "each map as a 3DHeat level: terrain in the game's ground colours, the sea at height 0, rocks, buildings "
        "and trees; "
        "<out>/<map>/<map>.glb with <map>.json and the minimap"))
    if verb == "maps":
        ap.add_argument("--json", action="store_true", help="as JSON")
    else:
        ap.add_argument("maps", nargs="+", help="space names as replays name them (44_Path_warrior), or all")
        ap.add_argument("-o", "--out", help="the World of Warships levels folder (default <HEAT3D_LEVELS>/wows)")
        ap.add_argument("--detail", choices=sorted(maplevel.DETAIL), default="medium",
                        help="terrain triangles, the placed models' finest levels and ground image size (default medium)")
        ap.add_argument("--force", action="store_true", help="extract again what is already written")
        ap.add_argument("--no-plants", action="store_true",
                        help="leave the trees and bushes out (the ground still shows their colour)")
    ap.add_argument("--game", help="the World of Warships folder (default: found in the Steam libraries and X:/Games)")
    args = ap.parse_args(argv[1:])
    try:
        game = gamefiles.find_install(args.game)
    except FileNotFoundError as e:
        print(f"heat3d-wows-replay: {e}", file=sys.stderr)
        return 2
    inst = mapinstall.Install(game)
    maps = inst.maps()
    if verb == "maps":
        if args.json:
            print(json.dumps({"gameBuild": inst.build, "maps": [m.__dict__ for m in maps]}, indent=1))
        else:
            for m in maps:
                print(f"{m.name:28s} {m.kind:10s} {m.title}")
            print(f"{len(maps)} maps (build {inst.build})")
        return 0
    known = {m.name.lower(): m.name for m in maps}
    names = [m.name for m in maps] if [n.lower() for n in args.maps] == ["all"] else []
    for n in args.maps if not names else []:
        n = n.replace("spaces/", "")
        if n.lower() not in known:
            print(f"heat3d-wows-replay: no map {n} in this install (see `heat3d-wows-replay maps`)", file=sys.stderr)
            return 2
        names.append(known[n.lower()])
    out = Path(args.out) if args.out else _levels("wows")
    failed = 0
    for n in names:
        glb = out / n / f"{n}.glb"
        if glb.is_file() and not args.force:
            print(f"{n}: already written, {glb}")
            continue
        try:
            d = inst.extract(n, out, detail=args.detail, source=f"heat3d-wows-replay {__version__}",
                             plants=not args.no_plants, log=lambda t: print(t, file=sys.stderr))
            print(f"{n}: {d['trianglesTotal']:,} triangles, {d['glbBytes'] / 1e6:.1f} MB, {d['seconds']:.0f} s -> {glb}")
        except Exception as e:  # noqa: BLE001 - one map that fails does not stop the next
            failed += 1
            print(f"{n}: not extracted: {type(e).__name__}: {e}", file=sys.stderr)
    return 1 if failed else 0


def _catalog_ships() -> dict[str, dict]:
    """shipId -> ship from the ship catalogue (`catalog`), when one is under HEAT3D_LEVELS."""
    path = _levels("wows", "catalog.json")
    if not path.is_file():
        return {}
    try:
        items = json.loads(path.read_text(encoding="utf-8")).get("items", [])
    except (OSError, ValueError):
        return {}
    return {i["aliases"][-1]: i for i in items
            if i.get("kind") == "vehicle" and i.get("aliases") and i["aliases"][-1]}


def _tiers(players: list[dict], ships: dict[str, dict]) -> list[int]:
    """The tiers of a battle's ships as the game's parameters or the catalogue give them, for the match's name."""
    known = [p.get("tier") or (ships.get(str(p.get("shipId")), {}).get("numbers") or {}).get("tier") for p in players]
    return [int(t) for t in known if t]


def _game_for_replays(given: str | None) -> Path | None:
    """The install the replays are read with (its entity definitions and parameters), or None without one."""
    try:
        return gamefiles.find_install(given)
    except (FileNotFoundError, OSError):
        if given:
            raise
        return None


def _game_data(replay: Path | dict, game: Path | None):
    """
    The game's entity definitions for the build `replay` (a file, or its header) was recorded with (from the install, or kept from an
    earlier run under HEAT3D_LEVELS/wows/entitydefs, so older replays still read after the game updated), and the
    game's parameters. Either is None where there is none.
    """
    from . import bigworld, entitydefs, params

    try:
        blocks = [replay] if isinstance(replay, dict) else bigworld.read_blocks(Path(replay).read_bytes())[0]
        build = entitydefs.build_of(blocks[0] if blocks and isinstance(blocks[0], dict) else {})
    except (OSError, ValueError, struct.error):
        return None, None
    cache = _levels("wows", "entitydefs") if os.environ.get("HEAT3D_LEVELS") else None
    defs = entitydefs.for_build(build, game, cache)
    return defs, params.from_install(game) if game is not None and defs is not None else None


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ("catalog", "models"):
        return _install_verb(argv)
    if argv and argv[0] in ("maps", "map"):
        return _map_verb(argv)
    # A newer release is offered, and installed only if the user says yes (notified only when nobody can be asked).
    try:
        from . import update

        update.startup("heat3d_ext_wows")
    except Exception:  # an update check never stops a conversion
        pass
    ap = argparse.ArgumentParser(
        prog="heat3d-wows-replay", description="World of Warships replays into 3DHeat tables",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="other commands (heat3d-wows-replay <command> --help for each):\n"
               + "\n".join(f"  {k:9s} {v}" for k, v in VERBS.items()))
    ap.add_argument("replays", nargs="+", help=f"{SUFFIX} files, or folders searched for them")
    ap.add_argument("-o", "--out", required=True, help="folder to write into (a folder per map inside)")
    ap.add_argument("--force", action="store_true", help="convert again what is already written")
    ap.add_argument("--again", action="store_true", help="the inputs are battles converted before (.3dheat, or "
                    ".match.json with .messages.parquet beside it): convert them once more from the packets they kept, "
                    "without the replay file")
    ap.add_argument("--ship-names", metavar="JSON", help="a JSON object of shipId -> ship name; replays carry only "
                    "the number for every ship but the recording player's (default: the ship catalogue, `catalog`, "
                    "when it is under HEAT3D_LEVELS)")
    ap.add_argument("--game", help="the World of Warships folder, for turrets, hits by kind, fires, floods and "
                    "modules (default: found in the Steam libraries and X:/Games; without it those are left out)")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = ap.parse_args(argv)
    files = again.find(args.replays) if args.again else find(args.replays)
    if not files:
        print(f"no {'converted battles' if args.again else f'{SUFFIX} files'} in {', '.join(args.replays)}", file=sys.stderr)
        return 2
    ships = _catalog_ships()
    names = json.loads(Path(args.ship_names).read_text(encoding="utf-8")) if args.ship_names else {k: i["id"] for k, i in ships.items()}
    have = held(args.out, "wows")
    game = _game_for_replays(args.game)
    failed = 0
    for f in files:
        try:
            rep = again.replay(*again.load(f)) if args.again else None
            defs, prm = _game_data(rep.header if rep is not None else f, game)
            known = {str(k): str(v) for k, v in (names or {}).items()}
            if rep is not None:
                m = read(rep, name=stem_of(f.name), ship_names=known, defs=defs, params=prm)
                m.summary["rebuilt"] = True
            else:
                m = read_file(f, ship_names=known, defs=defs, params=prm)
            if not args.force and is_held("wows", m.name, have):
                print(f"{f.name}: already written, {next(iter(find_in(args.out, 'wows', m.name)), args.out)}")
                continue
            data, _doc = write(args.out, m.map, m.name, m.rows, COLUMNS, HINTS, m.summary)
            if m.messages is not None:
                write_sidecar(args.out, m.map, m.name, WHAT, m.messages)
            if m.objectives is not None:
                write_sidecar(args.out, m.map, m.name, "objectives", m.objectives)
            if m.influences is not None:
                write_sidecar(args.out, m.map, m.name, "influences", m.influences)
            data = settle(data, args.out, "wows", meta={"tiers": _tiers(m.summary["players"], ships)})[0]
            have |= ids("wows", data.name)
            s = m.summary
            print(f"{f.name}: {s['positions']} positions of {len(s['players'])} ships at {s['hz']} Hz (own {s['ownHz']} Hz), "
                  f"{len(s['kills'])} sunk, {s['map']} ({s['clientVersion']}) -> {data}")
            heat3d_check.report(data)
        except Exception as e:  # noqa: BLE001 - one bad replay does not stop the next
            failed += 1
            print(f"{f.name}: not converted: {e}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
