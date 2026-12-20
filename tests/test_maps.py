"""Maps as 3DHeat levels (space.py, maplevel.py, mapinstall.py) on synthetic files: no game install needed."""

from __future__ import annotations

import json
import struct

import numpy as np
import pytest

from heat3d_ext_wows import mapinstall, maplevel, space


# ------------------------------------------------------------------ synthetic game files


def encode_runs(values: np.ndarray) -> bytes:
    """The terrain's run-length code: a value standing twice in a row is followed by a u32 count (>= 2)."""
    vals = np.asarray(values, np.float32).ravel()
    out: list[bytes] = []
    i = 0
    while i < len(vals):
        j = i
        while j + 1 < len(vals) and vals[j + 1] == vals[i]:
            j += 1
        n = j - i + 1
        if n >= 2:
            out.append(struct.pack("<ffI", vals[i], vals[i], n))
        else:
            out.append(struct.pack("<f", vals[i]))
        i = j + 1
    return b"".join(out)


def terrain_bin(grid: np.ndarray, chunks: int, per: int) -> bytes:
    """A terrain.bin of a (chunks*per)^2 sample grid (rows south to north)."""
    n = chunks * per
    assert grid.shape == (n, n)
    blocks = grid.reshape(chunks, per, chunks, per)
    pairs = np.stack([blocks.min(axis=(1, 3)).ravel(), blocks.max(axis=(1, 3)).ravel()], 1).astype(np.float32)
    head = struct.pack("<4s2I2H", b"trb\0", n, n, chunks, per)
    return head + struct.pack("<2f", grid.min(), grid.max()) + pairs.tobytes() + encode_runs(grid)


def chunked_grid(visible: np.ndarray, chunks: int, per: int) -> np.ndarray:
    """The stored grid for a visible grid of chunks*(per-3)+1 samples: each chunk a border sample, its own
    samples, then the next chunk's first samples again (the layout the game writes)."""
    own = per - 3
    n = chunks * per
    out = np.zeros((n, n), np.float32)
    src = np.zeros(n, np.int64)
    for k in range(chunks):
        for i in range(per):
            src[k * per + i] = np.clip(k * own + i - 1, 0, chunks * own)
    out[:] = visible[np.ix_(src, src)]
    return out


def island(chunks: int = 2, per: int = 7, sea: float = -20.0) -> tuple[np.ndarray, np.ndarray]:
    own = per - 3
    m = chunks * own + 1
    vis = np.full((m, m), sea, np.float32)
    vis[3:6, 2:5] = 4.0  # an island south-west of the middle (rows run north)
    vis[4, 3] = 9.5
    return vis, chunked_grid(vis, chunks, per)


SETTINGS_ATTR = b'<space.settings>\r\n\t<bounds\r\n\t\tminX="-1"\r\n\t\tmaxX="0"\r\n\t\tminY="-1"\r\n\t\tmaxY="0" />\r\n</space.settings>'
SETTINGS_ELEM = b"<space.settings>\r\n\t<bounds>\r\n\t\t<minX>\t-8\t</minX>\r\n\t\t<maxX>\t7\t</maxX>\r\n\t\t<minY>\t-8\t</minY>\r\n\t\t<maxY>\t7\t</maxY>\r\n\t</bounds>\r\n</space.settings>"


def space_bin(placed: list[tuple[np.ndarray, int]]) -> bytes:
    head = struct.pack("<6I", len(placed), 0, 0, 0, 1, 0) + struct.pack("<2Q", 0, 0x60)
    head += b"\0" * (0x60 - len(head))
    recs = b"".join(np.asarray(m, "<f4").tobytes() + struct.pack("<Q", pid) + b"\0" * (space.INSTANCE_SIZE - 72)
                    for m, pid in placed)
    return head + recs


def forest_bin(trees: np.ndarray) -> bytes:
    at = 0x40
    head = struct.pack("<IIQQQ", 1, 0, 0, at - 16, len(trees))
    head += b"\0" * (at - len(head))
    rec = np.zeros((len(trees), 4), "<f4")
    rec[:, :3] = trees
    return head + rec.tobytes()


