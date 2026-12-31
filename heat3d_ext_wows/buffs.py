"""
The buffs a ship had in battle (`state.buffs.buffItems` of the `Vehicle` entity): a map's or a mode's modifiers, such
as one given for a captured point, each naming an entry of the game's parameter table (`paramsId`, an `Other` /
`Modifier` entry) and its level.

A ship's whole `state` comes with its entity-create packet (type 5) and with a property update (type 7); after that the
server sends only the part that changed, as a nested property update (type 35): the entity, whether it is a slice
(a part of an array replaced), the length, then a bit path read from the highest bit of each byte down - for each step a
bit "one level deeper" and the index there (as many bits as the number of fields or elements needs), the property
first among the entity's client properties. At the end of the path, a slice gives where it starts and ends (bits for
the array's length + 1 each) and the new elements, a plain update the index of the field or element and its value;
values start at the next whole byte.

Only what lands in `buffItems` is read here. A buff's span is from the packet that added it to the one that took it
away; one still there at the end has no end.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any

from . import entitydefs as ed

#: The packet type of a nested property update (the client's numbering in every build read so far).
NESTED = 35


@dataclass
class Buff:
    time: float  # when the ship got it (stream time)
    entity: int
    params_id: int
    level: int
    until: float | None  # when it was taken away; None: still there at the end


class Bits:
    """Bits from the highest of each byte down."""

    def __init__(self, buf: bytes):
        self.buf, self.at = buf, 0

    def read(self, n: int) -> int:
        v = 0
        for _ in range(n):
            byte = self.buf[self.at >> 3]
            v = (v << 1) | ((byte >> (7 - (self.at & 7))) & 1)
            self.at += 1
        return v

    @property
    def byte(self) -> int:
        """The next whole byte."""
        return (self.at + 7) >> 3


def bits_for(n: int) -> int:
    """The bits an index into `n` things takes (none for one thing)."""
    return (n - 1).bit_length() if n > 1 else 0


def _items_type(vehicle: ed.Entity) -> tuple[int, ed.Type, ed.Type, ed.Type] | None:
    """The `state` property's number, its type, the `buffs` type and the `buffItems` type; None where a build lacks them."""
    i = vehicle.prop("state")
    if i is None:
        return None
    state = vehicle.properties[i][1]
    buffs = dict(state.fields or []).get("buffs")
    items = dict(buffs.fields or []).get("buffItems") if buffs is not None else None
    if buffs is None or items is None or items.of is None:
        return None
    return i, state, buffs, items


def _ids(items: Any) -> list[tuple[int, int]]:
    out = []
    for it in items or []:
        if isinstance(it, dict) and isinstance(it.get("paramsId"), int):
            out.append((int(it["paramsId"]), int(it.get("level") or 0)))
    return out


def nested(body: bytes, slice_: bool, vehicle: ed.Entity, lengths: dict[str, int]) -> tuple[list[str], Any] | None:
    """
    A nested update of a `Vehicle` as (path of field names, change) where it touches `state.buffs`: ("slice", start,
    end, elements), ("item", index, element) or ("set", value of the last field named); None for anything else.
    `lengths` gives the arrays' current lengths by dotted path (for the bits of their indices).
    """
    found = _items_type(vehicle)
    if found is None:
        return None
    prop, state_t, buffs_t, items_t = found
    b = Bits(body)
    if not b.read(1):
        return None
    if b.read(bits_for(len(vehicle.properties))) != prop:
        return None
    path, t = ["state"], state_t
    while b.read(1):
        if t.kind != "dict" or not t.fields:
            return None
        name, t = t.fields[b.read(bits_for(len(t.fields)))]
        path.append(name)
    if path[:2] != ["state", "buffs"][: len(path)]:
        return None
    rd = ed.Reader(body, b.byte)
    if t is items_t:
        n = lengths.get("state.buffs.buffItems", 0)
        if slice_:
            start, end = b.read(bits_for(n + 1)), b.read(bits_for(n + 1))
            rd.at = b.byte
            elems = []
            while rd.at < len(body):
                elems.append(rd.read(items_t.of))
            return path, ("slice", start, end, elems)
        i = b.read(bits_for(n))
        rd.at = b.byte
        return path, ("item", i, rd.read(items_t.of))
    if t.kind == "dict" and t.fields and not slice_:
        name, ft = t.fields[b.read(bits_for(len(t.fields)))]
        rd.at = b.byte
        return path + [name], ("set", rd.read(ft))
    return None


