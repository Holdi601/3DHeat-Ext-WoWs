"""
Decoders for meshoptimizer's vertex and index buffer codecs (the compressed buffers World of Warships keeps its
models' geometry in), written from the format's public description (meshoptimizer, MIT; the same bitstream as glTF's
EXT_meshopt_compression, modes "attributes" and "triangles"). Pure Python + numpy, decode only.

Vertex codec (header byte 0xA0 | version; version 0 here): the vertices in blocks of at most 256 (fewer for wide
vertices: 8 KiB of vertex bytes a block, rounded down to 16), each block byte column by byte column. A column is
coded in groups of 16 bytes, each group's width given by two bits of the column's header (0: all zero, 1: 2 bits a
byte, 2: 4 bits a byte, 3: 8 bits a byte); a 2- or 4-bit value at its maximum means "the real byte follows" (read from
the bytes right after the group's packed bits, in order). Each byte is the zig-zag coded difference to the same byte
of the vertex before; the vertex before the first one is kept at the end of the buffer (its last `stride` bytes,
after padding to at least 32 bytes).

Index codec (header byte 0xE0 | version; versions 0 and 1): one code byte a triangle, then the extra data, then a
16-byte table at the end. Triangles are rebuilt from a 16-entry FIFO of recent edges and one of recent vertices, a
counter of the next new vertex, and zig-zag/varint deltas from the last index for indices not in either FIFO.
"""

from __future__ import annotations

import numpy as np

_GROUP = 16


def _tables():
    t2, s2, t4, s4 = [], [], [], []
    for b in range(256):
        v2 = bytes(((b >> 6) & 3, (b >> 4) & 3, (b >> 2) & 3, b & 3))
        t2.append(v2)
        s2.append(v2.count(3))
        v4 = bytes(((b >> 4) & 15, b & 15))
        t4.append(v4)
        s4.append(v4.count(15))
    return t2, s2, t4, s4


_T2, _S2, _T4, _S4 = _tables()
_ZERO = bytes(_GROUP)


def _fill(vals: bytes, top: int, data: bytes, p: int) -> tuple[bytes, int]:
    """`vals` with each `top` (the escape value) replaced by the next byte of `data` from `p`."""
    out = bytearray(vals)
    for i, x in enumerate(out):
        if x == top:
            out[i] = data[p]
            p += 1
    return bytes(out), p


