"""
World of Warships' asset database (`content/assets.bin`): what the game's `.model` and `.visual` files hold, packed
into one file. Read here: the path tree, the string table, which prototype each path is, and the model and visual
prototypes (a visual's skeleton, render sets and levels of detail).

Layout (little-endian; every pointer is a signed 64-bit offset from the start of the structure it is in):

- 16 bytes: magic `BWDB` (stored `BDWB`), version, checksum, header size.
- At 0x10 the strings: a hash map (capacity, buckets of {u32 id, u32 flags}, then a u32 value per bucket: the
  string's offset) and the string data (size, pointer). A name in a prototype is its 32-bit id.
- At 0x38 the path -> prototype map: capacity, buckets of {u64 path id, u32, u32 flags}, a u32 value per bucket:
  the prototype's index << 8 | its table << 2.
- At 0x50 the paths: count, pointer to {u64 id, u64 parent id, u32 name length, u32, pointer to the name} each.
- At 0x60 the prototype tables: count, pointer to {u32 magic, u32 checksum, u32 size, u32, pointer}; each table
  starts with {u32 count, u32, pointer to the records}. Table 1 holds visuals (112-byte records), table 3 models
  (40 bytes; the first 8 the visual's path id).

A visual: its skeleton (node count, then pointers to two name-map arrays, the node names, a 4x4 float matrix per
node and a u16 parent per node), the path id of its `.geometry`, flags, the render-set count, the LOD count, its box,
then pointers to the render sets (40 bytes: name, material name, vertex and index mapping ids into the geometry, the
material file's path id, skinned flag, node count, pointer to the node names) and the LODs (16 bytes: distance,
shadow flag, render-set count, pointer to the render-set names). Matrices are row-vector (translation in the last
row), in the game's model frame (x to starboard, y up, z to the bow).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

import numpy as np

VISUAL_TABLE, MODEL_TABLE = 1, 3
VISUAL_SIZE, MODEL_SIZE = 112, 40


@dataclass
class RenderSet:
    name: str
    material: str
    vertices: int  # vertex mapping id in the geometry
    indices: int  # index mapping id in the geometry
    skinned: bool
    nodes: list[str]  # the node it hangs on (one), or the bone palette of a skinned set
    mfm: str = ""  # the material file's path (`.mfm`), "" where the database has none


@dataclass
class Visual:
    path: str
    geometry: str
    nodes: list[str]
    parents: list[int]
    local: np.ndarray  # (n, 4, 4) row-vector
    render_sets: dict[str, RenderSet]
    lods: list[tuple[float, list[str]]]  # (distance, render-set names), finest first
    world: np.ndarray = field(init=False)

    def __post_init__(self):
        world = np.array(self.local, np.float64)
        done = [False] * len(self.nodes)

        def solve(i: int) -> np.ndarray:
            if not done[i]:
                p = self.parents[i]
                if 0 <= p < len(self.nodes) and p != i:
                    world[i] = self.local[i] @ solve(p)
                done[i] = True
            return world[i]

        for i in range(len(self.nodes)):
            solve(i)
        self.world = world

    def node(self, name: str) -> np.ndarray | None:
        """A node's matrix in the visual's frame (row-vector), or None."""
        try:
            return self.world[self.nodes.index(name)]
        except ValueError:
            return None

    def under(self, name: str, ancestor: str) -> bool:
        """Whether node `name` is `ancestor` or hangs below it."""
        try:
            i = self.nodes.index(name)
        except ValueError:
            return False
        seen = 0
        while 0 <= i < len(self.nodes) and seen < len(self.nodes):
            if self.nodes[i] == ancestor:
                return True
            i = self.parents[i]
            seen += 1
        return False


class Assets:
    def __init__(self, data: bytes):
        self.b = b = data
        if b[:4] != b"BDWB":
            raise ValueError("not an asset database (assets.bin)")
        s0 = 0x10
        cap, _, bp, vp = struct.unpack_from("<IIqq", b, s0)
        _size, _, dp = struct.unpack_from("<IIq", b, s0 + 24)
        bk = np.frombuffer(b, [("k", "<u4"), ("f", "<u4")], cap, s0 + bp)
        vals = np.frombuffer(b, "<u4", cap, s0 + vp)
        occ = (bk["f"] & 0x80000000) != 0
        self._sdata = s0 + dp
        self._strings = dict(zip(bk["k"][occ].tolist(), vals[occ].tolist()))
        self._names: dict[int, str] = {}
        r0 = 0x38
        cap, _, bp, vp = struct.unpack_from("<IIqq", b, r0)
        bk = np.frombuffer(b, [("k", "<u8"), ("v", "<u4"), ("f", "<u4")], cap, r0 + bp)
        vals = np.frombuffer(b, "<u4", cap, r0 + vp)
        occ = (bk["f"] & 0x80000000) != 0
        self._proto = dict(zip(bk["k"][occ].tolist(), vals[occ].tolist()))
        n, _, pp = struct.unpack_from("<IIq", b, 0x50)
        p0 = 0x50 + pp
        ent = np.frombuffer(b, [("s", "<u8"), ("p", "<u8"), ("n", "<u4"), ("x", "<u4"), ("o", "<i8")], n, p0)
        raw: dict[int, tuple[str, int]] = {}
        for i, (sid, par, ln, _x, o) in enumerate(ent.tolist()):
            at = p0 + 32 * i + 16 + o
            raw[sid] = (b[at:at + ln].split(b"\0")[0].decode("utf-8", "replace"), par)
        full: dict[int, str] = {}
        for sid in raw:
            chain, cur = [], sid
            while cur in raw and cur not in full and len(chain) < 64:
                chain.append(cur)
                cur = raw[cur][1]
            base = full.get(cur, "")
            for c in reversed(chain):
                base = f"{base}/{raw[c][0]}" if base else raw[c][0]
                full[c] = base
        self.path_of = full
        self.id_of = {v: k for k, v in full.items()}
        n, _, dp = struct.unpack_from("<IIq", b, 0x60)
        tables = None
        for base in (0x60 + dp, 0x10 + dp):  # the table list's pointer is from 0x10 in the builds seen
            if 0 < base and base + 24 * n <= len(b) and struct.unpack_from("<q", b, base + 16)[0] == 24 * n:
                tables = base
                break
        if tables is None:
            raise ValueError("asset database: prototype tables not found")
        self.tables = []
        for k in range(n):
            o = tables + 24 * k
            magic, _c, _sz, _x, p = struct.unpack_from("<IIIIq", b, o)
            cnt, _, rp = struct.unpack_from("<IIq", b, o + p)
            self.tables.append((magic, o + p + rp, cnt))
        self._visuals: dict[str, Visual | None] = {}

    def name(self, sid: int) -> str:
        if sid not in self._names:
            o = self._strings.get(sid)
            if o is None:
                self._names[sid] = f"#{sid:08x}"
            else:
                a = self._sdata + o
                self._names[sid] = self.b[a:self.b.index(b"\0", a)].decode("utf-8", "replace")
        return self._names[sid]

    def prototype(self, path: str) -> tuple[int, int] | None:
        """(table, index) of the prototype a path is, or None."""
        pid = self.id_of.get(path)
        v = self._proto.get(pid) if pid is not None else None
        return None if v is None else ((v >> 2) & 0x3F, v >> 8)

    def model_visual(self, model_path: str) -> str | None:
        """The `.visual` a `.model` shows."""
        got = self.prototype(model_path)
        if got is None or got[0] != MODEL_TABLE:
            return None
        _m, base, cnt = self.tables[MODEL_TABLE]
        if got[1] >= cnt:
            return None
        (vid,) = struct.unpack_from("<Q", self.b, base + MODEL_SIZE * got[1])
        return self.path_of.get(vid)

    def visual(self, path: str) -> Visual | None:
        if path not in self._visuals:
            got = self.prototype(path)
            self._visuals[path] = self._read_visual(path, got[1]) if got and got[0] == VISUAL_TABLE else None
        return self._visuals[path]

    def _read_visual(self, path: str, index: int) -> Visual | None:
        _m, base, cnt = self.tables[VISUAL_TABLE]
        if index >= cnt:
            return None
        return self.read_visual_at(self.b, base + VISUAL_SIZE * index, path)

    def read_visual_at(self, b: bytes, r: int, path: str, geometry: str | None = None) -> Visual | None:
        """A visual prototype at `r` of `b` (this database, or a map's own `models.bin`, whose names and material
        paths are this database's); `geometry` names its geometry file where the record's id is not a path here."""
        nn, _, _pnm, _pnn, pni, pmx, ppar = struct.unpack_from("<IIqqqqq", b, r)
        names = [self.name(x) for x in struct.unpack_from(f"<{nn}I", b, r + pni)] if nn else []
        mats = np.frombuffer(b, "<f4", 16 * nn, r + pmx).reshape(nn, 4, 4).astype(np.float64) if nn else np.zeros((0, 4, 4))
        parents = list(struct.unpack_from(f"<{nn}H", b, r + ppar)) if nn else []
        parents = [p if p != 0xFFFF else -1 for p in parents]
        (geo,) = struct.unpack_from("<Q", b, r + 48)
        _uw, _aw, nrs, nl = struct.unpack_from("<BBHB", b, r + 56)
        prs, pl = struct.unpack_from("<qq", b, r + 96)
        sets: dict[str, RenderSet] = {}
        for i in range(nrs):
            o = r + prs + 40 * i
            nm, mat, vm, im, mfm, sk, nnode, _a, _b, pnodes = struct.unpack_from("<IIIIQBBHIq", b, o)
            nodes = [self.name(x) for x in struct.unpack_from(f"<{nnode}I", b, o + pnodes)] if nnode else []
            rs = RenderSet(self.name(nm), self.name(mat), vm, im, bool(sk), nodes, self.path_of.get(mfm, ""))
            sets[rs.name] = rs
        lods = []
        for i in range(nl):
            o = r + pl + 16 * i
            ext, _cs, _p, n, pn = struct.unpack_from("<fBBHq", b, o)
            lods.append((float(ext), [self.name(x) for x in struct.unpack_from(f"<{n}I", b, o + pn)] if n else []))
        return Visual(path, self.path_of.get(geo, "") if geometry is None else geometry, names, parents, mats, sets, lods)