def read(stream: bytes, idx: Any, defs: Any, creates: list[tuple[float, int, dict[str, Any]]],
         updates: list[Any]) -> list[Buff]:
    """
    Every buff of every ship: from the `state` of its create packets (`creates`, as `ranges.vehicle_creates` gives
    them), its `state` property updates (`updates`: type-7 calls) and the nested updates in the stream.
    """
    vehicle = defs.entities.get("Vehicle") if defs is not None else None
    found = _items_type(vehicle) if vehicle is not None else None
    if found is None:
        return []
    prop, state_t, _, _ = found
    events: list[tuple[float, int, int, Any]] = []  # time, order, entity, the whole list or a change
    for k, (t, e, props) in enumerate(creates):
        st = props.get("state")
        if isinstance(st, dict):
            events.append((t, 0, e, ("all", ((st.get("buffs") or {}).get("buffItems")) or [])))
    for c in updates:
        if c.method != prop:
            continue
        try:
            st = ed.Reader(c.args).read(state_t)
        except (ValueError, IndexError, struct.error):
            continue
        events.append((c.time, 0, c.entity, ("all", ((st or {}).get("buffs") or {}).get("buffItems") or [])))
    ships = {e for _, e, _ in creates}
    for r in idx[idx["type"] == NESTED]:
        at, size = int(r["at"]), int(r["size"])
        if size < 9:
            continue
        e, sl, n = struct.unpack_from("<IBI", stream, at)
        if e in ships and n == size - 9:
            events.append((float(r["time"]), 1, e, ("nested", bool(sl), bytes(stream[at + 9: at + 9 + n]))))
    events.sort(key=lambda x: (x[0], x[1]))
    lists: dict[int, list[tuple[int, int]]] = {}
    since: dict[tuple[int, tuple[int, int]], float] = {}
    out: list[Buff] = []

    def put(t: float, e: int, new: list[tuple[int, int]]) -> None:
        old = lists.get(e, [])
        for b in set(old) - set(new):
            out.append(Buff(since.pop((e, b)), e, b[0], b[1], t))
        for b in set(new) - set(old):
            since[(e, b)] = t
        lists[e] = new

    for t, _, e, ev in events:
        if ev[0] == "all":
            put(t, e, _ids(ev[1]))
            continue
        cur = lists.get(e, [])
        try:
            got = nested(ev[2], ev[1], vehicle, {"state.buffs.buffItems": len(cur)})
        except (ValueError, IndexError, struct.error):
            continue
        if got is None:
            continue
        path, ch = got
        if ch[0] == "slice":
            put(t, e, cur[: ch[1]] + _ids(ch[3]) + cur[ch[2]:])
        elif ch[0] == "item" and 0 <= ch[1] < len(cur):
            put(t, e, cur[: ch[1]] + _ids([ch[2]]) + cur[ch[1] + 1:])
        elif ch[0] == "set" and path[-1] == "buffItems":
            put(t, e, _ids(ch[1]))
        elif ch[0] == "set" and path[-1] == "buffs":
            put(t, e, _ids((ch[1] or {}).get("buffItems")))
    for (e, b), t in since.items():
        out.append(Buff(t, e, b[0], b[1], None))
    return sorted(out, key=lambda b: (b.time, b.entity, b.params_id))


def modifiers(entry: dict[str, Any] | None, level: int) -> dict[str, Any] | None:
    """
    A buff entry's modifiers at `level` (`level_<n>`; `level` is the entry's base, level 0), or its one `modifier` where
    it has no levels; None where the entry has none.
    """
    if not entry:
        return None
    m = entry.get("level" if level <= 0 else f"level_{level}")
    if m is None and not any(str(k).startswith("level") for k in entry):
        m = entry.get("modifier")
    return m if isinstance(m, dict) else None
