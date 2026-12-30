"""
What the game keeps as an entity's state, followed through a battle: created with the entity (packet 5), set
whole (property calls) and changed in place (packet 35, one value deep inside a property).

Read this way, by the game's own definitions (`entitydefs`): the capture zones (`InteractiveZone`), smoke screens
(`SmokeScreen`), and the battle's stage, clock, score and result (`BattleLogic`).

The layout of a change in place, worked out on replays and checked by following it (every change of a whole battle
lands on a value of its type, with no byte left): `entity:u32, slice:u8, size:u32`, then bits, highest first. A 1 bit
says "go into" and is followed by the number of the property, field or element (as many bits as the count needs); a 0
bit says "here", followed by the number of the value to set, or for a slice the first and last element replaced. The
rest of that byte is skipped and the new value (or values) follow.
"""

from __future__ import annotations

import copy
import struct
from collections import Counter
from typing import Any, Callable, Iterable

from . import entitydefs as ed

CREATE, CHANGE = 5, 35


class _Bits:
    def __init__(self, data: bytes):
        self.data, self.at = data, 0

    def get(self, n: int) -> int:
        v = 0
        for _ in range(n):
            v = v << 1 | (self.data[self.at >> 3] >> (7 - (self.at & 7))) & 1
            self.at += 1
        return v

    def rest(self) -> bytes:
        return self.data[(self.at + 7) >> 3 :]


def _width(count: int) -> int:
    """Bits for a number below `count`."""
    return max(0, (count - 1).bit_length())


def apply(entity: ed.Entity, props: dict[str, Any], data: bytes, is_slice: bool) -> tuple[str, list[Any]]:
    """One change in place on `props`; returns the property and the path to what changed. ValueError if it does not fit."""
    bits = _Bits(data)
    if not bits.get(1):
        raise ValueError("no property")
    name, t = entity.properties[bits.get(_width(len(entity.properties)))]
    node, path = props.get(name), []
    while bits.get(1):
        key, t = _step(node, t, bits)
        path.append(key)
        node = node[key]
    if node is None:
        raise ValueError(f"{name}: nothing there to change")
    if is_slice:
        n = len(node)
        first, last = bits.get(_width(n + 1)), bits.get(_width(n + 1))
        r = ed.Reader(bits.rest())
        new = []
        while r.at < len(r.buf):
            new.append(r.read(t.of))
        if not first <= last <= n:
            raise ValueError(f"{name}: elements {first} to {last} of {n}")
        node[first:last] = new
        path.append((first, last, len(new)))
        return name, path
    key, t = _step(node, t, bits)
    r = ed.Reader(bits.rest())
    value = r.read(t)
    if r.at != len(r.buf):
        raise ValueError(f"{name}: {len(r.buf) - r.at} bytes left")
    node[key] = value
    return name, [*path, key]


def _step(node: Any, t: ed.Type, bits: _Bits) -> tuple[Any, ed.Type]:
    if node is None:
        raise ValueError("nothing there")
    if t.kind == "dict":
        return t.fields[bits.get(_width(len(t.fields)))]
    if t.kind == "array":
        i = bits.get(_width(len(node)))
        if i >= len(node):
            raise ValueError(f"element {i} of {len(node)}")
        return i, t.of
    raise ValueError(f"a {t.kind} has no parts")


def follow(stream: bytes, idx: Any, calls: Iterable[Any], defs: Any, wanted: set[str],
           told: Callable[[float, int, str, str, dict[str, Any], list[Any]], None], property_kind: int) -> dict[str, Any]:
    """
    Follow every entity of the `wanted` types. `told(time, entity, type, what, props, path)` is called for each
    creation (`what` "create"), leaving is the caller's, and each change (`what` the property's name) with the state
    after it. Returns counts: changes followed, those that did not fit, and the offsets of the packets read.
    """
    order = list(getattr(defs, "order", None) or defs.entities)
    kinds = {i + 1: n for i, n in enumerate(order)}
    state: dict[int, tuple[str, dict[str, Any]]] = {}
    failed: Counter = Counter()
    read: dict[int, str] = {}
    changes = 0
    steps: list[tuple[int, int, Any]] = [(int(r["at"]), int(r["type"]), r) for r in idx
                                         if int(r["type"]) in (CREATE, CHANGE)]
    steps += [(c.at, property_kind, c) for c in calls if c.type == property_kind]
    steps.sort(key=lambda s: s[0])
    for at, kind, r in steps:
        if kind == property_kind:
            got = state.get(r.entity)
            if got is None:
                continue
            ent = defs.entities[got[0]]
            if r.method >= len(ent.properties):
                failed[f"{got[0]} property {r.method}"] += 1
                continue
            name, t = ent.properties[r.method]
            try:
                rd = ed.Reader(r.args)
                got[1][name] = rd.read(t)
            except Exception:  # noqa: BLE001 - counted, left raw
                failed[f"{got[0]}.{name}"] += 1
                continue
            read[at] = f"{got[0]}.{name}"
            changes += 1
            told(float(r.time), r.entity, got[0], name, got[1], [])
            continue
        data = bytes(stream[at : at + int(r["size"])])
        t = float(r["time"])
        if kind == CHANGE:
            if len(data) < 9:
                continue
            entity, is_slice, n = struct.unpack_from("<IBI", data)
            got = state.get(entity)
            if got is None:
                continue
            try:
                name, path = apply(defs.entities[got[0]], got[1], data[9 : 9 + n], bool(is_slice))
            except Exception:  # noqa: BLE001 - counted, left raw
                failed[f"{got[0]} change"] += 1
                continue
            read[at] = f"{got[0]}.{name}"
            changes += 1
            told(t, entity, got[0], name, got[1], path)
            continue
        if kind == CREATE:
            if len(data) < 43:
                continue
            entity, etype = struct.unpack_from("<iH", data)
            name = kinds.get(etype)
            if name not in wanted:
                continue
            (n,) = struct.unpack_from("<I", data, 38)
            blob = data[42 : 42 + n]
            props: dict[str, Any] = {"_position": struct.unpack_from("<3f", data, 14)}
            if not _numbered(defs.entities[name], blob, props):
                failed[f"{name} creation"] += 1
        else:
            continue
        state[entity] = (name, props)
        told(t, entity, name, "create", props, [])
    return {"changes": changes, "failed": dict(failed), "read": read}


def _numbered(ent: ed.Entity, blob: bytes, props: dict[str, Any]) -> bool:
    try:
        rd = ed.Reader(blob, 1)
        for _ in range(blob[0]):
            i = blob[rd.at]
            rd.at += 1
            name, t = ent.properties[i]
            props[name] = copy.deepcopy(rd.read(t))
        return True
    except (ValueError, IndexError, struct.error):
        return False
