"""Island colours (mapcolour.py) and plants (mapplants.py) of the map levels, on synthetic files: no install."""

from __future__ import annotations

import math
import struct

import numpy as np
import pytest

from heat3d_ext_wows import mapcolour, mapplants, maplevel, space

from test_maps import FakeVisual, SETTINGS_ATTR, island, read_glb, space_bin, terrain_bin, translate


# ------------------------------------------------------------------ synthetic files


def dds_array(layers: list[np.ndarray]) -> bytes:
    """An uncompressed (R8G8B8A8, DXGI 28) DDS texture array, one mip level, DX10 header."""
    h, w = layers[0].shape[:2]
    head = bytearray(148)
    head[:4] = b"DDS "
    struct.pack_into("<I", head, 4, 124)
    struct.pack_into("<IIII", head, 8, 0x1007, h, w, w * 4)
    struct.pack_into("<I", head, 28, 1)
    struct.pack_into("<I", head, 76, 32)
    struct.pack_into("<I", head, 80, 4)
    head[84:88] = b"DX10"
    struct.pack_into("<I", head, 108, 0x1000)
    struct.pack_into("<5I", head, 128, 28, 3, 0, len(layers), 0)
    return bytes(head) + b"".join(np.ascontiguousarray(x, np.uint8).tobytes() for x in layers)


def forest_bin(kinds: list[tuple[str, np.ndarray, np.ndarray, np.ndarray]]) -> bytes:
    """forest.bin with its kind table: (path, xyz (n, 3), size (n,), turn (n,)) per kind."""
    nk = len(kinds)
    names_at = 0x20 + 8 * nk
    pairs, blob = b"", b""
    text_at = names_at + 16 * nk
    for k, (path, *_r) in enumerate(kinds):
        raw = path.encode() + b"\0"
        pairs += struct.pack("<QQ", len(raw), text_at + len(blob) - (names_at + 16 * k))
        blob += raw
    trees_at = text_at + len(blob)
    trees_at += (-trees_at) % 16
    count = sum(len(x[1]) for x in kinds)
    head = struct.pack("<IIQQQ", nk, 0, names_at, trees_at - 16, count)
    table, first = b"", 0
    recs = []
    for _p, xyz, size, turn in kinds:
        table += struct.pack("<II", first, len(xyz))
        first += len(xyz)
        r = np.zeros((len(xyz), 4), "<u4")
        r[:, :3] = np.asarray(xyz, "<f4").view("<u4")
        lo = np.asarray(size, np.float16).view(np.uint16).astype(np.uint32)
        hi = np.asarray(turn, np.float16).view(np.uint16).astype(np.uint32)
        r[:, 3] = (hi << 16) | lo
        recs.append(r.tobytes())
    data = head + table + pairs + blob
    data += b"\0" * (trees_at - len(data))
    return data + b"".join(recs)


def stsdk(lo, hi) -> bytes:
    data = bytearray(b"SpeedTreeSDK___)" + b"\0" * 300)
    struct.pack_into("<6f", data, mapplants.BBOX_AT, *lo, *hi)
    return bytes(data)


# ------------------------------------------------------------------ colours


def test_array_layers_reads_every_layer():
    a = np.zeros((4, 4, 4), np.uint8)
    a[...] = (200, 10, 10, 255)
    b = np.zeros((4, 4, 4), np.uint8)
    b[...] = (10, 200, 10, 255)
    got = mapcolour.array_layers(dds_array([a, b]), 64)
    assert len(got) == 2 and got[0][0, 0].tolist() == [200, 10, 10, 255] and got[1][2, 3].tolist() == [10, 200, 10, 255]
    assert mapcolour.array_layers(b"nope") == []


def test_weather_from_ubersettings():
    text = (b"<space.ubersettings><Root><Weather><settings><falloutAH><value>\tsystem/maps/weather/snow.dds\t</value>"
            b"</falloutAH><falloutIntensity><value>\t0.3500\t</value></falloutIntensity></settings></Weather>"
            b"<Weather user_name=\"Night\"><settings><falloutIntensity><value>0.9</value></falloutIntensity>"
            b"</settings></Weather></Root></space.ubersettings>")
    assert mapcolour.read_weather(text) == (pytest.approx(0.35), "system/maps/weather/snow.dds")
    assert mapcolour.read_weather(None) == (0.0, "")


