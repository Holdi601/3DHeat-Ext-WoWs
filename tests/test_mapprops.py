"""Placed models as instanced kinds (`mapprops`) and the terrain kept under the island tiles (`maplevel`)."""
from __future__ import annotations

import numpy as np
import pytest

from heat3d_ext_wows import mapcolour, maplevel, mapprops, space

F = np.diag([1.0, 1.0, -1.0])


class Set:
    def __init__(self, n):
        self.vertices = self.indices = n
        self.nodes: list[str] = []
        self.mfm = "m.mfm"


class Geo:
    """Render set n: a pyramid of 4 * n triangles (a finer level has more)."""

    def __init__(self):
        self.imaps = {n: (0, 0, 12 * n) for n in (1, 2, 3)}

    def has(self, v, i):
        return v in self.imaps

    def mesh(self, v, i):
        pos = np.array([[-1, 0, -1], [1, 0, -1], [1, 0, 1], [-1, 0, 1], [0, 2, 0]], np.float64)
        idx = np.tile(np.array([[0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4]], np.int64), (v, 1))
        return pos, idx, None


class Vis:
    def __init__(self, lods):
        self.render_sets = {f"s{n}": Set(n) for n in (1, 2, 3)}
        self.lods = lods

    def node(self, _name):
        return None


def game_matrix(a_glb: np.ndarray, t_glb) -> np.ndarray:
    """The game's row-vector 4x4 that lands as `a_glb` (column vectors) and `t_glb` in the glb frame."""
    m = np.eye(4)
    m[:3, :3] = (F @ a_glb @ F).T
    m[3, :3] = F @ np.asarray(t_glb, np.float64)
    return m