def translate(x: float, y: float, z: float, scale: float = 1.0) -> np.ndarray:
    m = np.eye(4) * scale
    m[3] = [x, y, z, 1]
    return m


class FakeGeometry:
    """One render set: a unit box's top face (two triangles) at the model's origin."""

    def __init__(self):
        self.imaps = {7: (0, 0, 6)}
        self.pos = np.array([[-1, 1, -1], [1, 1, -1], [1, 1, 1], [-1, 1, 1]], np.float64)
        self.idx = np.array([[0, 2, 1], [0, 3, 2]], np.int64)

    def has(self, v, i):
        return v == 7 and i == 7

    def mesh(self, v, i):
        return self.pos, self.idx, None


class FakeSet:
    def __init__(self, mfm):
        self.vertices = self.indices = 7
        self.nodes: list[str] = []
        self.mfm = mfm


class FakeVisual:
    def __init__(self, mfm):
        self.render_sets = {"a": FakeSet(mfm)}
        self.lods = [(50.0, ["a"])]

    def node(self, _name):
        return None


def read_glb(path):
    b = path.read_bytes()
    assert b[:4] == b"glTF"
    (n,) = struct.unpack_from("<I", b, 12)
    g = json.loads(b[20:20 + n])
    base = 20 + n + 8

    def acc(i):
        a = g["accessors"][i]
        v = g["bufferViews"][a["bufferView"]]
        dt = {5126: "<f4", 5125: "<u4", 5123: "<u2", 5122: "<i2", 5121: "u1"}[a["componentType"]]
        k = {"VEC4": 4, "VEC3": 3, "VEC2": 2, "SCALAR": 1}[a["type"]]
        return np.frombuffer(b, dt, a["count"] * k, base + v["byteOffset"]).reshape(a["count"], k)

    return g, acc


# ------------------------------------------------------------------ readers


def test_runs_decode_both_ways():
    vals = np.array([1.5, 2, 2, 2, 2, -20, -20, 3, 0, 0], np.float32)
    words = np.frombuffer(encode_runs(vals), "<u4")
    assert np.array_equal(space.decode_runs(words), vals)
    # a count with no value before it, or below 2, is not a terrain
    with pytest.raises(ValueError):
        space.decode_runs(np.array([5, 0x3F800000], "<u4"))
    bad = np.frombuffer(struct.pack("<ffI", 2.0, 2.0, 1), "<u4")
    with pytest.raises(ValueError):
        space.decode_runs(bad)


def test_terrain_layout_border_and_shared_samples():
    vis, stored = island()
    t = space.read_terrain(terrain_bin(stored, 2, 7))
    assert t.heights.shape == vis.shape
    assert np.array_equal(t.heights, vis)
    assert t.chunks == 2 and t.cell == pytest.approx(100 / 4)
    # centred on the origin: 2 chunks = -100 .. 100
    assert t.x0 == -100 and t.z0 == -100 and t.size == pytest.approx(200)
    # row 0 is the south edge: the island's top (row 4, column 3) at x = -100 + 3*25, z = -100 + 4*25
    assert t.sample(np.array([-25.0]), np.array([0.0]))[0] == pytest.approx(9.5)
    assert t.sample(np.array([-25.0]), np.array([-1e9]))[0] == pytest.approx(-20)  # outside: the edge


def test_terrain_refuses_wrong_files():
    _vis, stored = island()
    good = terrain_bin(stored, 2, 7)
    with pytest.raises(ValueError):
        space.read_terrain(b"xxxx" + good[4:])
    # a chunk's lowest/highest that do not match its samples: a misread layout
    broken = bytearray(good)
    struct.pack_into("<f", broken, 16 + 8, 123.0)
    with pytest.raises(ValueError):
        space.read_terrain(bytes(broken))
    with pytest.raises(ValueError):  # samples missing
        space.read_terrain(good[:-8])


