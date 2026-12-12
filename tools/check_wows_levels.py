"""
Checks extracted World of Warships levels against real replays and the game's minimaps (local data: needs the
install and converted replay tables). Pass/fail per map, exit code 1 on any failure.

    python tools/check_wows_levels.py <converted tables folder> [--levels <levels>/wows] [--game <folder>]

For every map folder under the tables folder (`<map>/<match>.parquet`, as `heat3d-wows-replay` writes them):

1. Ships on water: every ship position (afloat, y > -1) sampled on the terrain - at most 0.05 % may be on land
   (height > 0.5) at the level's transform.
2. The transform is the one that fits: shifted 30 units in x or z, or with z not mirrored, the same rows land on
   islands more often (each at least 0.5 % more, where the map has land near the tracks).
3. The level on disk carries the same frame: the `.glb`'s terrain vertices (glb z = -game z) agree with the
   install's terrain at their (x, -z): height off by a median under 0.05 and a 99th percentile under 0.3 units
   (the terrain is simplified), under 0.1 % of them on the other side of the shoreline.
4. The playable square (`bounds.playable` of the level's .json) is where the minimap is: the minimap's land
   (alpha) over that square matches the terrain's land (IoU >= 0.6; maps without land are skipped).
5. The plants stand on the islands: of every `plants:` node's trees (glb frame), at least 98 % above the sea
   (y > -0.5) and at least 95 % where the terrain is near the surface (height > -3 at their game x, -z).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import struct
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from heat3d_ext_wows import gamefiles, space  # noqa: E402

LAND = 0.5
MAX_ON_LAND = 0.0005
SHIFT = 30.0
MIN_GAIN = 0.005


def positions(folder: Path) -> tuple[np.ndarray, np.ndarray]:
    import pyarrow.parquet as pq

    xs, zs = [], []
    for f in sorted(folder.glob("*.parquet")):
        if f.name.endswith(".messages.parquet"):
            continue
        t = pq.read_table(f, columns=["event", "x", "y", "z"]).to_pydict()
        ev = np.asarray(t["event"])
        y = np.asarray(t["y"], np.float64)
        ok = (ev == "position") & (y > -1)
        xs.append(np.asarray(t["x"], np.float64)[ok])
        zs.append(np.asarray(t["z"], np.float64)[ok])
    return (np.concatenate(xs), np.concatenate(zs)) if xs else (np.zeros(0), np.zeros(0))


def glb_terrain(path: Path) -> np.ndarray:
    b = path.read_bytes()
    (n,) = struct.unpack_from("<I", b, 12)
    g = json.loads(b[20:20 + n])
    base = 20 + n + 8
    mesh = next(m for m in g["meshes"] if m["name"].startswith("ground:") and " " not in m["name"])
    a = g["accessors"][mesh["primitives"][0]["attributes"]["POSITION"]]
    v = g["bufferViews"][a["bufferView"]]
    return np.frombuffer(b, "<f4", a["count"] * 3, base + v["byteOffset"]).reshape(-1, 3)


def glb_plants(path: Path) -> np.ndarray:
    """Every plant's place (glb frame) from the `plants:` nodes' EXT_mesh_gpu_instancing TRANSLATION."""
    b = path.read_bytes()
    (n,) = struct.unpack_from("<I", b, 12)
    g = json.loads(b[20:20 + n])
    base = 20 + n + 8
    out = []
    for node in g.get("nodes", []):
        ext = (node.get("extensions") or {}).get("EXT_mesh_gpu_instancing")
        if not node.get("name", "").startswith("plants:") or not ext:
            continue
        a = g["accessors"][ext["attributes"]["TRANSLATION"]]
        v = g["bufferViews"][a["bufferView"]]
        out.append(np.frombuffer(b, "<f4", a["count"] * 3, base + v["byteOffset"] + a.get("byteOffset", 0))
                   .reshape(-1, 3))
    return np.concatenate(out) if out else np.zeros((0, 3), np.float32)


def check_map(name: str, tables: Path, levels: Path, pk: gamefiles.Packages) -> list[tuple[str, bool, str]]:
    out: list[tuple[str, bool, str]] = []
    settings = space.read_settings(pk.read(f"spaces/{name}/space.settings"))
    t = space.read_terrain(pk.read(f"spaces/{name}/terrain.bin"), settings.chunk)
    x, z = positions(tables / name)
    if len(x):
        rng = np.random.default_rng(0)
        if len(x) > 50_000:
            pick = rng.choice(len(x), 50_000, replace=False)
            x, z = x[pick], z[pick]
        on = lambda dx, dz, fz=1.0: float(np.mean(t.sample(x + dx, fz * z + dz) > LAND))  # noqa: E731
        base = on(0, 0)
        out.append(("ships on water", base <= MAX_ON_LAND, f"{len(x):,} positions, {base * 100:.3f} % on land"))
        others = {"x+30": on(SHIFT, 0), "x-30": on(-SHIFT, 0), "z+30": on(0, SHIFT), "z-30": on(0, -SHIFT),
                  "z not mirrored": on(0, 0, -1.0)}
        worse = {k: v for k, v in others.items() if v >= base + MIN_GAIN}
        near = float(np.mean(t.sample(x, z) > -6))  # tracks that pass close to land at all
        ok = len(worse) >= 4 or near < 0.01
        out.append(("transform fits best", ok, ", ".join(f"{k} {v * 100:.2f} %" for k, v in others.items())))
    else:
        out.append(("ships on water", True, "no tables for this map: skipped"))
    glb = levels / name / f"{name}.glb"
    doc_path = levels / name / f"{name}.json"
    if glb.is_file():
        v = glb_terrain(glb)
        h = t.sample(v[:, 0], -v[:, 2])
        d = np.abs(h - v[:, 1])
        med, p99 = float(np.median(d)), float(np.percentile(d, 99))
        shore = float(np.mean((v[:, 1] > 0) != (h > 0)))
        ok = med < 0.05 and p99 < 0.3 and shore < 0.001
        out.append(("level file in the same frame", ok, f"{len(v):,} terrain vertices: height off by median {med:.3f}, "
                    f"p99 {p99:.3f}; {shore * 100:.3f} % on the wrong side of the shore"))
        p = glb_plants(glb)
        if len(p):
            dry = float(np.mean(p[:, 1] > -0.5))
            shallow = float(np.mean(t.sample(p[:, 0], -p[:, 2]) > -3))
            out.append(("plants on the islands", dry >= 0.98 and shallow >= 0.95,
                        f"{len(p):,} plants: {dry * 100:.2f} % above the sea, {shallow * 100:.2f} % over land or shallows"))
        else:
            out.append(("plants on the islands", True, "no plants: skipped"))
    else:
        out.append(("level file in the same frame", True, "not extracted: skipped"))
    if doc_path.is_file() and f"spaces/{name}/minimap.png" in pk.files:
        from PIL import Image

        area = json.loads(doc_path.read_text(encoding="utf-8"))["bounds"]["playable"]
        a = np.asarray(Image.open(io.BytesIO(pk.read(f"spaces/{name}/minimap.png"))).convert("RGBA"))[..., 3] > 128
        n = a.shape[0]
        sx = area["x"][0] + (np.arange(n) + 0.5) / n * (area["x"][1] - area["x"][0])
        sz = area["z"][1] - (np.arange(n) + 0.5) / n * (area["z"][1] - area["z"][0])
        X, Z = np.meshgrid(sx, sz)
        land = t.sample(X, Z) > 0
        if land.sum() < 50:
            out.append(("minimap over the playable square", True, "no land: skipped"))
        else:
            iou = float((land & a).sum() / max(1, (land | a).sum()))
            out.append(("minimap over the playable square", iou >= 0.6, f"IoU {iou:.2f}"))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tables", help="converted replay tables: <map>/<match>.parquet")
    ap.add_argument("--levels", help="the World of Warships levels (default <HEAT3D_LEVELS>/wows)")
    ap.add_argument("--game", help="the World of Warships folder")
    ap.add_argument("--maps", nargs="*", help="only these maps (default: every map with tables)")
    a = ap.parse_args(argv)
    levels = Path(a.levels) if a.levels else Path(os.environ.get("HEAT3D_LEVELS", "levels")) / "wows"
    pk = gamefiles.Packages(gamefiles.find_install(a.game))
    tables = Path(a.tables)
    names = a.maps or sorted(p.name for p in tables.iterdir() if p.is_dir() and f"spaces/{p.name}/terrain.bin" in pk.files)
    failed = 0
    for name in names:
        for what, ok, note in check_map(name, tables, levels, pk):
            failed += not ok
            print(f"{'ok  ' if ok else 'FAIL'} {name:26s} {what}: {note}")
    print(f"{len(names)} maps, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
