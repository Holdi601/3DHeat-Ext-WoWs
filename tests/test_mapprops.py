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
