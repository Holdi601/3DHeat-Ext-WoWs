"""Permanent camouflages (camouflage table, the bake into the base colour, material variants) and the normal and
metal/roughness maps of the ship units. Synthetic data only."""

import io
import json
import struct

import numpy as np
import pytest
from PIL import Image

from heat3d_ext_wows import camouflage, packglb, shippack, shipvisual, textures

XML = b"""<!-- synthetic -->
<data>
	<shipgroups.xml>
		<G_1>
			<ships>	PXSB001_Alpha PXSB002_Beta	</ships>
		</G_1>
	</shipgroups.xml>
	<colorschemes.xml>
		<colorScheme>
			<name>	schemeA	</name>
			<color0>0.2140 0.2140 0.2140 1.0000</color0>
			<color1>1.0000 0.0000 0.0000 1.0000</color1>
			<color2>0.0000 1.0000 0.0000 0.5000</color2>
			<color3>0.0000 0.0000 0.0000 0.0000</color3>
		</colorScheme>
		<colorScheme>
			<name>	schemeB	</name>
			<color0>0.0 0.0 1.0 1.0</color0>
		</colorScheme>
	</colorschemes.xml>
	<Camouflages>
		<camouflage>
			<name>	camo_p	</name>
			<useColorScheme>	True	</useColorScheme>
			<targetShip>	PXSB003_Gamma	</targetShip>
			<tiled>	false	</tiled>
			<Textures>
				<Hull>	t/gamma_hull_camo.dds	</Hull>
			</Textures>
			<colorSchemes>
					schemeB
				<colorUI>0.1 0.1 0.1 1.0</colorUI>
			</colorSchemes>
		</camouflage>
		<camouflage>
			<name>	camo_p	</name>
			<useColorScheme>	True	</useColorScheme>
			<shipGroups>	G_1	</shipGroups>
			<tiled>	true	</tiled>
			<UV>
				<Tile>
					<scale>	2.0	2.0	</scale>
					<offset>	0.0	0.0	</offset>
					<rotate>	0.0	</rotate>
				</Tile>
				<Gun>
					<scale>	0.5	0.5	</scale>
					<offset>	0.0	0.0	</offset>
					<rotate>	0.0	</rotate>
				</Gun>
			</UV>
			<Textures>
				<Tile>	t/tile.dds	</Tile>
			</Textures>
			<colorSchemes>
					schemeA
				<colorUI>0.1 0.1 0.1 1.0</colorUI>
			</colorSchemes>
			<colorSchemes>
					schemeB
				<colorUI>0.1 0.1 0.1 1.0</colorUI>
			</colorSchemes>
		</camouflage>
		<camouflage>
			<name>	mat_black	</name>
			<tiled>	false	</tiled>
			<Textures>
				<Hull>	t/black.dds	</Hull>
				<Gun>	t/grey.dds	</Gun>
			</Textures>
		</camouflage>
	</Camouflages>
</data>
"""


@pytest.fixture
def camos():
    return camouflage.Camouflages(XML)


def test_camouflage_table(camos):
    assert camos.groups["G_1"] == {"PXSB001_Alpha", "PXSB002_Beta"}
    assert camos.schemes["schemeA"].shape == (4, 4) and camos.schemes["schemeB"][1].tolist() == [0, 0, 0, 0]
    own = camos.pick("camo_p", "PXSB003_Gamma")
    group = camos.pick("camo_p", "PXSB002_Beta")
    assert own.textures == {"Hull": "t/gamma_hull_camo.dds"} and not own.tiled
    assert group.tiled and group.texture("Gun") == "t/tile.dds" and group.texture("Hull") == "t/tile.dds"
    assert group.transform("Gun")[:2] == (0.5, 0.5) and group.transform("DeckHouse")[:2] == (2.0, 2.0)
    assert camos.pick("camo_p", "PXSB009_Other") is None  # neither named nor in a group: no general entry
    assert camos.pick("mat_black", "PXSB009_Other").textures["Gun"] == "t/grey.dds"  # the general entry
    assert camos.colours(group)[0].tolist() == pytest.approx([0.214, 0.214, 0.214, 1.0])  # the first scheme
    assert camos.colours(camos.pick("mat_black", "x")) is None