def test_settings_both_spellings():
    a = space.read_settings(SETTINGS_ATTR)
    assert (a.bounds.min_x, a.bounds.max_x, a.bounds.min_z, a.bounds.max_z) == (-1, 0, -1, 0)
    e = space.read_settings(SETTINGS_ELEM)
    assert (e.bounds.min_x, e.bounds.max_x, e.bounds.min_z, e.bounds.max_z) == (-8, 7, -8, 7)
    assert e.chunk == 100.0 and e.bounds.chunks == 16
    assert space.read_settings(b"<space.settings/>").bounds is None


def test_instances_and_trees():
    data = space_bin([(translate(10, 2, 30), 0xABCDEF0123), (translate(-5, 0, -7, 2.0), 62)])
    got = space.read_instances(data)
    assert [p.id for p in got] == [0xABCDEF0123, 62]
    assert got[0].matrix[3, :3].tolist() == [10, 2, 30]
    assert got[1].matrix[0, 0] == 2.0
    trees = maplevel.read_trees(forest_bin(np.array([[1, 2, 3], [4, 5, 6]], np.float32)))
    assert trees.tolist() == [[1, 2, 3], [4, 5, 6]]
    assert len(maplevel.read_trees(b"")) == 0


def test_play_area_is_bounds_less_two_chunks():
    t = space.Terrain(np.zeros((3, 3), np.float32), -1000, -1000, 1000, 20, 0, 0)
    area = maplevel.play_area("m", space.Bounds(-10, 9, -9, 8), t)
    assert area == {"x": [-800.0, 800.0], "z": [-700.0, 700.0]}
    assert maplevel.play_area("m", None, t) == {"x": [-1000.0, 1000.0], "z": [-1000.0, 1000.0]}


def test_rules_and_kinds():
    assert maplevel.skip_reason("content/location/nature/underwater/LNU1/LNU1.model") == "under water"
    assert maplevel.skip_reason("content/location/animals/birds/B/B.model") == "animal"
    assert maplevel.skip_reason("content/location/nature/tile/LNT1/LNT1.model") is None
    assert maplevel.group_of("content/location/nature/tile/LNT1/LNT1.model") == "rocks"
    assert maplevel.group_of("content/location/building/city/X/X.model") == "buildings"
    assert [mapinstall.kind_of(n) for n in ("44_Path_warrior", "00_CO_ocean", "s06_Atoll", "e15_Bermuda", "r01_x")] == [
        "battle", "training", "operation", "event", "event"]
    assert space.NOT_MAPS.match("Dock_Rio") and space.NOT_MAPS.match("dock_NY") and not space.NOT_MAPS.match("05_Ring")


# ------------------------------------------------------------------ the level