def plain(rgb, side=4):
    img = np.zeros((side, side, 4), np.uint8)
    img[...] = (*rgb, 255)
    return img


def test_tile_look_mixes_layers_overlay_and_snow():
    layers = [plain((250, 250, 250)), plain((100, 100, 100)), plain((0, 120, 0)), plain((0, 0, 0))]
    blend = np.zeros((2, 2, 4), np.uint8)
    blend[0, 0] = (255, 0, 0, 0)  # all snow
    blend[0, 1] = (0, 0, 0, 0)  # no layer: the colour map alone
    blend[1, 0] = (0, 128, 128, 0)  # half rock, half moss
    overlay = np.zeros((2, 2, 4), np.uint8)
    overlay[...] = (40, 160, 40, 255)
    uv = np.array([[0.25, 0.25], [0.75, 0.25], [0.25, 0.75]], np.float32)
    look = mapcolour.TileLook(layers, blend, mapcolour.Weather(0.0), overlay, [0.0, 0.5, 0.0, 0.0])
    c = look.colour(uv).astype(int)
    assert c[0].tolist() == [250, 250, 250]
    assert c[1].tolist() == [40, 160, 40]
    # rock takes half the colour map: (100 + 40) / 2 = 70 ...; moss stays itself
    assert c[2].tolist() == pytest.approx([(70 * 128 + 0 * 128) / 255, (130 * 128 + 120 * 128) / 255,
                                          (70 * 128) / 255], abs=1.5)
    # without a colour map the weights share the colour; no weights: the layers' mean
    bare = mapcolour.TileLook(layers, blend, mapcolour.Weather(0.0))
    assert bare.colour(uv[1:2])[0].tolist() == [87, 117, 87]
    # weather snow covers flat ground, not cliffs
    snowy = mapcolour.TileLook(layers, blend, mapcolour.Weather(1.0, (255, 255, 255)), overlay, None)
    flat, cliff = snowy.colour(uv[1:2], np.array([1.0])), snowy.colour(uv[1:2], np.array([0.1]))
    assert flat[0].tolist() == [255, 255, 255] and cliff[0].tolist() == [40, 160, 40]


def test_material_look_older_landscape_materials_use_their_colour_picture():
    """Regression (0.10.0): the older maps' islands (`landscape_detail` ... with a `diffuseMap`, no `AHArray`) got no
    look, so a map built only of them (Islands of Ice) painted no tiles and its winter land stayed green."""
    from heat3d_ext_wows import mapinstall
    from heat3d_ext_wows.textures import Material

    pic = np.zeros((2, 2, 4), np.uint8)
    pic[0, :] = (200, 210, 230, 255)
    pic[1, :] = (90, 90, 80, 255)
    images = {"island_d.dds": pic}
    image = lambda p, _s: images.get(p)  # noqa: E731
    array = lambda _p: []  # noqa: E731
    uv = np.array([[0.5, 0.25], [0.5, 0.75]], np.float32)
    for fx in ("shaders/materials/pbs/landscape_detail_sss_material.fx", "shaders/std_effects/PBS_landscape_detail.fx",
               "shaders/materials/pbs/landscape_multidetail_material.fx"):
        m = Material("rock/island.mfm", fx, {"diffuseMap": "island_d.dds", "detailMap": "detail.dds"})
        look = mapinstall.material_look(m, array, image, mapcolour.Weather(0.0))
        assert look is not None, fx
        assert look.colour(uv).tolist() == [[200, 210, 230], [90, 90, 80]]
        snowy = mapinstall.material_look(m, array, image, mapcolour.Weather(1.0, (255, 255, 255)))
        assert snowy.colour(uv, np.array([1.0, 1.0])).tolist() == [[255, 255, 255]] * 2
    # not an island material, or no picture: no look (coloured by its mean as before)
    assert mapinstall.material_look(Material("b.mfm", "shaders/materials/pbs/default.fx",
                                             {"diffuseMap": "island_d.dds"}), array, image, mapcolour.Weather(0.0)) is None
    assert mapinstall.material_look(Material("c.mfm", "shaders/materials/pbs/landscape_detail_material.fx",
                                             {"diffuseMap": "missing.dds"}), array, image, mapcolour.Weather(0.0)) is None
    # island tiles still mix their layers
    tile = Material("t.mfm", "shaders/materials/pbs_tiled/landscape_od_material.fx",
                    {"AHArray": "a.dds", "blendMap": "b.dds", "ODMap": "island_d.dds", "g_tilesIndex": [0]})
    images["b.dds"] = np.full((1, 1, 4), (255, 0, 0, 0), np.uint8)
    look = mapinstall.material_look(tile, lambda _p: [plain((10, 20, 30))], image, mapcolour.Weather(0.0))
    assert look.colour(uv[:1]).tolist() == [[10, 20, 30]]