def test_part_categories(camos):
    assert camouflage.category("c/usa/ship/battleship/textures/A_Hull.mfm") == "Hull"
    assert camouflage.category("c/usa/ship/battleship/textures/A_DeckHouse.mfm") == "DeckHouse"
    assert camouflage.category("c/usa/ship/battleship/textures/A_Bulge.mfm") == "Bulge"
    assert camouflage.category("c/usa/gun/main/textures/G.mfm") == "Gun"
    assert camouflage.category("c/usa/radar/search/textures/R.mfm") == "Director"
    assert camouflage.category("c/common/misc/textures/F.mfm") == "Misc"
    wired = camouflage.Camo("w", textures={"Wire": "t/w.dds"})
    assert camouflage.category("c/usa/ship/battleship/textures/A_wire.mfm", "s/PBS_wire.fx", wired) == "Wire"
    assert camouflage.category("c/usa/ship/battleship/textures/A_wire.mfm", "s/PBS_wire.fx", None) == "Hull"


def test_bake_colour_index_mask_and_paint_mask():
    albedo = np.full((4, 4, 4), 128, np.uint8)
    albedo[0, 0, :3] = 64  # a darker texel keeps being darker (shade)
    camo = np.zeros((4, 4, 4), np.uint8)
    camo[..., 3] = 255
    camo[:, 2:, 0] = 255  # right half red -> colour 1
    mask = np.ones((4, 4))
    mask[3, :] = 0  # bottom row: not painted (deck, waterline)
    cols = np.array([[0.2140, 0.2140, 0.2140, 1.0], [1.0, 0.0, 0.0, 1.0], [0, 1, 0, 0.5], [0, 0, 0, 0]])
    out = camouflage.bake(albedo, mask, camo, (1.0, 1.0, 0.0, 0.0, 0.0), cols)
    assert out[3].tolist() == albedo[3].tolist()  # outside the mask: unchanged
    assert out[1, 3, 0] > 200 and out[1, 3, 1] < 20  # colour 1 = red
    left = out[1, 1, :3]
    assert abs(int(left[0]) - int(left[1])) <= 1 and 115 < left[0] < 140  # colour 0 = grey (sRGB ~128)
    assert out[0, 0, 0] < out[1, 0, 0]  # the base's own dark detail stays darker
    assert (out[..., 3] == 128).all()  # alpha kept
    # Partial cover (alpha 0.5 of colour 2) mixes; cover 0 (colour 3) leaves the base.
    camo2 = np.zeros((4, 4, 4), np.uint8)
    camo2[..., 2] = 255
    assert camouflage.bake(albedo, None, camo2, (1, 1, 0, 0, 0), cols)[1, 1].tolist() == albedo[1, 1].tolist()


def test_bake_without_scheme_paints_the_texture_colour_and_tiles():
    albedo = np.full((8, 8, 4), 128, np.uint8)
    camo = np.zeros((2, 2, 4), np.uint8)
    camo[..., 3] = 255
    camo[0, 0, :3] = 255  # a 2x2 checker of white and black
    camo[1, 1, :3] = 255
    out = camouflage.bake(albedo, None, camo, (2.0, 2.0, 0.0, 0.0, 0.0), None)
    # Scale 2: the 8 px image repeats the 2 px tile twice; nearest texel centres alternate per 2 px.
    assert out[0, 0, 0] > out[0, 2, 0] and out[0, 4, 0] == out[0, 0, 0]


