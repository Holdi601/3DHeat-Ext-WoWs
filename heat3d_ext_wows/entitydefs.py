"""
The game's entity definitions, read from your install, to name the calls in a replay's packet stream.

The engine numbers each entity's client methods and client properties by their place in the game's definition
files (`scripts/entity_defs/*.def`, the types in `alias.xml`, the order of entity types in `scripts/entities.xml`):
an entity's own and its interfaces' methods, interfaces first, sorted by the size of their arguments (a method with
an argument of no fixed size last), the order in the file kept among equals. Properties the same way, those a
client is sent (`ALL_CLIENTS`, `OTHER_CLIENTS`, `OWN_CLIENT`, `BASE_AND_CLIENT`, `CELL_PUBLIC_AND_OWN`).

With them, a call's arguments are decoded by their declared types (`Reader`). The numbers change with patches, so
the reader in `stream` uses them only when they agree with what it finds by shape (the damage and shell calls), and
falls back to shapes otherwise. Nothing of the game's files is kept: they are read where the game is installed.
"""

from __future__ import annotations

import re
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Callable

#: The size the engine gives a type of no fixed size, so it sorts after every fixed one.
VARIABLE = 0xFFFF

CLIENT_FLAGS = {"ALL_CLIENTS", "OTHER_CLIENTS", "OWN_CLIENT", "BASE_AND_CLIENT", "CELL_PUBLIC_AND_OWN"}

_SIMPLE = {
    "INT8": ("<b", 1), "UINT8": ("<B", 1), "BOOL": ("<B", 1), "INT16": ("<h", 2), "UINT16": ("<H", 2),
    "INT32": ("<i", 4), "UINT32": ("<I", 4), "FLOAT": ("<f", 4), "FLOAT32": ("<f", 4), "INT64": ("<q", 8),
    "UINT64": ("<Q", 8), "FLOAT64": ("<d", 8), "VECTOR2": ("<2f", 8), "VECTOR3": ("<3f", 12),
    "VECTOR4": ("<4f", 16),
}  # fmt: skip
_BYTES = {"STRING", "UNICODE_STRING", "BLOB", "PYTHON", "PICKLED_BLOB", "MAILBOX"}


@dataclass
class Type:
    kind: str  # a simple name, "bytes", "array", "dict", "user" (a type a converter streams: `of`)
    of: "Type | None" = None
    fields: list[tuple[str, "Type"]] = field(default_factory=list)
    count: int | None = None  # a fixed-size array or tuple
    none: bool = False  # a FIXED_DICT that may be None (a flag byte first)

    @property
    def size(self) -> int:
        if self.kind == "user":
            return VARIABLE  # the engine cannot know what a converter streams
        if self.kind in _SIMPLE:
            return _SIMPLE[self.kind][1]
        if self.kind == "array" and self.count is not None and self.of is not None:
            s = self.of.size
            return VARIABLE if s >= VARIABLE else s * self.count
        if self.kind == "dict" and not self.none:
            s = sum(t.size for _, t in self.fields)
            return VARIABLE if s >= VARIABLE else s
        return VARIABLE


@dataclass
class Method:
    name: str
    args: list[Type]
    #: The bytes of the length the engine puts before a call of no fixed size (1, or the def's
    #: `VariableLengthHeaderSize`); calls with a longer one are numbered after the others.
    header: int = 1

    @property
    def size(self) -> int:
        s = sum(a.size for a in self.args)
        return VARIABLE if any(a.size >= VARIABLE for a in self.args) else s

    @property
    def order(self) -> int:
        return self.size if self.size < VARIABLE else VARIABLE + self.header


@dataclass
class Entity:
    name: str
    methods: list[Method]  # in id order
    properties: list[tuple[str, Type]]  # in id order

    def method(self, name: str) -> int | None:
        return next((i for i, m in enumerate(self.methods) if m.name == name), None)

    def prop(self, name: str) -> int | None:
        return next((i for i, (n, _) in enumerate(self.properties) if n == name), None)