def test_ground_splat_paints_highest_above_the_sea():
    s = mapcolour.GroundSplat(-10, -10, 20, 20)
    # a flat square at y 1 over game x 0..10, z 0..10 (glb z = -game z), red
    v = np.array([[0, 1, 0], [10, 1, 0], [10, 1, -10], [0, 1, -10]], np.float32)
    f = np.array([[0, 1, 2], [0, 2, 3]])
    s.add(v, f, np.tile(np.array([[255, 0, 0]], np.uint8), (4, 1)))
    # a higher blue square over the half x 0..5, then a green one under the sea
    s.add(v * [0.5, 2, 1], f, np.tile(np.array([[0, 0, 255]], np.uint8), (4, 1)))
    s.add(v * [1, -5, 1] + [-10, 0, 10], f, np.tile(np.array([[0, 255, 0]], np.uint8), (4, 1)))
    base = np.full((20, 20, 3), 7, np.uint8)
    img = s.over(base, grow=0)
    # row 0 is north (game z 10): game (7.5, 5) -> col 17, row 5
    assert img[5, 17].tolist() == [255, 0, 0] and img[5, 12].tolist() == [0, 0, 255]
    assert img[15, 5].tolist() == [7, 7, 7]  # under the sea: the base stays
    assert s.coverage.sum() > 50


# ------------------------------------------------------------------ plants


def test_read_forest_kinds_sizes_and_turns():
    data = forest_bin([("content/location/speedtree/Pine_01/Pine_01.stsdk", np.array([[1, 2, 3], [4, 5, 6]]),
                        np.array([0.5, 1.25]), np.array([0.0, -1.5])),
                       ("content/location/speedtree/underwater/Algae_01/Algae_01.stsdk", np.array([[7, -3, 9]]),
                        np.array([1.0]), np.array([3.0]))])
    f = mapplants.read_forest(data)
    assert [k.name for k in f.kinds] == ["Pine_01", "Algae_01"] and [k.underwater for k in f.kinds] == [False, True]
    assert [(k.first, k.count) for k in f.kinds] == [(0, 2), (2, 1)]
    assert f.xyz.tolist() == [[1, 2, 3], [4, 5, 6], [7, -3, 9]]
    assert f.size.tolist() == [0.5, 1.25, 1.0] and f.turn.tolist() == pytest.approx([0, -1.5, 3.0], abs=2e-3)
    # the old reader still finds the positions
    assert maplevel.read_trees(data).tolist() == f.xyz.tolist()
    assert len(mapplants.read_forest(b"").xyz) == 0