def turn_y(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def test_lod_chain_finest_first_equal_levels_merged():
    vis = Vis([(15.0, ["s3"]), (40.0, ["s2"]), (60.0, ["s2"]), (500.0, ["s1"])])
    chain = mapprops.lod_chain(vis, Geo())
    assert [(d, n) for d, _names, n in chain] == [(15.0, 12), (60.0, 8), (500.0, 4)]
    assert mapprops.pick_levels(chain, "medium") == chain
    assert mapprops.pick_levels(chain, "low") == chain[2:]
    # a level past the detail's finest budget is left out, the coarsest always kept
    big = [(10.0, ["a"], 60_000), (50.0, ["b"], 9_000), (900.0, ["c"], 800)]
    assert mapprops.pick_levels(big, "medium") == big[1:] and mapprops.pick_levels(big, "high") == big
    assert mapprops.pick_levels([(10.0, ["a"], 60_000)], "medium") == [(10.0, ["a"], 60_000)]


def test_decompose_turn_and_size_exact():
    a = turn_y(0.7) @ np.diag([2.0, 3.0, 0.5])
    t, q, s = mapprops.decompose(game_matrix(a, [5, 1, -7]))
    assert t.tolist() == pytest.approx([5, 1, -7]) and s.tolist() == pytest.approx([2, 3, 0.5])
    assert q.tolist() == pytest.approx(mapprops.quaternion(turn_y(0.7)).tolist(), abs=1e-6)


def test_a_stretch_along_the_world_is_no_trs_but_keeps_its_rows():
    # Turned, then stretched twice along the world's x: decompose refuses it, the placement and its nearest
    # turn and size still come out, and the kind carries the exact rows.
    a = np.diag([2.0, 1.0, 1.0]) @ turn_y(0.6)
    m = game_matrix(a, [3, 0, 4])
    assert mapprops.decompose(m) is None
    got, t = mapprops.placement(m)
    assert np.allclose(got, a) and t.tolist() == pytest.approx([3, 0, 4])
    b = mapprops.Builder("medium")
    vis = Vis([(50.0, ["s2"]), (500.0, ["s1"])])
    b.add("content/x/R/R.model", "rock", vis, Geo(), m, False)
    b.add("content/x/R/R.model", "rock", vis, Geo(), game_matrix(turn_y(1.0), [9, 0, 9]), False)
    (k,) = b.kinds()
    assert k.name == "R" and k.count == 2 and k.lod_distances == [50.0] and k.triangles == [8, 4]
    assert np.allclose(k.rows[0], np.c_[a, [3, 0, 4]], atol=1e-6)
    assert np.allclose(k.rows[1][:, :3], turn_y(1.0), atol=1e-6)
    # the second is a plain turn: its quaternion and unit size are exact
    assert np.allclose(k.scale[1], 1, atol=1e-5)
    assert k.height == pytest.approx(2.0)


def test_mirrored_placement_is_baked_alone():
    b = mapprops.Builder("medium")
    vis = Vis([(500.0, ["s1"])])
    b.add("content/x/M/M.model", "building", vis, Geo(), game_matrix(np.diag([-1.0, 1, 1]), [1, 2, 3]), False)
    (k,) = b.kinds()
    assert k.count == 1 and k.rows is None and k.name == "M 0"


def test_the_terrain_sinks_under_the_tiles_only():
    h = np.full((5, 5), 4.0, np.float32)
    h[:, 0] = -5.0  # the sea floor on the west edge
    t = space.Terrain(h, 0.0, 0.0, 1.0, 1, -5.0, 4.0)

    def floor_under(x, z, reach):
        assert reach == 2.0
        return np.where(x >= 2, 1.5, np.inf)  # a tile at 1.5 over the eastern half

    got, n = maplevel.sink_terrain(t, floor_under, 2)
    assert n == 15
    assert np.allclose(got.heights[:, 2:], 1.5 - maplevel.SINK)
    assert np.allclose(got.heights[:, :2], h[:, :2])  # no tile: the ground as the game has it


def test_splat_floor_under_is_the_lowest_tile_near():
    s = mapcolour.GroundSplat(0.0, 0.0, 10.0, 10)
    v = np.array([[2, 3, -2], [8, 3, -2], [8, 1, -8], [2, 1, -8]], np.float64)
    s.add(v, np.array([[0, 2, 1], [0, 3, 2]]), np.full((4, 3), 100, np.uint8))
    got = s.floor_under(np.array([5.0, 0.2, 5.0]), np.array([5.0, 9.8, 7.5]), 1.0)
    assert np.isinf(got[1])  # no tile within reach of the corner
    assert 1.0 <= got[0] <= 3.0 and got[2] <= got[0] + 1e-6  # game z 8 (glb -8) is its low side


def test_a_tile_skirt_below_the_sea_takes_the_sea_floor_colour():
    class Look:
        def colour(self, uv, up):
            return np.full((len(uv), 3), 30, np.uint8)  # dark moss everywhere

    class G(Geo):
        def mesh(self, v, i):
            pos = np.array([[-1, -3, -1], [1, -3, -1], [0, 2, 1]], np.float64)
            return pos, np.array([[0, 1, 2]], np.int64), None

        def uv(self, v):
            return np.zeros((3, 2), np.float32)

    vis = Vis([(500.0, ["s1"])])
    v, _f, c = mapprops.shape_of(vis, G(), ["s1"], lambda m: (1, 2, 3), lambda m: Look())
    assert v[2, 1] == 2 and c[2].tolist() == [30, 30, 30]  # above the sea: the tile's own colour
    assert c[0].tolist() == maplevel.sea_colour(np.array([-3.0]))[0].astype(np.uint8).tolist()  # its skirt: sea floor


# ------------------------------------------------------------------ pictures of the placed models


class UvGeo(Geo):
    def uv(self, v):
        return np.array([[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9], [0.5, 0.5]], np.float32)


def test_tile_bake_repeats_the_layers_mixes_by_weight_and_snows_on_up_faces():
    stone = np.zeros((4, 4, 4), np.uint8)
    stone[...] = (100, 100, 100, 255)
    stone[:2, :2] = (200, 0, 0, 255)  # a checker: the layer's own picture, not its mean
    moss = np.zeros((4, 4, 4), np.uint8)
    moss[...] = (0, 150, 0, 255)
    blend = np.zeros((2, 2, 4), np.uint8)
    blend[:, 0] = (255, 0, 0, 0)  # u < 0.5 all stone ...
    blend[:, 1] = (0, 255, 0, 0)  # ... u >= 0.5 all moss
    look = mapcolour.TileLook([stone, moss], blend, mapcolour.Weather(0.0), scale=2.0)
    uv = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], np.float32)
    f = np.array([[0, 1, 2], [0, 2, 3]])
    pic = look.bake(uv, f, np.ones(4, np.float32), np.ones(4, np.float32), side=16)
    assert pic.shape == (16, 16, 3)
    # the layer repeats twice across: 8 px a repeat, its red quarter 4 px
    assert pic[0, 0].tolist() == [200, 0, 0] and pic[0, 5].tolist() == [100, 100, 100]
    assert pic[8, 0].tolist() == [200, 0, 0] and pic[5, 2].tolist() == [100, 100, 100]
    assert pic[5, 12].tolist() == [0, 150, 0]
    snowy = mapcolour.TileLook([stone, moss], blend, mapcolour.Weather(1.0), scale=2.0)
    up = np.array([1, 1, 0, 0], np.float32)  # the far edge's faces stand upright
    pic2 = snowy.bake(uv, f, up, np.ones(4, np.float32), side=16)
    assert pic2[0, 14].min() > 200  # flat: snow
    assert pic2[15, 1].tolist() == pic[15, 1].tolist()  # upright: no snow


