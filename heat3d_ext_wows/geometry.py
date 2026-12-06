"""
A model's drawn geometry from its `.geometry` file (the armour model in the same file is read by `armour`).

Header: six u32 counts (vertex buffers, index buffers, vertex mappings, index mappings, collision models, armour
models), then six u64 offsets in the order vertex mappings, index mappings, vertex buffers, index buffers,
collision models, armour models.

- A mapping (16 bytes): u32 id (a render set's `vertices` / `indices` id), u16 buffer, u16, u32 first item, u32
  item count. Indices count from the mapping's first vertex.
- A vertex buffer (32 bytes): pointer to its data, the vertex format's name (u32 length, u32, pointer: e.g.
  `set3/xyznuvtbpc`), u32 byte size, u16 stride, u8 skinned, u8 bumped. An index buffer (16 bytes): pointer, u32
  byte size, u16, u16 index size. Pointers count from the record's start (a name's from its own field).
- A buffer's data: `ENCD`, u32 item count, then meshoptimizer's vertex or index codec (`meshopt`).

Vertices start with the position (three floats), then the packed normal (4 bytes) and the texture coordinate (two
half floats, v down as in glTF, stored moved by (-0.5, +0.5); `xyznuv...` formats). A skinned vertex (`...iiiww...`) holds three bone bytes after the
normal and the texture coordinate (each the palette index times 3) and two weights.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

import numpy as np

from . import meshopt


#: The texture coordinates are stored moved by half the texture (an atlas spans u -0.5..0.5, v 0.5..1.5, which
#: half floats hold more finely than 0..1); this puts them back.
UV_OFFSET = np.array([0.5, -0.5], np.float32)


@dataclass
class Buffer:
    at: int
    size: int
    stride: int = 0
    format: str = ""
    skinned: bool = False
    index_size: int = 2


class Geometry:
    def __init__(self, data: bytes):
        self.b = b = data
        nvb, nib, nvm, nim, _ncol, _narm = struct.unpack_from("<6I", b, 0)
        ovm, oim, ovb, oib, _ocol, _oarm = struct.unpack_from("<6Q", b, 24)
        self.vmaps = {}
        self.imaps = {}
        for i in range(nvm):
            mid, buf, _td, off, cnt = struct.unpack_from("<IHHII", b, ovm + 16 * i)
            self.vmaps[mid] = (buf, off, cnt)
        for i in range(nim):
            mid, buf, _td, off, cnt = struct.unpack_from("<IHHII", b, oim + 16 * i)
            self.imaps[mid] = (buf, off, cnt)
        self.vbufs = []
        for i in range(nvb):
            o = ovb + 32 * i
            dp, nl, _x, npp, size, stride, sk, _bm = struct.unpack_from("<qIIqIHBB", b, o)
            name = b[o + 8 + npp:o + 8 + npp + nl].split(b"\0")[0].decode("ascii", "replace")
            self.vbufs.append(Buffer(o + dp, size, stride, name, bool(sk)))
        self.ibufs = []
        for i in range(nib):
            o = oib + 16 * i
            dp, size, _r, isz = struct.unpack_from("<qIHH", b, o)
            self.ibufs.append(Buffer(o + dp, size, index_size=isz))
        self._v: dict[int, np.ndarray] = {}
        self._i: dict[int, np.ndarray] = {}

    def _vertices(self, k: int) -> np.ndarray:
        if k not in self._v:
            buf = self.vbufs[k]
            raw = self.b[buf.at:buf.at + buf.size]
            if raw[:4] == b"ENCD":
                (n,) = struct.unpack_from("<I", raw, 4)
                self._v[k] = meshopt.decode_vertex_buffer(raw[8:], n, buf.stride)
            else:
                self._v[k] = np.frombuffer(raw, np.uint8).reshape(-1, buf.stride)
        return self._v[k]

    def _indices(self, k: int) -> np.ndarray:
        if k not in self._i:
            buf = self.ibufs[k]
            raw = self.b[buf.at:buf.at + buf.size]
            if raw[:4] == b"ENCD":
                (n,) = struct.unpack_from("<I", raw, 4)
                self._i[k] = meshopt.decode_index_buffer(raw[8:], n).reshape(-1)
            else:
                self._i[k] = np.frombuffer(raw, np.uint16 if buf.index_size == 2 else np.uint32).astype(np.uint32)
        return self._i[k]

    def has(self, vertices: int, indices: int) -> bool:
        return vertices in self.vmaps and indices in self.imaps

    def uv(self, vertices: int) -> np.ndarray | None:
        """A render set's texture coordinates (n, 2) float32, or None where its vertex format has none."""
        vb, voff, vcnt = self.vmaps[vertices]
        buf = self.vbufs[vb]
        if not buf.format.rsplit("/", 1)[-1].startswith("xyznuv") or buf.stride < 20:
            return None
        raw = self._vertices(vb)[voff:voff + vcnt]
        uv = np.ascontiguousarray(raw[:, 16:20]).view("<f2").reshape(-1, 2).astype(np.float32)
        return np.nan_to_num(uv, nan=0.0, posinf=0.0, neginf=0.0) + UV_OFFSET

    def mesh(self, vertices: int, indices: int) -> tuple[np.ndarray, np.ndarray, np.ndarray | None]:
        """A render set's positions (n, 3) float64 in the model frame, triangles (m, 3) and, for a skinned set, each
        vertex's main bone (palette index), else None."""
        vb, voff, vcnt = self.vmaps[vertices]
        ib, ioff, icnt = self.imaps[indices]
        raw = self._vertices(vb)[voff:voff + vcnt]
        pos = np.ascontiguousarray(raw[:, :12]).view("<f4").reshape(-1, 3).astype(np.float64)
        idx = self._indices(ib)[ioff:ioff + icnt - icnt % 3].astype(np.int64).reshape(-1, 3)
        if len(idx) and int(idx.max()) >= vcnt:
            raise ValueError("geometry: index past its mapping's vertices")
        bones = None
        if self.vbufs[vb].skinned and self.vbufs[vb].stride >= 28:
            i = raw[:, 20:23].astype(np.int64) // 3
            w = raw[:, 24:27].astype(np.int64)
            # The weights pair with the bones in reverse (BigWorld's iii/ww order): byte 22 with weight 26, 21 with 25.
            w = np.stack([w[:, 2], w[:, 1], np.clip(255 - w[:, 1] - w[:, 2], 0, 255)], axis=1)
            bi = np.stack([i[:, 2], i[:, 1], i[:, 0]], axis=1)
            bones = bi[np.arange(len(bi)), np.argmax(w, axis=1)]
        return pos, idx, bones
