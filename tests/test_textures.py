"""Materials and base-colour textures of the drawn ship models: the material prototype layout, texture coordinates,
DDS level choice, the per-material primitives and embedded images of a unit file. Synthetic data only."""

import io
import json
import struct

import numpy as np
import pytest
from PIL import Image

from heat3d_ext_wows import geometry, packglb, shippack, shipvisual, textures

# ------------------------------------------------------------------------------------------- material records


class _FakeAssets:
    """What `textures.read_material` reads of an asset database: one material record and its names."""

    def __init__(self, record: bytes, names: dict[int, str], paths: dict[int, str]):
        self.b = bytes(16) + record
        self.tables = [(0, 16, 1)]
        self._names = names
        self.path_of = paths

    def prototype(self, path):
        return (0, 0) if path == "m/a.mfm" else None

    def name(self, sid):
        return self._names.get(sid, f"#{sid:08x}")


def material_record(props: list[tuple[str, int, object]], fx: int) -> tuple[bytes, dict[int, str]]:
    """A 120-byte material record and its trailing data: properties (name, type, value), pointers from the record's
    start, a value array per type."""
    names = {0x100 + i: n for i, (n, _t, _v) in enumerate(props)}
    by_type: dict[int, list] = {}
    ids = []
    for _n, t, v in props:
        ids.append(t | (len(by_type.setdefault(t, [])) << 4))
        by_type[t].append(v)
    tail = bytearray()
    ptrs = [0] * 10

    def at(blob: bytes) -> int:
        o = 120 + len(tail)
        tail.extend(blob)
        return o

    ptrs[0] = at(struct.pack(f"<{len(props)}I", *names))
    ptrs[1] = at(struct.pack(f"<{len(props)}H", *ids))
    for t, vals in by_type.items():
        _size, fmt = textures._SIZES[t]
        ptrs[2 + t] = at(b"".join(struct.pack(fmt, *(v if isinstance(v, (list, tuple)) else [v])) for v in vals))
    head = struct.pack("<H", len(props)) + bytes(14)
    rec = head + struct.pack("<11q", *ptrs, 0) + struct.pack("<QQ", fx, 0)
    assert len(rec) == 120
    return rec + bytes(tail), names


def test_read_material_props_and_flags():
    rec, names = material_record([("diffuseMap", textures.TEXTURE, 0x77), ("alphaTestEnable", textures.BOOL, True),
                                  ("alphaReference", textures.INT, 100), ("g_detailScaleU", textures.FLOAT, 2.5),
                                  ("maskColor1", textures.VEC4, (1.0, 0.5, 0.25, 1.0))], 0x99)
    a = _FakeAssets(rec, names, {0x77: "t/a_a.dds", 0x99: "shaders/materials/pbs/ship_material.fx"})
    m = textures.read_material(a, "m/a.mfm")
    assert m.diffuse == "t/a_a.dds" and m.fx.endswith("ship_material.fx")
    assert m.props["g_detailScaleU"] == 2.5 and m.props["maskColor1"] == [1.0, 0.5, 0.25, 1.0]
    assert m.alpha_test and m.cutoff == round(100 / 255, 3) and m.double_sided and not m.wire
    assert textures.read_material(a, "m/other.mfm") is None


def test_material_kinds_from_the_shader():
    def mat(fx, **props):
        return textures.Material("m.mfm", fx, props)

    assert mat("shaders/std_effects/PBS_wire.fx").wire and mat("shaders/std_effects/PBS_wire.fx").double_sided
    assert mat("shaders/std_effects/grid_alpha.fx").alpha_test
    assert mat("shaders/materials/pbs/glass_material.fx").glass
    assert mat("shaders/materials/pbs/ship_emissive_material.fx").emissive
    plain = mat("shaders/materials/pbs/ship_material.fx")
    assert not (plain.alpha_test or plain.double_sided or plain.glass) and plain.cutoff == 0.5
    assert mat("x.fx", doubleSided=True).double_sided


# ---------------------------------------------------------------------------------------- texture coordinates