def test_level_glb_frame_parts_and_document(tmp_path):
    vis, stored = island()
    trees = np.array([[-25, 5, 0], [-30, 4, 2], [50, -3, 50]], np.float32)  # the last is under water
    files = maplevel.MapFiles("99_test", SETTINGS_ATTR, terrain_bin(stored, 2, 7),
                              space_bin([(translate(-25, 9.5, 0), 1), (translate(40, -10, 60), 2),
                                         (translate(10, 0, 30), 3), (translate(0, 0, 0), 999), (translate(500, 0, 0), 3),
                                         (translate(0, 400, 0), 3), (translate(90, 0, 0, 150.0), 3)]),
                              forest_bin(trees), b"\x89PNG fake", "Test Sea", "123")
    srcs = {1: maplevel.Source("content/location/nature/tile/LNT9/LNT9.model", FakeVisual("rock.mfm"), FakeGeometry()),
            2: maplevel.Source("content/location/nature/underwater/U/U.model", FakeVisual("u.mfm"), FakeGeometry()),
            3: maplevel.Source("content/location/building/city/C/C.model", FakeVisual("house.mfm"), FakeGeometry())}
    colours = {"rock.mfm": (100, 90, 80), "house.mfm": (200, 10, 10)}
    doc = maplevel.build(files, tmp_path, detail="high", sources=srcs.get, colour=lambda m: colours.get(m, (1, 2, 3)))
    folder = tmp_path / "99_test"
    assert (folder / "99_test.json").is_file() and (folder / "99_test_minimap.png").read_bytes() == b"\x89PNG fake"
    assert json.loads((folder / "99_test.json").read_text(encoding="utf-8")) == doc
    assert doc["format"] == "heat3d-wows-level" and doc["gameBuild"] == "123" and doc["title"] == "Test Sea"
    assert doc["parts"]["rocks"]["models"] == 1 and doc["parts"]["buildings"]["models"] == 1
    assert doc["parts"]["leftOut"] == {"outside the map": 3, "under water": 1} and doc["parts"]["unresolved"] == 1
    assert doc["parts"]["groundColour"]["trees"] == 2
    assert doc["bounds"]["playable"] == doc["bounds"]["space"] == {"x": [-100.0, 100.0], "z": [-100.0, 100.0]}

    g, acc = read_glb(folder / "99_test.glb")
    names = [n["name"] for n in g["nodes"]]
    # the ground and the sea as meshes, every placed model an instanced kind of its own (`mapprops`)
    assert names == ["ground:99_test", "water:99_test", "props:99_test C", "props:99_test LNT9"]
    assert doc["parts"]["placed models"]["byFamily"] == {"building": 1, "rock": 1}
    assert g["asset"]["extras"]["gameBuild"] == "123" and g["asset"]["extras"]["level"] == "99_test"
    mesh = {m["name"]: m["primitives"][0] for m in g["meshes"]}

    # the terrain: glb z = -game z, heights kept; its peak at game (-25, 0) -> glb (-25, 9.5, 0)
    tv = acc(mesh["ground:99_test"]["attributes"]["POSITION"])
    top = tv[np.argmax(tv[:, 1])]
    assert top.tolist() == pytest.approx([-25, 9.5, 0])
    # a game point north of the middle (z = +50, row 6) lies at glb z = -50
    north = tv[(np.abs(tv[:, 0] - 0) < 1e-3) & (np.abs(tv[:, 2] + 50) < 1e-3)]
    assert len(north) == 1 and north[0, 1] == pytest.approx(vis[6, 4])
    # faces wound counter-clockwise from above: normals point up
    f = acc(mesh["ground:99_test"]["indices"]).reshape(-1, 3)
    n = np.cross(tv[f[:, 1]] - tv[f[:, 0]], tv[f[:, 2]] - tv[f[:, 0]])
    assert (n[:, 1] > 0).all()
    # texture: u east, v south (north at the image's top)
    uv = acc(mesh["ground:99_test"]["attributes"]["TEXCOORD_0"])
    nw = np.argmin(tv[:, 0] + tv[:, 2])  # west and north = small x, small glb z
    assert uv[nw].tolist() == pytest.approx([0, 0])

    # the house placed at game (10, 0, 30): its shape the top face (+-1, 1, +-1) in its material's colour, placed
    # at glb (10, 0, -30); its exact rows say the same
    house = next(n for n in g["nodes"] if n["name"] == "props:99_test C")
    at = house["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]
    assert acc(at["TRANSLATION"]).tolist() == [[10, 0, -30]]
    assert np.allclose(acc(at["SCALE"]), 1) and np.allclose(acc(at["ROTATION"]), [0, 0, 0, 1])
    rows = np.concatenate([acc(at[f"_ROW{k}"]) for k in range(3)])
    assert np.allclose(rows, [[1, 0, 0, 10], [0, 1, 0, 0], [0, 0, 1, -30]])
    prim = g["meshes"][house["mesh"]]["primitives"][0]
    hv = acc(prim["attributes"]["POSITION"])
    assert hv[:, 0].min() == pytest.approx(-1) and hv[:, 0].max() == pytest.approx(1) and np.allclose(hv[:, 1], 1)
    assert acc(prim["attributes"]["COLOR_0"])[0].tolist() == [200, 10, 10]
    hf = acc(prim["indices"]).reshape(-1, 3)
    hn = np.cross(hv[hf[:, 1]] - hv[hf[:, 0]], hv[hf[:, 2]] - hv[hf[:, 0]])
    assert (hn[:, 1] > 0).all()  # the face that pointed up in the model still points up after the mirror

    # the sea: flat at 0 over the whole terrain
    wv = acc(mesh["water:99_test"]["attributes"]["POSITION"])
    assert (wv[:, 1] == 0).all() and wv[:, 0].min() == -100 and wv[:, 2].max() == 100


def test_ground_colour_sea_land_and_trees():
    vis, stored = island(chunks=4, per=7)
    t = space.read_terrain(terrain_bin(stored, 4, 7))
    plain = maplevel.ground_colour(t, 64)
    assert plain.shape == (64, 64, 3)
    # deep sea is darker and bluer than the island
    sea = plain[2, 60].astype(int)
    land_px = np.argwhere(t.sample(*np.meshgrid(t.x0 + (np.arange(64) + 0.5) / 64 * t.size,
                                                  t.z0 + t.size - (np.arange(64) + 0.5) / 64 * t.size)) > 3)
    assert len(land_px)
    land = plain[tuple(land_px[0])].astype(int)
    assert sea[2] > sea[0] and land.sum() > sea.sum()
    # trees on the island make it greener there, nowhere else
    y, x = land_px[0]
    gx = t.x0 + (x + 0.5) / 64 * t.size
    gz = t.z0 + t.size - (y + 0.5) / 64 * t.size
    trees = np.repeat(np.array([[gx, 5, gz]], np.float32), 40, 0)
    wooded = maplevel.ground_colour(t, 64, trees)
    a, b = plain[y, x].astype(int), wooded[y, x].astype(int)
    assert b[1] - b[0] > a[1] - a[0]
    assert np.array_equal(plain[2, 60], wooded[2, 60])


def test_terrain_mesh_keeps_its_budget():
    vis, stored = island(chunks=4, per=19)
    t = space.read_terrain(terrain_bin(stored, 4, 19))
    v, f = maplevel.terrain_grid(t, 1)
    assert len(v) == vis.size and len(f) == 2 * (vis.shape[0] - 1) ** 2
    v2, f2 = maplevel.terrain_mesh(t, 1, 400)
    assert len(f2) <= 400
    # simplifying keeps the island's top and the map's corners
    assert v2[:, 1].max() == pytest.approx(9.5)
    assert v2[:, 0].min() == pytest.approx(t.x0) and v2[:, 2].max() == pytest.approx(-t.z0)


# ------------------------------------------------------------------ the install side (a synthetic package index)


def write_install(game, files: dict[str, bytes], package: str = "spaces_test_0001.pkg", build: str = "123"):
    """A tiny install: `bin/<build>/idx/a.idx` (the reader's ISFP layout) listing `files`, stored raw in one
    package under `res_packages`."""
    (game / "res_packages").mkdir(parents=True, exist_ok=True)
    blob, at = b"", {}
    for path, data in files.items():
        at[path] = (len(blob), len(data))
        blob += data
    (game / "res_packages" / package).write_bytes(blob)
    # nodes: every folder and file of the paths, ids from 1; a root's parent is an id no node has
    ids: dict[str, int] = {}
    nodes = []
    for path in files:
        parts = path.split("/")
        for k in range(1, len(parts) + 1):
            key = "/".join(parts[:k])
            if key not in ids:
                ids[key] = len(ids) + 1
                nodes.append((parts[k - 1], ids["/".join(parts[:k - 1])] if k > 1 else 999_999, ids[key]))
    n_nodes, n_files = len(nodes), len(files)
    node_at = 48
    names_at = node_at + 32 * n_nodes
    names = b""
    node_recs = b""
    for i, (name, parent, nid) in enumerate(nodes):
        raw = name.encode() + b"\0"
        node_recs += struct.pack("<4Q", len(raw), names_at + len(names) - (node_at + 32 * i), nid, parent)
        names += raw
    data_at = names_at + len(names)
    data_at += (-data_at) % 8
    file_recs = b"".join(struct.pack("<QQQIIIIQ", ids[p], 7, at[p][0], 0, 0, at[p][1], 0, at[p][1]) for p in files)
    pkg_at = data_at + 48 * n_files
    pkg_name = package.encode() + b"\0"
    pkg_rec = struct.pack("<3Q", len(pkg_name), 24, 7) + pkg_name
    body = bytearray(16 + pkg_at + len(pkg_rec))
    body[:4] = b"ISFP"
    struct.pack_into("<3I", body, 16, n_nodes, n_files, 1)
    struct.pack_into("<3Q", body, 32, node_at, data_at, pkg_at)
    body[16 + node_at:16 + node_at + len(node_recs)] = node_recs
    body[16 + names_at:16 + names_at + len(names)] = names
    body[16 + data_at:16 + data_at + len(file_recs)] = file_recs
    body[16 + pkg_at:] = pkg_rec
    (game / "bin" / build / "idx").mkdir(parents=True, exist_ok=True)
    (game / "bin" / build / "idx" / "a.idx").write_bytes(bytes(body))
    return game


def test_install_lists_maps_and_the_app_extracts_one(tmp_path, monkeypatch):
    from heat3d_ext_wows import gamefiles, standalone_spec

    _vis, stored = island()
    terrain = terrain_bin(stored, 2, 7)
    game = write_install(tmp_path / "game", {
        "spaces/12_Test_sea/space.settings": SETTINGS_ELEM,
        "spaces/12_Test_sea/terrain.bin": terrain,
        "spaces/Dock_Test/space.settings": SETTINGS_ELEM,
        "spaces/Dock_Test/terrain.bin": terrain,
        "spaces/s03_Op/space.settings": SETTINGS_ATTR,
        "spaces/s03_Op/terrain.bin": terrain,
        "spaces/77_No_terrain/space.settings": SETTINGS_ATTR,
    })
    pk = gamefiles.Packages(game)
    assert pk.read("spaces/12_Test_sea/terrain.bin") == terrain
    maps = mapinstall.list_maps(pk, {"IDS_SPACES/12_TEST_SEA": "Test Sea"})
    assert [(m.name, m.title, m.kind) for m in maps] == [("12_Test_sea", "Test Sea", "battle"), ("s03_Op", "s03_Op", "operation")]
    got = standalone_spec._maps(game)
    assert [m.id for m in got] == ["12_Test_sea", "s03_Op"]
    assert got[0].sources == [game / "res_packages" / "spaces_test_0001.pkg"] and got[0].kind == "map"

    class FakeInstall:
        def __init__(self, g):
            self.pk = gamefiles.Packages(g)

        def extract(self, name, out, *, source, log, detail="medium"):
            f = maplevel.MapFiles(name, self.pk.read(f"spaces/{name}/space.settings"),
                                  self.pk.read(f"spaces/{name}/terrain.bin"), game_build="123")
            return maplevel.build(f, out, detail="high", source=source, log=log)

    monkeypatch.setattr(mapinstall, "Install", FakeInstall)
    standalone_spec._INSTALL.clear()
    out = tmp_path / "levels" / "wows"
    written = standalone_spec._extract(game, got[0], out, lambda t: None)
    assert written == [out / "12_Test_sea" / "12_Test_sea.glb", out / "12_Test_sea" / "12_Test_sea.json"]
    assert standalone_spec._existing_outputs(out, got[0]) == written
    g, _acc = read_glb(written[0])
    assert g["asset"]["extras"]["source"].startswith("heat3d-wows-replay ")