def test_placed_models_carry_their_pictures_per_material():
    calls = []

    def texture(mfm, uv, f, up, y):
        calls.append((mfm, len(uv), len(f)))
        return "k1" if mfm == "m.mfm" else None

    b = mapprops.Builder("medium", texture=texture, images={"k1": (b"jpeg", "image/jpeg", None, False)})
    vis = Vis([(50.0, ["s2"]), (500.0, ["s1"])])
    b.add("content/x/R/R.model", "rock", vis, UvGeo(), game_matrix(turn_y(0.3), [1, 0, 1]), False)
    (k,) = b.kinds()
    assert calls[0] == ("m.mfm", 5, 8)  # the finest kept level first
    assert all(isinstance(s, dict) for s in k.lods) and k.images == {"k1": (b"jpeg", "image/jpeg", None, False)}
    s = k.lods[0]
    assert s["prims"] == [(0, 8, "k1")] and np.allclose(s["uv"][0], [0.1, 0.1]) and k.triangles == [8, 4]
    # without a picture the plain shape stays
    b2 = mapprops.Builder("medium", texture=lambda *a: None)
    b2.add("content/x/R/R.model", "rock", vis, UvGeo(), game_matrix(turn_y(0.3), [1, 0, 1]), False)
    (k2,) = b2.kinds()
    assert isinstance(k2.lods[0], tuple) and k2.images is None


def test_level_writes_one_primitive_per_material_with_its_texture(tmp_path):
    from test_maps import SETTINGS_ATTR, read_glb, space_bin, terrain_bin, translate

    class TwoSets(Vis):
        def __init__(self):
            super().__init__([(500.0, ["s1", "s2"])])
            self.render_sets["s2"].mfm = "glass.mfm"

    srcs = {1: maplevel.Source("content/location/building/H/H.model", TwoSets(), UvGeo())}
    files = maplevel.MapFiles("97_test", SETTINGS_ATTR, terrain_bin(np.full((14, 14), 3.0), 2, 7),
                              space_bin([(translate(1, 3, 1), 1)]), None, None, "Test", "1")
    images: dict = {}

    def texture(mfm, uv, f, up, y):
        if mfm != "m.mfm":
            return None
        images["wall"] = (b"\xff\xd8wall", "image/jpeg", None, False)
        return "wall"

    maplevel.build(files, tmp_path, sources=srcs.get, texture=texture, images=images)
    g, acc = read_glb(tmp_path / "97_test" / "97_test.glb")
    node = {n["name"]: n for n in g["nodes"]}["props:97_test H"]
    prims = g["meshes"][node["mesh"]]["primitives"]
    assert len(prims) == 2
    tex, plain = prims
    assert "TEXCOORD_0" in tex["attributes"] and "TEXCOORD_0" not in plain["attributes"]
    assert g["materials"][tex["material"]]["name"] == "wall" and "alphaMode" not in g["materials"][tex["material"]]
    assert "baseColorTexture" not in g["materials"][plain["material"]]["pbrMetallicRoughness"]
    assert g["accessors"][tex["indices"]]["count"] == 12 and g["accessors"][plain["indices"]]["count"] == 24
    assert [i["mimeType"] for i in g["images"]].count("image/jpeg") == 2  # the ground picture and the wall's