def test_stsdk_box_family_colours_and_turns():
    lo, hi = mapplants.stsdk_box(stsdk((-10, 0, -8), (10, 48, 8)))
    assert lo.tolist() == [-10, 0, -8] and hi.tolist() == [10, 48, 8]
    assert mapplants.stsdk_box(b"x" * 400) is None
    assert [mapplants.family(n) for n in ("Spruce_04_winter", "Palm_02", "Cactus_01", "Bush_02", "Oak_01")] == [
        "conifer", "palm", "cactus", "bush", "broadleaf"]
    img = np.zeros((4, 4, 4), np.uint8)
    img[..., 3] = 255
    img[:3] = (60, 140, 50, 255)  # leaves
    img[3] = (30, 20, 10, 255)  # bark, the darkest quarter
    leaves, trunk = mapplants.kind_colours(img, "Oak_01")
    assert leaves == (60, 140, 50) and trunk == (30, 20, 10)
    assert mapplants.kind_colours(None, "Spruce_04_winter")[0][0] > 150  # winter kinds default to snowy
    q = mapplants.quaternions(np.array([0.0, math.pi / 2])).astype(float) / 32767
    assert q[0].tolist() == pytest.approx([0, 0, 0, 1], abs=1e-4)
    assert q[1].tolist() == pytest.approx([0, -math.sin(math.pi / 4), 0, math.cos(math.pi / 4)], abs=1e-4)



@pytest.mark.parametrize("fam", ["conifer", "palm", "cactus", "bush", "broadleaf"])
def test_shapes_face_outward_within_their_size(fam):
    for v, f, c in mapplants.shapes(fam, 4.0, 1.0, (10, 200, 10), (90, 60, 30)):
        assert len(f) and v[:, 1].min() >= -1e-6 and v[:, 1].max() <= 4.0 + 1e-6
        assert np.abs(v[:, [0, 2]]).max() <= 1.0 + 1e-6 and c.shape == (len(v), 3)
        a, b, d = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
        n = np.cross(b - a, d - a)
        centre = (a + b + d) / 3
        out = centre - [0, 2.0, 0] if fam == "bush" else centre * [1, 0, 1]
        # most faces point away from the plant's middle (palm fronds are drawn from both sides)
        share = ((n * out).sum(1) > -1e-9).mean()
        assert share > (0.45 if fam == "palm" else 0.9)
    near, far = mapplants.shapes(fam, 4.0, 1.0, (10, 200, 10), (90, 60, 30))
    assert len(far[1]) <= 16 < len(near[1]) or fam == "cactus"