def test_geometry_uv_half_floats_moved_back():
    pos = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], float)
    stored = np.array([[-0.5, 0.5], [0.25, 1.0], [0.5, 1.5]], np.float16)  # as the game stores 0..1
    raw = np.zeros((3, 20), np.uint8)
    raw[:, :12] = pos.astype("<f4").view(np.uint8).reshape(-1, 12)
    raw[:, 16:20] = stored.view(np.uint8).reshape(-1, 4)
    g = geometry.Geometry.__new__(geometry.Geometry)
    g.vmaps = {1: (0, 0, 3)}
    g.vbufs = [geometry.Buffer(0, 60, 20, "set3/xyznuvpc")]
    g._v = {0: raw}
    assert np.allclose(g.uv(1), [[0, 0], [0.75, 0.5], [1, 1]])
    g.vbufs[0].format = "set3/xyznpc"
    assert g.uv(1) is None


# ---------------------------------------------------------------------------------------------------- images


def _dds(side: int, colour=(200, 100, 50, 255)) -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", (side, side), colour).save(out, "DDS")
    return out.getvalue()


class _FakePackages:
    def __init__(self, files: dict[str, bytes]):
        self.data = files
        self.files = {k: None for k in files}
        self.reads = []

    def read(self, path):
        self.reads.append(path)
        return self.data[path]


@pytest.fixture
def tex():
    pk = _FakePackages({"t/a_a.dds": _dds(64), "t/a_a.dd1": _dds(128), "t/a_a.dd0": _dds(256),
                        "t/b_a.dds": _dds(32, (10, 20, 30, 0)), "t/bad_a.dds": b"DDS " + bytes(60)})
    return textures.Textures(pk, None)


def test_dds_level_picked_by_size(tex):
    assert tex.image("t/a_a.dds", 128).shape == (128, 128, 4)  # .dd1: twice the .dds
    assert tex.pk.reads[-1] == "t/a_a.dd1"
    assert tex.image("t/a_a.dds", 1024).shape == (256, 256, 4)  # .dd0: the largest
    assert tex.image("t/a_a.dds", 40).shape == (40, 40, 4)  # the .dds scaled down
    assert tex.image("t/missing_a.dds", 64) is None and tex.failed["t/missing_a.dds"] == "not in the install"
    assert tex.image("t/bad_a.dds", 64) is None and "t/bad_a.dds" in tex.failed


def test_encoded_jpeg_or_png(tex):
    jpg = tex.encoded("t/a_a.dds", 64, False)
    png = tex.encoded("t/b_a.dds", 64, True)
    assert jpg[:2] == b"\xff\xd8" and png[:4] == b"\x89PNG"
    assert Image.open(io.BytesIO(png)).mode == "RGBA"
    assert tuple(textures.average(tex.image("t/a_a.dds", 64), False)[:3]) == (200, 100, 50)


def test_sample_takes_the_colour_of_the_place():
    img = np.zeros((64, 64, 4), np.uint8)
    img[:, :32] = [255, 0, 0, 255]
    img[:, 32:] = [0, 0, 255, 255]
    col = textures.sample(img, np.array([[0.1, 0.5], [0.9, 0.5], [1.1, 0.5]], np.float32))
    assert col[0].tolist() == [255, 0, 0, 255] and col[1].tolist() == [0, 0, 255, 255] and col[2][0] == 255


# --------------------------------------------------------------------------------------- parts and unit files


def _quad(x0=0.0):
    v = np.array([[x0, 0, 0], [x0 + 1, 0, 0], [x0 + 1, 1, 0], [x0, 1, 0]], float)
    f = np.array([[0, 1, 2], [0, 2, 3]])
    return v, f