def test_native_permoflage_and_its_models(camos):
    gp = {"PXSB001_Alpha": {"nativePermoflage": "PCEP1_Permo", "A_Hull": {"model": "base.model"},
                            "A_Artillery": {"HP_GM_1": {"model": "gun.model"}, "x": 1}},
          "PCEP1_Permo": {"camouflage": "camo_p", "isModifiedGeometry": True, "index": "PCEP1",
                          "hullConfig": {"A_Hull": {"model": "black.model"}},
                          "nodesConfig": {"A_Artillery": {"HP_GM_1": {"model": "black_gun.model"}}}}}
    n = camouflage.native(gp, "PXSB001_Alpha", gp["PXSB001_Alpha"], camos, {"IDS_PCEP1_PERMO": "Default"})
    assert n.key == "PCEP1_Permo" and n.camo.tiled and n.geometry and n.label == "Permanent camouflage"
    assert n.colours is not None and n.colours[1].tolist() == [1, 0, 0, 1]
    ship = camouflage.with_models(gp["PXSB001_Alpha"], n.entry)
    assert ship["A_Hull"]["model"] == "black.model" and ship["A_Artillery"]["HP_GM_1"]["model"] == "black_gun.model"
    assert gp["PXSB001_Alpha"]["A_Hull"]["model"] == "base.model"  # the parameters themselves stay
    assert camouflage.native(gp, "PCEP1_Permo", {"nativePermoflage": ""}, camos) is None
    gp["PCEP1_Permo"]["camouflage"] = ""
    assert camouflage.native(gp, "PXSB001_Alpha", gp["PXSB001_Alpha"], camos).camo is None


# --------------------------------------------------------------------------------------------- normal / MR maps


def test_normal_map_z_rebuilt_and_metal_rough_channels():
    game = np.zeros((2, 2, 4), np.uint8)
    game[..., 0], game[..., 1], game[..., 2] = 128, 128, 40  # flat; blue is not z in the game's map
    game[0, 0, :2] = (255, 128)  # tilted fully to +x
    n = textures.normal_rgb(game)
    assert n[1, 1].tolist() == [128, 128, 255] and n[0, 0, 0] == 255 and n[0, 0, 2] < 140
    mg = np.zeros((2, 2, 4), np.uint8)
    mg[..., 0], mg[..., 1], mg[..., 2] = 200, 30, 255  # gloss, metal, camouflage mask
    ao = np.full((4, 4, 4), 90, np.uint8)
    mr = textures.metal_rough_rgb(mg, ao)
    assert mr[0, 0].tolist() == [90, 55, 30]
    assert textures.metal_rough_rgb(mg)[0, 0].tolist() == [255, 55, 30]


# ----------------------------------------------------------------------------------- paint, variants, unit file


def _dds(side: int, colour) -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", (side, side), colour).save(out, "DDS")
    return out.getvalue()


class _FakePackages:
    def __init__(self, files):
        self.data = files
        self.files = {k: None for k in files}

    def read(self, path):
        return self.data[path]


def _strip(n: int):
    x = np.arange(n, dtype=float)
    v = np.concatenate([np.stack([x, np.zeros(n), np.zeros(n)], 1), np.stack([x, np.ones(n), np.zeros(n)], 1)])
    i = np.arange(n - 1)
    f = np.concatenate([np.stack([i, i + 1, n + i], 1), np.stack([i + 1, n + i + 1, n + i], 1)])
    return v, f


def _read_glb(path):
    b = path.read_bytes()
    (jl,) = struct.unpack_from("<I", b, 12)
    return json.loads(b[20:20 + jl])