def _xml(raw: bytes) -> ET.Element:
    text = raw.decode("utf-8", "replace")
    text = re.sub(r"<\?xml[^>]*\?>", "", text)
    return ET.fromstring(text)


def _head(e: ET.Element) -> str:
    return (e.text or "").strip().split()[0] if (e.text or "").strip() else ""


class Defs:
    """Every client-server entity type of one install, its methods and properties in the engine's numbering."""

    def __init__(self, read: Callable[[str], bytes]):
        self._read = read
        self._aliases: dict[str, ET.Element] = {}
        for e in _xml(read("scripts/entity_defs/alias.xml")):
            self._aliases[e.tag] = e
        order = _xml(read("scripts/entities.xml")).find("ClientServerEntities")
        self.order = [e.tag for e in order] if order is not None else []
        self.entities = {name: self._entity(name) for name in self.order}

    # types ---------------------------------------------------------------------------------------------------
    def type_of(self, e: ET.Element) -> Type:
        head = _head(e)
        if head in self._aliases:
            return self.type_of(self._aliases[head])
        if head == "USER_TYPE":
            inner = e.find("Type")
            return Type("user", of=self.type_of(inner) if inner is not None else Type("bytes"))
        if head in _SIMPLE:
            return Type(head)
        if head in _BYTES:
            return Type("bytes")
        if head in ("ARRAY", "TUPLE"):
            of = e.find("of")
            size = e.find("size")
            return Type("array", of=self.type_of(of) if of is not None else Type("bytes"),
                        count=int((size.text or "0").strip()) if size is not None else None)
        if head == "FIXED_DICT":
            props = e.find("Properties")
            fields = [(p.tag, self.type_of(p.find("Type"))) for p in (props if props is not None else [])
                      if p.find("Type") is not None]
            none = (e.findtext("AllowNone") or "").strip().lower() == "true"
            return Type("dict", fields=fields, none=none)
        return Type("bytes")

    # entities ------------------------------------------------------------------------------------------------
    def _parts(self, path: str, seen: set[str]) -> tuple[list[Method], list[tuple[str, Type, str]]]:
        try:
            root = _xml(self._read(path))
        except KeyError:
            return [], []
        methods: list[Method] = []
        props: list[tuple[str, Type, str]] = []
        for i in root.findall("Implements/Interface"):
            name = (i.text or "").strip()
            if name and name not in seen:
                seen.add(name)
                m, p = self._parts(f"scripts/entity_defs/interfaces/{name}.def", seen)
                methods += m
                props += p
        for p in root.find("Properties") if root.find("Properties") is not None else []:
            t = p.find("Type")
            if t is not None:
                props.append((p.tag, self.type_of(t), (p.findtext("Flags") or "").strip()))
        for m in root.find("ClientMethods") if root.find("ClientMethods") is not None else []:
            args = [self.type_of(a) for a in m.findall("Arg")]
            block = m.find("Args")
            if block is not None:
                args += [self.type_of(a) for a in block]
            head = (m.findtext("VariableLengthHeaderSize") or "").strip()
            methods.append(Method(m.tag, args, int(head) if head.isdigit() else 1))
        return methods, props

    def _entity(self, name: str) -> Entity:
        methods, props = self._parts(f"scripts/entity_defs/{name}.def", set())
        methods = sorted(methods, key=lambda m: m.order)  # stable: file order among equals
        client = [(n, t) for n, t, f in props if f in CLIENT_FLAGS]
        client = sorted(client, key=lambda p: p[1].size)
        return Entity(name, methods, client)