def test_fit_parts_keeps_texture_seams_and_materials():
    v, f = _quad()
    # Two pieces sharing an edge: same place, other texture coordinates (a seam) -> not welded.
    a1 = {"uv": np.array([[0, 0], [1, 0], [1, 1], [0, 1]], np.float32), "col": np.full((4, 4), 9, np.uint8), "mat": 0}
    v2, f2 = _quad(1.0)
    a2 = {"uv": np.array([[0.5, 0], [1, 0], [1, 1], [0.5, 1]], np.float32), "col": np.full((4, 4), 7, np.uint8),
          "mat": 1}
    attrs = {}
    parts, cut = packglb.fit_parts({"hull": [(v, f, a1), (v2, f2, a2)]}, attrs=attrs)
    pv, pf = parts["hull"]
    a = attrs["hull"]
    assert not cut and len(pv) == 8 and len(a["uv"]) == 8 and len(a["col"]) == 8
    assert a["mat"].tolist() == [0, 0, 1, 1] and not a["flat"].any()
    # Each triangle's corners keep their own texture coordinates.
    got = {tuple(np.round(np.r_[pv[i], a["uv"][i]], 3)) for i in pf.reshape(-1)}
    assert (1.0, 0.0, 0.0, 0.5, 0.0) in got and (1.0, 0.0, 0.0, 1.0, 0.0) in got


def test_fit_parts_splits_with_attrs_aligned():
    v, f = _strip(40000)
    uv = (v[:, :2] / [40000, 1]).astype(np.float32)
    col = np.zeros((len(v), 4), np.uint8)
    col[:, 0] = np.arange(len(v)) % 251
    attrs = {}
    parts, _cut = packglb.fit_parts({"hull": [(v, f, {"uv": uv, "col": col, "mat": 3})]}, attrs=attrs)
    assert sorted(parts) == ["hull", "hull.2"]
    for k in parts:
        pv, _pf = parts[k]
        a = attrs[k]
        assert len(a["uv"]) == len(pv) == len(a["col"]) and (a["mat"] == 3).all()
        assert np.allclose(a["uv"][:, 0] * 40000, pv[:, 0], atol=0.05)


def _strip(n: int) -> tuple[np.ndarray, np.ndarray]:
    x = np.arange(n, dtype=float)
    v = np.concatenate([np.stack([x, np.zeros(n), np.zeros(n)], 1), np.stack([x, np.ones(n), np.zeros(n)], 1)])
    i = np.arange(n - 1)
    f = np.concatenate([np.stack([i, i + 1, n + i], 1), np.stack([i + 1, n + i + 1, n + i], 1)])
    return v, f


def _read_glb(path):
    b = path.read_bytes()
    (jl,) = struct.unpack_from("<I", b, 12)
    return json.loads(b[20:20 + jl]), b[20 + jl + 8:]


def test_unit_file_with_materials(tmp_path):
    v, f = _quad()
    v2, f2 = _quad(2.0)
    uv = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], np.float32)
    col = np.full((4, 4), 128, np.uint8)
    attrs = {}
    parts, _ = packglb.fit_parts({"hull": [(v, f, {"uv": uv, "col": col, "mat": 0}),
                                           (v2, f2, {"uv": None, "col": col, "mat": 1})]}, attrs=attrs)
    built = packglb.Built([packglb.Lod(parts, 4, False, 0, attrs)])
    jpg = io.BytesIO()
    Image.new("RGB", (8, 8), (1, 2, 3)).save(jpg, "JPEG")
    built.images = [(jpg.getvalue(), "image/jpeg")]
    built.materials = [{"name": "hull", "image": 0, "alpha": "MASK", "cutoff": 0.4, "double": True, "kind": "",
                        "factor": [1, 1, 1, 1]},
                       {"name": "rail", "image": 0, "alpha": "OPAQUE", "cutoff": 0.5, "double": False, "kind": "glass",
                        "factor": [1, 1, 1, 1]}]
    p = tmp_path / "u.glb"
    packglb.write_unit_glb(p, built, {"unit": "u"}, {"version": 2})
    g, binb = _read_glb(p)
    prims = g["meshes"][0]["primitives"]
    assert len(prims) == 2
    tex_prim = next(q for q in prims if "TEXCOORD_0" in q["attributes"])
    flat_prim = next(q for q in prims if "TEXCOORD_0" not in q["attributes"])
    assert all("COLOR_0" in q["attributes"] for q in prims)
    m0, m1 = g["materials"][tex_prim["material"]], g["materials"][flat_prim["material"]]
    assert m0["alphaMode"] == "MASK" and m0["alphaCutoff"] == 0.4 and m0["doubleSided"]
    assert m0["pbrMetallicRoughness"]["baseColorTexture"]["index"] == 0
    assert "baseColorTexture" not in m1["pbrMetallicRoughness"] and m1["extras"] == {"kind": "glass"}
    col_acc = g["accessors"][tex_prim["attributes"]["COLOR_0"]]
    assert col_acc["componentType"] == 5121 and col_acc["normalized"] and col_acc["type"] == "VEC4"
    img = g["images"][0]
    view = g["bufferViews"][img["bufferView"]]
    assert img["mimeType"] == "image/jpeg" and "target" not in view
    assert binb[view["byteOffset"]:view["byteOffset"] + view["byteLength"]] == built.images[0][0]
    assert g["samplers"][0]["wrapS"] == 10497 and g["textures"] == [{"sampler": 0, "source": 0}]