def test_paint_variants_and_maps_into_the_unit_file(tmp_path, camos):
    pk = _FakePackages({"t/hull_a.dds": _dds(32, (120, 120, 120, 255)), "t/hull_mg.dds": _dds(32, (200, 0, 255, 255)),
                        "t/hull_n.dds": _dds(32, (128, 128, 0, 255)), "t/hull_ao.dds": _dds(32, (100, 100, 100, 255)),
                        "t/glass_a.dds": _dds(8, (10, 10, 10, 40)), "t/tile.dds": _dds(4, (255, 0, 0, 255))})
    tex = textures.Textures(pk, None)
    tex.materials = {
        "c/x/ship/b/textures/H.mfm": textures.Material("c/x/ship/b/textures/H.mfm", "s/ship_material.fx", {
            "diffuseMap": "t/hull_a.dds", "metallicGlossMap": "t/hull_mg.dds", "normalMap": "t/hull_n.dds",
            "ambientOcclusionMap": "t/hull_ao.dds"}),
        "c/common/textures/G.mfm": textures.Material("c/common/textures/G.mfm", "s/glass_material.fx",
                                                     {"diffuseMap": "t/glass_a.dds"})}
    camo = camos.pick("camo_p", "PXSB001_Alpha")
    look = camouflage.Look(tex, camo, camos.colours(camo), "PCEP1_Permo", {"label": "Permanent camouflage",
                                                                           "source": "permanent"})
    lv = shipvisual.Level(0, 0.0)
    v, f = _strip(60)
    uv = np.stack([v[:, 0] / 60, v[:, 1]], 1).astype(np.float32)
    lv.pieces.append(shipvisual.Piece("hull", v, f, "h", uv, "c/x/ship/b/textures/H.mfm"))
    lv.pieces.append(shipvisual.Piece("hull", v + [0, 3, 0], f, "g", uv, "c/common/textures/G.mfm"))
    paint = textures.Paint(tex, [look])
    built = shippack.built_from_levels([lv], {}, paint)
    assert [x["name"] for x in built.variants] == ["PCEP1_Permo", "base"]
    assert built.variants[0]["extras"]["default"] and built.variants[1]["extras"]["source"] == "default"
    hull, glass = built.materials
    assert "alt" in hull and "alt" not in glass and paint.facts["repainted"] == 1
    assert hull["normal"] is not None and hull["mr"] is not None and hull["occlusion"]
    assert hull["roughness"] == pytest.approx(1 - 200 / 255, abs=0.01) and hull["metallic"] == 0.0
    assert "normal" not in glass and "mr" not in glass
    # The default look is the camouflage (red over the painted mask), COLOR_0 follows it.
    assert built.lods[0].attrs["hull"]["col"][0, 0] > 200
    p = tmp_path / "u.glb"
    packglb.write_unit_glb(p, built, {"unit": "u"}, {"version": shippack.UNIT_VERSION})
    g = _read_glb(p)
    assert g["extensionsUsed"] == ["KHR_materials_variants"] and "extensionsRequired" not in g
    assert [x["name"] for x in g["extensions"]["KHR_materials_variants"]["variants"]] == ["PCEP1_Permo", "base"]
    nodes = {n["name"]: n for n in g["nodes"]}

    def prims(lod):
        out = []
        for c in nodes[lod]["children"]:
            if "mesh" in g["nodes"][c]:
                out += g["meshes"][g["nodes"][c]["mesh"]]["primitives"]
        return out

    for lod in ("lod0", "lod1", "lod2"):
        mapped = [q for q in prims(lod) if "extensions" in q]
        assert mapped, lod
        for q in mapped:
            maps = q["extensions"]["KHR_materials_variants"]["mappings"]
            by_variant = {vi: m["material"] for m in maps for vi in m["variants"]}
            assert by_variant[0] == q["material"] and by_variant[1] != q["material"]
        used = {q["material"] for q in prims(lod)} | {m["material"] for q in mapped
                                                       for m in q["extensions"]["KHR_materials_variants"]["mappings"]}
        with_maps = [g["materials"][m] for m in used if "normalTexture" in g["materials"][m]]
        assert bool(with_maps) == (lod == "lod0")  # normal/MR images on the finest level only
    m0 = g["materials"][next(q for q in prims("lod0") if "extensions" in q)["material"]]
    assert m0["pbrMetallicRoughness"]["metallicRoughnessTexture"]["index"] == m0["occlusionTexture"]["index"]
    assert m0["pbrMetallicRoughness"]["roughnessFactor"] == 1.0
    assert all(i["mimeType"] in ("image/jpeg", "image/png") for i in g["images"])


def test_paint_without_looks_has_no_variants():
    pk = _FakePackages({"t/a_a.dds": _dds(16, (90, 90, 90, 255))})
    tex = textures.Textures(pk, None)
    tex.materials = {"m/a.mfm": textures.Material("m/a.mfm", "s/ship_material.fx", {"diffuseMap": "t/a_a.dds"})}
    lv = shipvisual.Level(0, 0.0)
    v, f = _strip(20)
    lv.pieces.append(shipvisual.Piece("hull", v, f, "a", np.zeros((len(v), 2), np.float32), "m/a.mfm"))
    paint = textures.Paint(tex)
    built = shippack.built_from_levels([lv], {}, paint)
    assert built.variants == [] and "alt" not in built.materials[0] and "variants" not in paint.facts
    assert "normal" not in built.materials[0] and "roughness" not in built.materials[0]