class Reader:
    """Values of declared types from a call's argument bytes."""

    def __init__(self, buf: bytes, at: int = 0):
        self.buf, self.at = buf, at

    def length(self) -> int:
        n = self.buf[self.at]
        self.at += 1
        if n == 0xFF:
            n = int.from_bytes(self.buf[self.at:self.at + 3], "little")
            self.at += 3
        return n

    def read(self, t: Type) -> Any:
        if t.kind in _SIMPLE:
            fmt, size = _SIMPLE[t.kind]
            v = struct.unpack_from(fmt, self.buf, self.at)
            self.at += size
            return v[0] if len(v) == 1 else v
        if t.kind == "user":
            return self.read(t.of) if t.of is not None else None
        if t.kind == "bytes":
            n = self.length()
            if self.at + n > len(self.buf):
                raise ValueError("past the end")
            v = self.buf[self.at:self.at + n]
            self.at += n
            return bytes(v)
        if t.kind == "array":
            n = t.count if t.count is not None else self.length()
            return [self.read(t.of) for _ in range(n)] if t.of is not None else []
        if t.kind == "dict":
            if t.none:
                flag = self.buf[self.at]
                self.at += 1
                if not flag:
                    return None
            return {k: self.read(ft) for k, ft in t.fields}
        raise ValueError(t.kind)

    def args(self, m: Method) -> list[Any]:
        out = [self.read(a) for a in m.args]
        if self.at != len(self.buf):
            raise ValueError(f"{m.name}: {len(self.buf) - self.at} bytes left")
        return out


# ------------------------------------------------------------------------------------------- kept on your machine


def _type_json(t: Type) -> Any:
    out: dict[str, Any] = {"k": t.kind}
    if t.of is not None:
        out["of"] = _type_json(t.of)
    if t.fields:
        out["f"] = [[n, _type_json(ft)] for n, ft in t.fields]
    if t.count is not None:
        out["n"] = t.count
    if t.none:
        out["none"] = True
    return out


def _type_from(d: dict) -> Type:
    return Type(d["k"], of=_type_from(d["of"]) if "of" in d else None,
                fields=[(n, _type_from(ft)) for n, ft in d.get("f", [])], count=d.get("n"), none=bool(d.get("none")))


def to_json(defs: "Defs | Loaded") -> dict:
    """The entities' methods and properties in id order, as JSON (no other part of the game's files)."""
    return {"format": "heat3d-wows-entitydefs", "version": 1, "entities": {
        name: {"methods": [[m.name, [_type_json(a) for a in m.args]] for m in e.methods],
               "properties": [[n, _type_json(t)] for n, t in e.properties]}
        for name, e in defs.entities.items()}}


class Loaded:
    """Definitions read back from `to_json`: the same `entities` as `Defs`."""

    def __init__(self, data: dict):
        if data.get("format") != "heat3d-wows-entitydefs":
            raise ValueError("not an entity definitions file")
        self.entities = {
            name: Entity(name, [Method(n, [_type_from(a) for a in args]) for n, args in e["methods"]],
                         [(n, _type_from(t)) for n, t in e["properties"]])
            for name, e in data["entities"].items()}


def build_of(header: dict) -> str | None:
    """The client build a replay was recorded with: the last number of `clientVersionFromExe` (15,11,0,13699633)."""
    parts = str(header.get("clientVersionFromExe") or header.get("clientVersionFromXml") or "").split(",")
    return parts[-1].strip() if len(parts) >= 4 and parts[-1].strip().isdigit() else None


def for_build(build: str | None, game: Any = None, cache: Any = None) -> "Defs | Loaded | None":
    """
    The definitions of `build`: from `cache` (a folder, `<build>.json`) where they were kept, else from the install
    `game` (a folder) when it has that build - and then kept in `cache`. None when neither has them.
    """
    import json
    from pathlib import Path

    if not build:
        return None
    kept = Path(cache) / f"{build}.json" if cache else None
    if kept is not None and kept.is_file():
        try:
            return Loaded(json.loads(kept.read_text(encoding="utf-8")))
        except (ValueError, KeyError, TypeError):
            pass
    if game is None:
        return None
    from . import gamefiles

    try:
        pk = gamefiles.Packages(Path(game), build)
        defs = Defs(pk.read)
    except (FileNotFoundError, KeyError, OSError, ValueError, ET.ParseError):
        return None
    if kept is not None:
        try:
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_text(json.dumps(to_json(defs), separators=(",", ":")), encoding="utf-8")
        except OSError:
            pass
    return defs
