"""The drawn ship models: meshoptimizer decoding, the geometry and asset database layouts, placement, levels of detail
and the 65,000-vertex split. Synthetic data only."""

import struct

import numpy as np
import pytest

from heat3d_ext_wows import assetsbin, geometry, meshopt, packglb, params, shippack, shipvisual

# ------------------------------------------------------------------------------------------------ test encoders


def _zigzag(d: np.ndarray) -> np.ndarray:
    d = d.astype(np.int16)
    d = np.where(d > 127, d - 256, d)
    return ((d << 1) ^ (d >> 15)).astype(np.int64) & 0xFF


def encode_vertices(data: np.ndarray) -> bytes:
    """meshoptimizer's vertex codec, version 0, picking the smallest width per group (a test-only encoder)."""
    n, stride = data.shape
    out = bytearray([0xA0])
    last = data[0].astype(np.int64)
    per = meshopt.block_size(stride)
    for start in range(0, n, per):
        block = data[start:start + per].astype(np.int64)
        groups = (len(block) + 15) // 16
        for k in range(stride):
            col = block[:, k]
            prev = np.concatenate([[last[k]], col[:-1]])
            z = np.zeros(groups * 16, np.int64)
            z[:len(col)] = _zigzag((col - prev) & 0xFF)
            header = bytearray((groups + 3) // 4)
            body = bytearray()
            for g in range(groups):
                vals = z[g * 16:(g + 1) * 16]
                costs = {1: 4 + int((vals >= 3).sum()), 2: 8 + int((vals >= 15).sum()), 3: 16}
                mode = 0 if not vals.any() else min(costs, key=lambda m: (costs[m], m))
                header[g // 4] |= mode << ((g % 4) * 2)
                if mode == 3:
                    body += bytes(vals.tolist())
                elif mode:
                    bits, top = (2, 3) if mode == 1 else (4, 15)
                    packed = bytearray()
                    extra = bytearray()
                    for i in range(0, 16, 8 // bits):
                        byte = 0
                        for v in vals[i:i + 8 // bits].tolist():
                            byte = (byte << bits) | min(v, top)
                            if v >= top:
                                extra.append(v)
                        packed.append(byte)
                    body += packed + extra
            out += header + body
        last = block[-1]
    out += bytes(max(0, 32 - stride)) + bytes(data[0].tolist())
    return bytes(out)


def _float_vertices(pos: np.ndarray, stride: int = 16) -> np.ndarray:
    raw = np.zeros((len(pos), stride), np.uint8)
    raw[:, :12] = np.ascontiguousarray(pos, "<f4").view(np.uint8).reshape(-1, 12)
    raw[:, 12:] = np.arange(len(pos))[:, None] % 7
    return raw


# --------------------------------------------------------------------------------------------------- meshopt


@pytest.mark.parametrize("n,stride", [(1, 12), (37, 16), (300, 28), (700, 36)])
def test_vertex_codec_round_trip(n, stride):
    rng = np.random.default_rng(n)
    smooth = np.cumsum(rng.integers(-2, 3, (n, stride)), axis=0) & 0xFF  # small deltas: 2- and 4-bit groups
    noisy = rng.integers(0, 256, (n, stride))  # full bytes
    data = np.where(np.arange(stride) % 3 == 0, noisy, smooth).astype(np.uint8)
    data[:, 5 % stride] = 7  # a constant column: all-zero groups
    got = meshopt.decode_vertex_buffer(encode_vertices(data), n, stride)
    assert got.dtype == np.uint8 and np.array_equal(got, data)


def test_vertex_codec_rejects_other_data():
    with pytest.raises(ValueError):
        meshopt.decode_vertex_buffer(b"\x00" * 64, 1, 12)
    with pytest.raises(ValueError):
        meshopt.decode_vertex_buffer(bytes([0xA1]) + bytes(64), 1, 12)  # version 1 is not read


def _index_stream() -> tuple[bytes, list[tuple[int, int, int]]]:
    """Five triangles through every path of the index codec (version 1)."""
    codes = bytes([0xF0, 0x10, 0xFE, 0xFF, 0x0D])
    data = bytes([0xFF, 20, 5,  # 0xFE: a new, b and c as deltas from the last index (+10, -3)
                  0x12, 0xBA, 0x01])  # 0xFF: a as a delta (+93), b and c from the vertex FIFO
    aux = bytes(16)  # table entry 0: b and c new
    tris = [(0, 1, 2), (2, 1, 3), (4, 10, 7), (100, 7, 10), (100, 10, 99)]
    return bytes([0xE1]) + codes + data + aux, tris


def test_index_codec_paths():
    stream, tris = _index_stream()
    got = meshopt.decode_index_buffer(stream, 15)
    assert got.tolist() == [list(t) for t in tris]


def test_index_codec_rejects_bad_counts():
    stream, _ = _index_stream()
    with pytest.raises(ValueError):
        meshopt.decode_index_buffer(stream, 14)
    with pytest.raises(ValueError):
        meshopt.decode_index_buffer(b"\x00" + stream[1:], 15)


# -------------------------------------------------------------------------------------------------- geometry


def geometry_file(pos: np.ndarray, faces: np.ndarray, *, encoded: bool = True, skinned: np.ndarray | None = None) -> bytes:
    """A `.geometry` with one vertex buffer, one index buffer and two render sets (mapping ids 1/2: the first half of
    the triangles, 3/4: the rest)."""
    stride = 36 if skinned is not None else 16
    raw = _float_vertices(pos, stride)
    if skinned is not None:
        raw[:, 20:23] = (skinned * 3)[:, None]
        raw[:, 24:28] = [0, 0, 255, 0]
    vdata = (b"ENCD" + struct.pack("<I", len(pos)) + encode_vertices(raw)) if encoded else raw.tobytes()
    idata = np.asarray(faces, "<u2").tobytes()
    half = len(faces) // 2
    head_size = 72
    vm = struct.pack("<IHHII", 1, 0, 0, 0, len(pos)) + struct.pack("<IHHII", 3, 0, 0, 0, len(pos))
    im = struct.pack("<IHHII", 2, 0, 0, 0, half * 3) + struct.pack("<IHHII", 4, 0, 0, half * 3, (len(faces) - half) * 3)
    ovm = head_size
    oim = ovm + len(vm)
    ovb = oim + len(im)
    oib = ovb + 32
    name = b"set3/xyznuvpc\0"
    oname = oib + 16
    ovdata = oname + len(name)
    oidata = ovdata + len(vdata)
    vb = struct.pack("<qIIqIHBB", ovdata - ovb, len(name), 0, oname - (ovb + 8), len(vdata), stride,
                     1 if skinned is not None else 0, 0)
    ib = struct.pack("<qIHH", oidata - oib, len(idata), 0, 2)
    head = struct.pack("<6I", 1, 1, 2, 2, 0, 0) + struct.pack("<6Q", ovm, oim, ovb, oib, 0, 0)
    return head + vm + im + vb + ib + name + vdata + idata


def _box():
    pos = np.array([[x, y, z] for x in (0, 1) for y in (0, 2) for z in (0, 3)], float)
    faces = np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1]])
    return pos, faces


@pytest.mark.parametrize("encoded", [True, False])
def test_geometry_render_sets(encoded):
    pos, faces = _box()
    g = geometry.Geometry(geometry_file(pos, faces, encoded=encoded))
    assert g.vbufs[0].format == "set3/xyznuvpc" and g.has(1, 2) and not g.has(1, 9)
    p, f, bones = g.mesh(1, 2)
    assert np.allclose(p, pos) and f.tolist() == faces[:3].tolist() and bones is None
    _p, f2, _b = g.mesh(3, 4)
    assert f2.tolist() == faces[3:].tolist()


def test_geometry_skinned_bones():
    pos, faces = _box()
    bones = np.array([0, 0, 1, 1, 2, 2, 0, 1])
    g = geometry.Geometry(geometry_file(pos, faces, skinned=bones))
    _p, _f, got = g.mesh(1, 2)
    assert got.tolist() == bones.tolist()


# ---------------------------------------------------------------------------------------- the asset database


def _mat(t=(0, 0, 0), m=None) -> list[float]:
    out = np.eye(4) if m is None else np.array(m, float)
    out[3, :3] = t
    return out.reshape(-1).tolist()


def assets_file(paths: dict[str, int], visuals: list[dict], models: list[str]) -> bytes:
    """A minimal assets.bin: strings, path tree, path -> prototype map, a visual table (1) and a model table (3)."""
    names: dict[str, int] = {}

    def sid(s: str) -> int:
        return names.setdefault(s, 0x1000 + len(names))

    pid = {p: 0x100 + i for i, p in enumerate(paths)}

    # Visual records with their trailing data, pointers from each record's start.
    nvis = len(visuals)
    recs = bytearray(112 * nvis)
    tail = bytearray()
    for i, v in enumerate(visuals):
        r = 112 * i
        base = 112 * nvis + len(tail)

        def at(blob: bytes) -> int:
            nonlocal tail
            o = 112 * nvis + len(tail) - r
            tail += blob
            return o

        nodes = v["nodes"]
        nn = len(nodes)
        pni = at(struct.pack(f"<{nn}I", *[sid(n) for n in nodes]))
        pmx = at(struct.pack(f"<{16 * nn}f", *[x for n in nodes for x in v["mats"].get(n, _mat())]))
        ppar = at(struct.pack(f"<{nn}H", *[0xFFFF if p < 0 else p for p in v["parents"]]))
        sets = v["sets"]
        rsb = bytearray()
        rs_at = 112 * nvis + len(tail) - r
        tail += bytes(40 * len(sets))
        for k, (name, (vm, im, skinned, snodes)) in enumerate(sets.items()):
            pn = at(struct.pack(f"<{len(snodes)}I", *[sid(n) for n in snodes]))
            o = rs_at + 40 * k
            rec = struct.pack("<IIIIQBBHIq", sid(name), sid("MAT"), vm, im, 0, skinned, len(snodes), 0, 0, pn - o)
            tail[o - (112 * nvis - r):o - (112 * nvis - r) + 40] = rec
        lods = v["lods"]
        l_at = 112 * nvis + len(tail) - r
        tail += bytes(16 * len(lods))
        for k, (ext, lnames) in enumerate(lods):
            pn = at(struct.pack(f"<{len(lnames)}I", *[sid(n) for n in lnames]))
            o = l_at + 16 * k
            tail[o - (112 * nvis - r):o - (112 * nvis - r) + 16] = struct.pack("<fBBHq", ext, 1, 0, len(lnames), pn - o)
        recs[r:r + 112] = (struct.pack("<IIqqqqq", nn, 0, 0, 0, pni, pmx, ppar) + struct.pack("<Q", pid[v["geometry"]])
                           + struct.pack("<BBHB3x", 0, 1, len(sets), len(lods)) + bytes(32)
                           + struct.pack("<qq", rs_at, l_at))
        del base, rsb
    vis_blob = bytes(recs) + bytes(tail)
    mod_blob = b"".join(struct.pack("<Q", pid[m]) + bytes(32) for m in models)

    def table(cnt: int, blob: bytes) -> bytes:
        return struct.pack("<IIq", cnt, 0, 16) + blob

    tables = [table(0, b""), table(nvis, vis_blob), table(0, b""), table(len(models), mod_blob)]
    # Strings.
    sdata = bytearray()
    soff = {}
    for s in names:
        soff[s] = len(sdata)
        sdata += s.encode() + b"\0"
    # Path names: each path a chain of parts.
    entries = []
    seen = {}
    for p in paths:
        parent = 0
        parts = p.split("/")
        for k in range(len(parts)):
            key = "/".join(parts[:k + 1])
            if key not in seen:
                seen[key] = pid.get(key, 0x9000 + len(seen))
                entries.append((seen[key], parent, parts[k]))
            parent = seen[key]
    out = bytearray(b"BDWB" + struct.pack("<III", 0x01010000, 0, 0x40))
    out += bytes(0x70 - len(out))
    scap = len(names)
    sb = struct.pack(f"<{2 * scap}I", *[x for s in names for x in (names[s], 0x80000000)])
    sv = struct.pack(f"<{scap}I", *[soff[s] for s in names])
    s_b = len(out)
    out += sb
    s_v = len(out)
    out += sv
    s_d = len(out)
    out += sdata
    rcap = len(paths)
    r_b = len(out)
    out += b"".join(struct.pack("<QII", pid[p], 0, 0x80000000) for p in paths)
    r_v = len(out)
    out += b"".join(struct.pack("<I", (paths[p] << 8) | ((1 if p.endswith(".visual") else 3) << 2)) for p in paths)
    p_at = len(out)
    names_blob = bytearray()
    ent = bytearray()
    for i, (s_id, par, nm) in enumerate(entries):
        o_name = 32 * len(entries) + len(names_blob) - (32 * i + 16)
        ent += struct.pack("<QQIIq", s_id, par, len(nm) + 1, 0, o_name)
        names_blob += nm.encode() + b"\0"
    out += ent + names_blob
    t_at = len(out)
    hdr = bytearray()
    blobs = bytearray()
    for k, blob in enumerate(tables):
        hdr += struct.pack("<IIIIq", 0x1000 + k, 0, len(blob), 0, 24 * len(tables) + len(blobs) - 24 * k)
        blobs += blob
    out += hdr + blobs
    struct.pack_into("<IIqq", out, 0x10, scap, 0, s_b - 0x10, s_v - 0x10)
    struct.pack_into("<IIq", out, 0x28, len(sdata), 0, s_d - 0x10)
    struct.pack_into("<IIqq", out, 0x38, rcap, 0, r_b - 0x38, r_v - 0x38)
    struct.pack_into("<IIq", out, 0x50, len(entries), 0, p_at - 0x50)
    struct.pack_into("<IIq", out, 0x60, len(tables), 0, t_at - 0x10)
    return bytes(out)


def test_assets_visual_and_model():
    vis = {"nodes": ["Scene Root", "Root", "HP_A"], "parents": [-1, 0, 1],
           "mats": {"Root": _mat((0, 1, 0)), "HP_A": _mat((2, 0, 0))}, "geometry": "g/a.geometry",
           "sets": {"AShape": (1, 2, 0, ["Root"]), "A_lod1Shape": (3, 4, 0, ["Root"])},
           "lods": [(10.0, ["AShape"]), (50.0, ["A_lod1Shape"])]}
    data = assets_file({"g/a.visual": 0, "g/a.model": 0, "g/a.geometry": 0}, [vis], ["g/a.visual"])
    a = assetsbin.Assets(data)
    assert a.model_visual("g/a.model") == "g/a.visual"
    v = a.visual("g/a.visual")
    assert v.geometry == "g/a.geometry" and v.nodes == vis["nodes"]
    assert np.allclose(v.node("HP_A")[3, :3], [2, 1, 0])  # the parents' translations add up
    assert v.under("HP_A", "Root") and not v.under("Root", "HP_A")
    assert [n for _e, n in v.lods] == [["AShape"], ["A_lod1Shape"]] and v.lods[1][0] == 50.0
    rs = v.render_sets["A_lod1Shape"]
    assert (rs.vertices, rs.indices, rs.skinned, rs.nodes) == (3, 4, False, ["Root"])
    assert a.visual("g/missing.visual") is None and a.model_visual("g/a.visual") is None


# ------------------------------------------------------------------------------------------ placement, config


def test_place_skinned_mirror_and_winding():
    # A set stored mirrored in z, its blend bone mirroring back (as some hulls are), on an unmirrored mount.
    mirror = np.diag([1.0, 1.0, -1.0, 1.0])
    vis = assetsbin.Visual("v", "", ["Root", "Root_BlendBone"], [-1, 0], np.array([np.eye(4), mirror]), {}, [])
    rs = assetsbin.RenderSet("S", "", 1, 2, True, ["Root_BlendBone"])
    pos = np.array([[0, 0, 1.0], [1, 0, 1], [0, 1, 1]])
    idx = np.array([[0, 1, 2]])
    p, flip = shipvisual.place(vis, rs, pos, idx, np.zeros(3, int), np.eye(4))
    assert np.allclose(p[:, 2], -1) and flip.tolist() == [True]
    # A plain set on a mirrored hard point keeps its triangles' order in the figure frame.
    rs2 = assetsbin.RenderSet("P", "", 1, 2, False, ["Root"])
    _p, flip2 = shipvisual.place(vis, rs2, pos, idx, None, np.diag([-1.0, 1, 1, 1]))
    assert flip2.tolist() == [False]


def test_config_takes_the_top_upgrades():
    ship = {
        "A_Hull": {"model": "a.model"}, "B_Hull": {"model": "b.model"},
        "AB1_Artillery": {"HP_AGM_1": {"model": "g1.model"}}, "AB2_Artillery": {"HP_AGM_1": {"model": "g2.model"}},
        "A_AirDefense": {}, "B_AirDefense": {"HP_AGA_1": {"model": "aa.model"}, "HP_AGM_1_HP_AGA_2": {"model": "aa.model"}},
        "ShipUpgradeInfo": {
            "H1": {"ucType": "_Hull", "prev": "", "components": {"hull": ["A_Hull"], "artillery": ["AB1_Artillery"],
                                                                 "airDefense": ["A_AirDefense"]}},
            "H2": {"ucType": "_Hull", "prev": "H1", "components": {"hull": ["B_Hull"], "artillery": ["AB1_Artillery"],
                                                                   "airDefense": ["B_AirDefense"]}},
            "G1": {"ucType": "_Artillery", "prev": "", "components": {"artillery": ["AB1_Artillery"]}},
            "G2": {"ucType": "_Artillery", "prev": "G1", "components": {"artillery": ["AB2_Artillery"]}},
        },
    }
    hull, comps = shipvisual.config(ship)
    assert hull["model"] == "b.model" and comps["artillery"] is ship["AB2_Artillery"]
    ms = {(m.hp, m.model, m.on) for m in shipvisual.mounts(comps)}
    assert ms == {("HP_AGM_1", "g2.model", ""), ("HP_AGA_1", "aa.model", ""), ("HP_AGA_2", "aa.model", "HP_AGM_1")}


def test_config_takes_the_part_its_hull_fits():
    """A gun module names one part per hull: the top hull's is mounted, not the first named (a hull with 14 hard
    points had the 10 guns of the older one), and the guns the reader numbers are the same."""
    guns = lambda n: {f"HP_RGM_{i}": {"model": "g.model", "rotationSpeed": (10.0,)} for i in range(1, n + 1)}
    ship = {
        "id": 7, "typeinfo": {"type": "Ship"},
        "A_Hull": {"model": "a.model"}, "B_Hull": {"model": "b.model"},
        "A1_127_50": guns(10), "B1_127_50": guns(14), "A2_152_50": guns(10), "B2_152_50": guns(14),
        "ShipUpgradeInfo": {
            "H1": {"ucType": "_Hull", "prev": "", "components": {"hull": ["A_Hull"], "artillery": ["A1_127_50", "A2_152_50"]}},
            "H2": {"ucType": "_Hull", "prev": "H1", "components": {"hull": ["B_Hull"], "artillery": ["B1_127_50", "B2_152_50"]}},
            "G1": {"ucType": "_Artillery", "prev": "", "components": {"artillery": ["A1_127_50", "B1_127_50"]}},
            "G2": {"ucType": "_Artillery", "prev": "G1", "components": {"artillery": ["A2_152_50", "B2_152_50"]}},
        },
    }
    assert shipvisual.config(ship)[1]["artillery"] is ship["B2_152_50"]
    # The parts are named by their gun here, not `B2_Artillery`: the reader has them all the same.
    assert len(params.from_table({"S": ship}).ships[7].guns[params.MAIN]) == 14


# --------------------------------------------------------------------------------------- levels and splitting


def test_chain_follows_the_game_levels():
    assert packglb.chain([5000, 2000, 900, 300]) == ([0, 1, 2], None)
    # Far: the first level after the coarse one with at least 600 triangles ...
    assert packglb.chain([5000, 2000, 500, 900, 100]) == ([0, 1, 3], None)
    # ... else the next one.
    assert packglb.chain([5000, 2000, 500, 400]) == ([0, 1, 2], None)
    # A level with more triangles than the finest is not a coarser one.
    assert packglb.chain([5000, 6000, 1000]) == ([0, 2], None)
    assert packglb.chain([100]) == ([0], None) and packglb.chain([]) == ([], None)


def test_chain_light_far_level():
    # The coarsest level from 600 to 8,000 triangles ...
    assert packglb.chain([260000, 84000, 7000, 3000, 200], 600, 8000) == ([0, 1, 3], None)
    # ... where there is none: the coarsest above 8,000, brought down to 8,000 ...
    assert packglb.chain([300000, 150000, 59000, 18000, 190], 600, 8000) == ([0, 1, 3], 8000)
    # ... and without any further level of 600 or more, the coarse one brought down.
    assert packglb.chain([300000, 150000, 300], 600, 8000) == ([0, 1, 1], 8000)
    assert packglb.chain([9000, 5000, 100], 600, 8000) == ([0, 1, 1], None)


def _strip(n: int) -> tuple[np.ndarray, np.ndarray]:
    """A strip of 2n vertices and 2(n-1) triangles."""
    x = np.arange(n, dtype=float)
    v = np.concatenate([np.stack([x, np.zeros(n), np.zeros(n)], 1), np.stack([x, np.ones(n), np.zeros(n)], 1)])
    i = np.arange(n - 1)
    f = np.concatenate([np.stack([i, i + 1, n + i], 1), np.stack([i + 1, n + i + 1, n + i], 1)])
    return v, f


def test_split_over_the_vertex_cap():
    v, f = _strip(40000)  # 80,000 vertices in one piece
    parts, cut = packglb.fit_parts({"hull": [(v, f)], "aerial": [_strip(10)]})
    assert not cut
    hulls = sorted(k for k in parts if k.startswith("hull"))
    assert hulls == ["hull", "hull.2"]
    assert all(len(parts[k][0]) <= packglb.VERT_CAP for k in parts)
    assert sum(len(parts[k][1]) for k in hulls) == len(f)
    got = np.concatenate([parts[k][0][parts[k][1]].reshape(-1, 9) for k in hulls])
    want = v[f].reshape(-1, 9)
    assert np.allclose(np.unique(got.round(3), axis=0), np.unique(want.round(3), axis=0))


def test_built_from_levels_picks_and_names():
    def level(k, tris, parts=("hull", "turret.1", "gun.1")):
        lv = shipvisual.Level(k, float(k))
        per = max(1, tris // len(parts) // 2)
        for p in parts:
            v, f = _strip(per + 1)
            lv.pieces.append(shipvisual.Piece(p, v + [0, 0, len(lv.pieces)], f, p))
        return lv

    levels = [level(0, 9000), level(1, 3000), level(2, 400, ("hull",)), level(3, 1200), level(4, 900), level(5, 60)]
    joints = {"turret.1": {"joint": "yaw", "pivot": [0, 0, 0], "rest": 0.0},
              "gun.1": {"joint": "pitch", "pivot": [1, 0, 0], "parent": "turret.1"}, "turret.9": {}}
    b = shippack.built_from_levels(levels, joints)
    assert [lod.source for lod in b.lods] == [0, 1, 4]  # far: the coarsest from 600 to 8,000 triangles
    assert not any(lod.simplified for lod in b.lods)
    assert set(b.joints) == {"turret.1", "gun.1"}
    assert packglb.part_rank("hull.2") < packglb.part_rank("aerial") < packglb.part_rank("turret.1") \
        < packglb.part_rank("gun.1") < packglb.part_rank("turret.2")


def test_far_level_simplified_part_by_part():
    def level(k, n):
        lv = shipvisual.Level(k, float(k))
        for j, p in enumerate(("hull", "aerial", "turret.1", "gun.1")):
            v, f = _strip(n if p == "hull" else n // 8)
            lv.pieces.append(shipvisual.Piece(p, v + [0, j * 2.0, 0], f, p))
        return lv

    levels = [level(0, 30000), level(1, 20000), level(2, 12000)]  # no game level of 600 to 8,000 triangles
    joints = {"turret.1": {"joint": "yaw", "pivot": [0, 0, 0], "rest": 0.0},
              "gun.1": {"joint": "pitch", "pivot": [1, 0, 0], "parent": "turret.1"}}
    b = shippack.built_from_levels(levels, joints)
    far = b.lods[2]
    assert far.source == 2 and far.simplified and not b.lods[0].simplified
    assert set(far.parts) == set(b.lods[0].parts) and set(b.joints) == set(joints)
    assert packglb.FAR_MIN <= far.tris <= packglb.FAR_MAX * 1.1


def test_cluster_keeps_pieces_and_sides():
    v, f = _strip(200)
    v = v * [1, 10, 1]
    w, g = v + [0, 0, 0.001], f.copy()  # a second piece almost on the first: never merged with it
    V = np.concatenate([v, w])
    F = np.concatenate([f, g[:, ::-1] + len(v)])
    G = np.repeat([0, 1], len(v))
    cv, cf = packglb.cluster(V, F, 3.0, G)
    assert 0 < len(cf) < len(F)
    n = np.cross(cv[cf[:, 1]] - cv[cf[:, 0]], cv[cf[:, 2]] - cv[cf[:, 0]])[:, 2]
    assert (n > 0).any() and (n < 0).any()  # both pieces left, each still facing its own way