def _column(data: bytes, p: int, groups: int, out: bytearray) -> int:
    """One byte column of a block: `groups` groups of 16 bytes appended to `out`; returns the position after it."""
    header = data[p:p + (groups + 3) // 4]
    p += len(header)
    t2, s2, t4, s4 = _T2, _S2, _T4, _S4
    for g in range(groups):
        mode = (header[g >> 2] >> ((g & 3) << 1)) & 3
        if mode == 0:
            out += _ZERO
        elif mode == 3:
            out += data[p:p + 16]
            p += 16
        elif mode == 1:
            b0, b1, b2, b3 = data[p], data[p + 1], data[p + 2], data[p + 3]
            vals = t2[b0] + t2[b1] + t2[b2] + t2[b3]
            p += 4
            if s2[b0] + s2[b1] + s2[b2] + s2[b3]:
                vals, p = _fill(vals, 3, data, p)
            out += vals
        else:
            chunk = data[p:p + 8]
            p += 8
            vals = b"".join([t4[x] for x in chunk])
            if sum([s4[x] for x in chunk]):
                vals, p = _fill(vals, 15, data, p)
            out += vals
    return p


def block_size(stride: int) -> int:
    """Vertices a block holds for a vertex of `stride` bytes."""
    return min((8192 // stride) & ~(_GROUP - 1), 256)


def decode_vertex_buffer(data: bytes, count: int, stride: int) -> np.ndarray:
    """`count` vertices of `stride` bytes each, as a (count, stride) uint8 array."""
    if not data or data[0] & 0xF0 != 0xA0:
        raise ValueError("not a meshoptimizer vertex buffer")
    version = data[0] & 0x0F
    if version != 0:
        raise ValueError(f"vertex codec version {version} is not supported")
    if count == 0:
        return np.zeros((0, stride), np.uint8)
    tail = max(stride, 32)
    if len(data) < 1 + tail:
        raise ValueError("vertex buffer too short")
    first = np.frombuffer(data, np.uint8, stride, len(data) - stride)
    per = block_size(stride)
    deltas = np.empty((count, stride), np.uint8)
    p = 1
    end = len(data) - tail
    for start in range(0, count, per):
        n = min(per, count - start)
        groups = (n + _GROUP - 1) // _GROUP
        col = bytearray()
        for _ in range(stride):
            p = _column(data, p, groups, col)
            if p > end:
                raise ValueError("vertex buffer overrun")
        cols = np.frombuffer(bytes(col), np.uint8).reshape(stride, groups * _GROUP)
        deltas[start:start + n] = cols[:, :n].T
    if p != end:
        raise ValueError(f"vertex buffer: {end - p} bytes left over")
    d = deltas.astype(np.int16)
    d = (d >> 1) ^ -(d & 1)  # zig-zag
    acc = np.cumsum(d, axis=0, dtype=np.int64) + first.astype(np.int64)
    return (acc & 0xFF).astype(np.uint8)


def _varint(data: bytes, p: int) -> tuple[int, int]:
    lead = data[p]
    p += 1
    if lead < 128:
        return lead, p
    result, shift = lead & 127, 7
    for _ in range(4):
        g = data[p]
        p += 1
        result |= (g & 127) << shift
        shift += 7
        if g < 128:
            break
    return result, p


def decode_index_buffer(data: bytes, count: int) -> np.ndarray:
    """`count` indices (a multiple of 3) as a (count // 3, 3) uint32 array."""
    if count % 3:
        raise ValueError("index count is not a multiple of 3")
    if not data or data[0] & 0xF0 != 0xE0:
        raise ValueError("not a meshoptimizer index buffer")
    version = data[0] & 0x0F
    if version > 1:
        raise ValueError(f"index codec version {version} is not supported")
    tris = count // 3
    if len(data) < 1 + tris + 16:
        raise ValueError("index buffer too short")
    codes = data[1:1 + tris]
    p = 1 + tris
    aux = data[len(data) - 16:]
    end = len(data) - 16
    fecmax = 13 if version >= 1 else 15
    M = 0xFFFFFFFF
    ea = [M] * 16
    eb = [M] * 16
    vf = [M] * 16
    eo = vo = 0
    nxt = last = 0
    out = [0] * count
    w = 0
    for code in codes:
        if code < 0xF0:
            k = (eo - 1 - (code >> 4)) & 15
            a, b = ea[k], eb[k]
            fec = code & 15
            if fec < fecmax:
                if fec == 0:
                    c = nxt
                    nxt += 1
                    vf[vo] = c
                    vo = (vo + 1) & 15
                else:
                    c = vf[(vo - 1 - fec) & 15]
            else:
                if fec != 15:
                    c = (last + (fec - (fec ^ 3))) & M
                else:
                    v, p = _varint(data, p)
                    c = (last + ((v >> 1) ^ -(v & 1))) & M
                last = c
                vf[vo] = c
                vo = (vo + 1) & 15
            ea[eo], eb[eo] = c, b
            eo = (eo + 1) & 15
            ea[eo], eb[eo] = a, c
            eo = (eo + 1) & 15
        elif code < 0xFE:
            x = aux[code & 15]
            feb, fec = x >> 4, x & 15
            a = nxt
            nxt += 1
            if feb == 0:
                b = nxt
                nxt += 1
            else:
                b = vf[(vo - feb) & 15]
            if fec == 0:
                c = nxt
                nxt += 1
            else:
                c = vf[(vo - fec) & 15]
            vf[vo] = a
            vo = (vo + 1) & 15
            if feb == 0:
                vf[vo] = b
                vo = (vo + 1) & 15
            if fec == 0:
                vf[vo] = c
                vo = (vo + 1) & 15
            ea[eo], eb[eo] = b, a
            eo = (eo + 1) & 15
            ea[eo], eb[eo] = c, b
            eo = (eo + 1) & 15
            ea[eo], eb[eo] = a, c
            eo = (eo + 1) & 15
        else:
            x = data[p]
            p += 1
            feb, fec = x >> 4, x & 15
            if x == 0:
                nxt = 0
            if code == 0xFE:
                a = nxt
                nxt += 1
            else:
                a = 0
            if feb == 0:
                b = nxt
                nxt += 1
            else:
                b = vf[(vo - feb) & 15]
            if fec == 0:
                c = nxt
                nxt += 1
            else:
                c = vf[(vo - fec) & 15]
            if code != 0xFE:
                v, p = _varint(data, p)
                a = last = (last + ((v >> 1) ^ -(v & 1))) & M
            if feb == 15:
                v, p = _varint(data, p)
                b = last = (last + ((v >> 1) ^ -(v & 1))) & M
            if fec == 15:
                v, p = _varint(data, p)
                c = last = (last + ((v >> 1) ^ -(v & 1))) & M
            vf[vo] = a
            vo = (vo + 1) & 15
            if feb == 0 or feb == 15:
                vf[vo] = b
                vo = (vo + 1) & 15
            if fec == 0 or fec == 15:
                vf[vo] = c
                vo = (vo + 1) & 15
            ea[eo], eb[eo] = b, a
            eo = (eo + 1) & 15
            ea[eo], eb[eo] = c, b
            eo = (eo + 1) & 15
            ea[eo], eb[eo] = a, c
            eo = (eo + 1) & 15
        out[w] = a
        out[w + 1] = b
        out[w + 2] = c
        w += 3
        if p > end:
            raise ValueError("index buffer overrun")
    return np.array(out, np.uint32).reshape(-1, 3)