def test_unit_file_without_materials_is_as_before(tmp_path):
    v, f = _quad()
    built = packglb.Built([packglb.Lod({"hull": (v.astype(np.float32), f)}, 2)])
    p = tmp_path / "u.glb"
    packglb.write_unit_glb(p, built, {"unit": "u"}, {"version": 1})
    g, _ = _read_glb(p)
    assert "materials" not in g and "images" not in g
    assert list(g["meshes"][0]["primitives"][0]["attributes"]) == ["POSITION"]


def test_paint_halves_the_densest_image_to_fit(monkeypatch):
    pk = _FakePackages({"t/big_a.dds": _dds(256, (90, 90, 90, 255)), "t/small_a.dds": _dds(256, (50, 60, 70, 255))})
    tex = textures.Textures(pk, None)
    tex.materials = {"m/big.mfm": textures.Material("m/big.mfm", "ship_material.fx", {"diffuseMap": "t/big_a.dds"}),
                     "m/small.mfm": textures.Material("m/small.mfm", "ship_material.fx",
                                                      {"diffuseMap": "t/small_a.dds"})}
    paint = textures.Paint(tex)
    big_v, f = _quad()
    a = paint.attrs(big_v * 100, f, np.zeros((4, 2), np.float32), "m/big.mfm", finest=True)  # 10,000 m^2
    paint.attrs(big_v, f, None, "m/small.mfm", finest=True)  # 1 m^2: the most pixels per m^2
    assert a["mat"] == 0 and a["col"].shape == (4, 4)
    sizes = {k: len(tex.encoded(k, 256, False)) for k in ("t/big_a.dds", "t/small_a.dds")}
    monkeypatch.setattr(textures, "BUDGET", sum(sizes.values()) - 1)
    mats, images, facts = paint.finish()
    assert facts["images"] == 2 and facts["unreadable"] == 0
    dims = [Image.open(io.BytesIO(d)).size for d, _m in images]
    assert dims[mats[0]["image"]] == (256, 256) and dims[mats[1]["image"]] == (128, 128)
    assert all(m["alpha"] == "OPAQUE" for m in mats)


def test_built_from_levels_with_paint():
    pk = _FakePackages({"t/a_a.dds": _dds(16)})
    tex = textures.Textures(pk, None)
    tex.materials = {"m/a.mfm": textures.Material("m/a.mfm", "PBS_ship.fx", {"diffuseMap": "t/a_a.dds"})}
    lv = shipvisual.Level(0, 0.0)
    v, f = _strip(50)
    lv.pieces.append(shipvisual.Piece("hull", v, f, "a", np.zeros((len(v), 2), np.float32), "m/a.mfm"))
    lv.pieces.append(shipvisual.Piece("aerial", v + [0, 5, 0], f, "w", None, "m/none.mfm"))
    paint = textures.Paint(tex)
    b = shippack.built_from_levels([lv], {}, paint)
    assert len(b.materials) == 1 and len(b.images) == 1 and paint.facts["materials"] == 1
    hull = b.lods[0].attrs["hull"]
    assert (hull["mat"] == 0).all() and hull["uv"] is not None
    assert (b.lods[0].attrs["aerial"]["mat"] == -1).all()
    # The levels made from the finest one keep the material, in its colour.
    assert all("hull" in lod.attrs and (lod.attrs["hull"]["mat"] == 0).all() for lod in b.lods)