def test_level_has_instanced_plants_and_painted_islands(tmp_path):
    vis, stored = island()
    trees = np.array([[-25, 5, 0], [-30, 4, 2], [-20, 6, -3]], np.float32)
    forest = forest_bin([("content/location/speedtree/Pine_01/Pine_01.stsdk", trees[:2], np.array([0.5, 1.0]),
                          np.array([0.0, 1.0])),
                         ("content/location/speedtree/Oak_01/Oak_01.stsdk", trees[2:], np.array([2.0]),
                          np.array([0.5])),
                         ("content/location/speedtree/underwater/Algae_01/Algae_01.stsdk",
                          np.array([[40, -5, 40]]), np.array([1.0]), np.array([0.0]))])
    files = maplevel.MapFiles("99_test", SETTINGS_ATTR, terrain_bin(stored, 2, 7),
                              space_bin([(translate(-25, 9.5, 0), 1)]), forest, None, "Test Sea", "123")

    class Geo:
        imaps = {7: (0, 0, 6)}
        pos = np.array([[-1, 1, -1], [1, 1, -1], [1, 1, 1], [-1, 1, 1]], np.float64)
        idx = np.array([[0, 2, 1], [0, 3, 2]], np.int64)

        def has(self, v, i):
            return True

        def mesh(self, v, i):
            return self.pos, self.idx, None

        def uv(self, v):
            return np.array([[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]], np.float32)

    srcs = {1: maplevel.Source("content/location/nature/tile/LNT9/LNT9.model", FakeVisual("tile.mfm"), Geo())}
    layers = [plain((240, 240, 250)), plain((90, 80, 70)), plain((20, 90, 20)), plain((0, 0, 0))]
    blend = np.zeros((2, 2, 4), np.uint8)
    blend[...] = (255, 0, 0, 0)
    look = mapcolour.TileLook(layers, blend, mapcolour.Weather(0.0))
    boxes = {"content/location/speedtree/Pine_01/Pine_01.stsdk": (np.array([-10.0, 0, -10]), np.array([10.0, 40, 10]))}
    doc = maplevel.build(files, tmp_path, detail="high", sources=srcs.get, colour=lambda m: (1, 2, 3),
                         look=lambda m: look if m == "tile.mfm" else None, plant_box=boxes.get)
    p = doc["parts"]["plants"]
    assert p["trees"] == 3 and p["leftOut"] == {"under water": 1}
    assert [(k["name"], k["family"], k["trees"]) for k in p["kinds"]] == [("Pine_01", "conifer", 2),
                                                                         ("Oak_01", "broadleaf", 1)]
    assert p["kinds"][0]["height"] == pytest.approx(40 * mapplants.UNIT * 1.0, abs=1e-3)
    assert doc["parts"]["groundColour"]["tilesPainted"] == 1 and doc["parts"]["groundColour"]["landColour"]
    assert doc["parts"]["groundColour"]["landColour"][2] > 200  # the snowy tile, not computed green

    g, acc = read_glb(tmp_path / "99_test" / "99_test.glb")
    assert g["extensionsUsed"] == ["EXT_mesh_gpu_instancing"]
    nodes = {n["name"]: n for n in g["nodes"]}
    pine = nodes["plants:99_test Pine_01"]
    attrs = pine["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]
    t = g["accessors"][attrs["TRANSLATION"]]
    r = g["accessors"][attrs["ROTATION"]]
    s = g["accessors"][attrs["SCALE"]]
    assert (t["type"], t["componentType"], t["count"]) == ("VEC3", 5126, 2)
    assert (r["type"], r["componentType"], r["normalized"]) == ("VEC4", 5122, True)
    assert s["type"] == "VEC3" and s["componentType"] == 5126
    assert acc(attrs["TRANSLATION"]).tolist() == [[-25, 5, 0], [-30, 4, -2]]  # glb z = -game z
    assert acc(attrs["SCALE"])[:, 0].tolist() == [0.5, 1.0]
    assert pine["extras"]["kind"] == "Pine_01" and len(pine["extras"]["lods"]) == 1
    far = g["meshes"][pine["extras"]["lods"][0]]["primitives"][0]
    near = g["meshes"][pine["mesh"]]["primitives"][0]
    assert {"POSITION", "NORMAL", "COLOR_0"} <= set(near["attributes"]) and "COLOR_0" in far["attributes"]
    assert g["accessors"][far["indices"]]["count"] < g["accessors"][near["indices"]]["count"]
    # the island tile, an instanced placed model, carries the snow layer's colour per vertex
    tile = nodes["props:99_test LNT9"]
    assert tile["extras"]["family"] == "rock" and "ground:99_test rocks" not in nodes
    rocks = g["meshes"][tile["mesh"]]["primitives"][0]
    assert acc(rocks["attributes"]["COLOR_0"])[0].tolist() == [240, 240, 250]
    # without plants the level has no plant nodes
    doc2 = maplevel.build(files, tmp_path / "b", sources=srcs.get, plants=False)
    g2, _ = read_glb(tmp_path / "b" / "99_test" / "99_test.glb")
    assert doc2["parts"]["plants"]["trees"] == 0
    assert not any(n["name"].startswith("plants:") for n in g2["nodes"])


# ------------------------------------------------------------------ the game's trees (.stsdk meshes)


def stsdk_mesh(pos: np.ndarray, nrm: np.ndarray, uv: np.ndarray, tris: np.ndarray, extra_blocks: int = 0) -> bytes:
    """A `.stsdk` file with a vertex packer description and one (or more) vertex blocks of 40 bytes a vertex."""
    n = len(pos)
    half = np.zeros((n, 3, 4), np.float16)
    half[:, 0, :3], half[:, 0, 3] = pos, uv[:, 0]
    half[:, 1, :3], half[:, 1, 3] = nrm, uv[:, 1]
    half[:, 2, 3] = 1.0  # ambient occlusion
    rec = np.zeros((n, mapplants.STRIDE), np.uint8)
    rec[:, :24] = half.view(np.uint8).reshape(n, 24)
    rec[:, 36:40] = 255
    idx = np.asarray(tris, "<u2").reshape(-1)
    block = struct.pack("<II", n, mapplants.STRIDE) + rec.tobytes() + struct.pack("<II", len(idx), 2) + idx.tobytes()
    head = bytearray(stsdk((-10, 0, -10), (10, 40, 10)))
    head += b"<SpeedTreeVertexPacker Program=\"WG_Tree.lua\"><Stream Name=\"Primary\" /></SpeedTreeVertexPacker>\0\0\0"
    out = bytes(head) + block
    for _ in range(extra_blocks):  # a coarser level after the first: the first is the finest
        out += struct.pack("<II", 3, mapplants.STRIDE) + rec[:3].tobytes() + struct.pack("<II", 3, 2) + \
            np.array([0, 1, 2], "<u2").tobytes()
    return out


def toy_tree():
    """A trunk (an opaque quad on the atlas' left half) and four leaf cards (cut-out quads on its right half)."""
    pos, uv, tris = [], [], []

    def quad(c, w, h, u0, u1):
        b = len(pos)
        pos.extend([[c[0] - w, c[1], c[2]], [c[0] + w, c[1], c[2]], [c[0] + w, c[1] + h, c[2]],
                    [c[0] - w, c[1] + h, c[2]]])
        uv.extend([[u0, 1.0], [u1, 1.0], [u1, 0.0], [u0, 0.0]])
        tris.extend([[b, b + 1, b + 2], [b, b + 2, b + 3]])

    quad((0, 0, 0), 1, 30, 0.05, 0.45)
    for k in range(4):
        quad((4 * k - 6, 20 + 3 * k, 0), 4, 8, 0.55, 0.95)
    pos = np.array(pos, np.float32)
    nrm = np.tile([[0, 0, 1]], (len(pos), 1)).astype(np.float32)
    atlas = np.zeros((32, 32, 4), np.uint8)
    atlas[:, :16] = (90, 60, 30, 255)  # bark, opaque
    atlas[:, 16:] = (40, 160, 40, 0)  # leaf card, cut out ...
    atlas[8:24, 20:28, 3] = 255  # ... but for its leaves
    return pos, nrm, np.array(uv, np.float32), np.array(tris), atlas


def test_read_stsdk_finest_block_positions_uvs_and_triangles():
    pos, nrm, uv, tris, _atlas = toy_tree()
    m = mapplants.read_stsdk(stsdk_mesh(pos, nrm, uv, tris, extra_blocks=1))
    assert m is not None and len(m.v) == len(pos) and m.f.tolist() == tris.tolist()
    assert np.allclose(m.v, pos, atol=0.02) and np.allclose(m.uv, uv, atol=1e-3)
    assert np.allclose(m.n, nrm, atol=1e-3) and np.allclose(m.ao, 1.0)
    assert mapplants.read_stsdk(stsdk((-1, 0, -1), (1, 2, 1))) is None  # a box, no mesh
    assert mapplants.read_stsdk(b"not a tree") is None


def test_thin_keeps_bark_and_fewer_grown_cards():
    pos, nrm, uv, tris, atlas = toy_tree()
    m = mapplants.read_stsdk(stsdk_mesh(pos, nrm, uv, tris))
    t = mapplants.thin(m, atlas, keep=0.5, grow=1.5)
    assert 2 + 2 <= len(t.f) < len(m.f)  # the trunk's two triangles and at least one card, not all four
    assert t.v[:, 1].min() == pytest.approx(0.0, abs=0.02)  # the trunk stays whole
    card = t.v[4:8] if len(t.v) > 4 else None
    assert card is not None and np.ptp(card[:, 0]) == pytest.approx(8 * 1.5, rel=0.02)  # a kept card is grown


def test_billboard_picture_shows_bark_and_leaves_not_the_cut_out():
    pos, nrm, uv, tris, atlas = toy_tree()
    m = mapplants.read_stsdk(stsdk_mesh(pos, nrm, uv, tris))
    pic, box = mapplants.billboard_image(m, atlas, px=64)
    assert pic.shape[1] == 64 and pic.shape[2] == 4
    seen = pic[pic[..., 3] == 255, :3]
    assert len(seen) > 50
    assert ((seen == (90, 60, 30)).all(1)).any() and ((seen == (40, 160, 40)).all(1)).any()
    assert (pic[..., 3] == 0).mean() > 0.3  # the cards' empty corners and the air around the tree
    shape = mapplants.billboard_shape(box, "k billboard", (40, 160, 40))
    assert shape["uv"].min() == 0 and shape["uv"].max() == 1 and len(shape["f"]) == 4


def test_level_trees_in_the_game_shape_textured_with_three_levels(tmp_path):
    pos, nrm, uv, tris, atlas = toy_tree()
    mesh = mapplants.read_stsdk(stsdk_mesh(pos, nrm, uv, tris))
    forest = forest_bin([("content/location/speedtree/Oak_01/Oak_01.stsdk",
                          np.array([[1, 5, 1], [3, 5, 3]], np.float32), np.array([1.0, 1.0]), np.array([0.0, 0.0])),
                         ("content/location/speedtree/Pine_01/Pine_01.stsdk",
                          np.array([[5, 5, 5]], np.float32), np.array([1.0]), np.array([0.0]))])
    files = maplevel.MapFiles("98_test", SETTINGS_ATTR, terrain_bin(np.full((14, 14), 3.0), 2, 7), None, forest, None,
                              "Test", "1")
    png = mapplants.encode_png(atlas)
    trees = {"content/location/speedtree/Oak_01/Oak_01.stsdk": (mesh, atlas, png)}  # Pine_01: no mesh
    doc = maplevel.build(files, tmp_path, plant_tree=lambda p, n: trees.get(p))
    kinds = {k["name"]: k for k in doc["parts"]["plants"]["kinds"]}
    assert kinds["Oak_01"]["levels"] == ["speedtree", "speedtree thinned", "billboard"]
    assert kinds["Oak_01"]["triangles"][0] == len(tris) and kinds["Oak_01"]["triangles"][2] == 4
    d = kinds["Oak_01"]["lodDistances"]
    assert d[0] < d[1] and d[0] == pytest.approx(40 * mapplants.UNIT * mapplants.FOCAL_PX / mapplants.FULL_PX, rel=1e-3)
    assert kinds["Pine_01"]["lodDistances"] is None  # built shapes, the viewer's pixel rule

    g, acc = read_glb(tmp_path / "98_test" / "98_test.glb")
    oak = {n["name"]: n for n in g["nodes"]}["plants:98_test Oak_01"]
    assert oak["extras"]["levels"] == ["speedtree", "speedtree thinned", "billboard"]
    assert len(oak["extras"]["lods"]) == 2 and len(oak["extras"]["lodDistances"]) == 2
    for mi in [oak["mesh"], *oak["extras"]["lods"]]:
        prim = g["meshes"][mi]["primitives"][0]
        assert "TEXCOORD_0" in prim["attributes"]
        mat = g["materials"][prim["material"]]
        assert mat["alphaMode"] == "MASK" and mat["doubleSided"] is True
        assert "baseColorTexture" in mat["pbrMetallicRoughness"]
    full = g["meshes"][oak["mesh"]]["primitives"][0]
    assert np.allclose(acc(full["attributes"]["TEXCOORD_0"]), uv, atol=1e-3)
    v = acc(full["attributes"]["POSITION"])
    assert v[:, 1].max() == pytest.approx(pos[:, 1].max() * mapplants.UNIT, rel=0.01)  # game units
    assert np.allclose(v[:, 2], -pos[:, 2] * mapplants.UNIT, atol=1e-3)  # the glb frame's mirror
    pngs = [i for i in g["images"] if i["mimeType"] == "image/png"]
    assert len(pngs) == 2  # the atlas and the billboard's picture, each once


def test_a_weight_picture_keeps_its_colours_where_its_alpha_is_zero():
    from PIL import Image

    from heat3d_ext_wows.textures import resize_bands

    w = np.zeros((8, 8, 4), np.uint8)
    w[..., 0] = 255  # all first layer, the fourth layer's weight (alpha) 0
    got = np.asarray(resize_bands(Image.fromarray(w, "RGBA"), (4, 4)))
    assert (got[..., 0] == 255).all() and (got[..., 3] == 0).all()
