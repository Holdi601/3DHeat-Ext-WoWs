"""
A battle converted once more without its replay file: the first conversion kept every packet whole in the sidecar
`<match>.messages.parquet` or read it whole into the match document, so the replay can be put together again from the
two. The game keeps only its newest replays; this is how an older battle gets what a newer converter reads.

Packets of one moment are put in an order of their own (the sidecar is sorted by kind): what creates an entity, what
sets a property, what changes it in place, calls, the rest, and entities leaving.
"""

from __future__ import annotations

import io
import json
import struct
import zipfile
from pathlib import Path
from typing import Any

from . import bigworld as bw
from . import sidecar as sc

#: Packet types in the order they are put within one moment; the rest between calls (8) and leaving.
_ORDER = {0: 0, 1: 1, 5: 2, 7: 3, 35: 4, 8: 5}
_REST, _LEAVES = 6, 7


def find(paths: list[str]) -> list[Path]:
    """The converted battles under `paths`: containers, and match documents with their sidecar beside them."""
    out: list[Path] = []
    for p in map(Path, paths):
        files = sorted(p.rglob("*")) if p.is_dir() else [p]
        out += [f for f in files if f.suffix == ".3dheat" or (f.name.endswith(".match.json") and _sidecar(f).is_file())]
    return out


def _sidecar(doc: Path) -> Path:
    return doc.with_name(doc.name[: -len(".match.json")] + f".{sc.WHAT}.parquet")


def load(path: Path) -> tuple[dict[str, Any], Any]:
    """A converted battle's match document and sidecar table. ValueError when it is none, or has no sidecar."""
    import pyarrow.parquet as pq

    if path.suffix == ".3dheat":
        with zipfile.ZipFile(path) as z:
            names = {what: next((n for n in z.namelist() if n.endswith(end)), None)
                     for what, end in (("doc", ".match.json"), ("sidecar", f".{sc.WHAT}.parquet"))}
            if None in names.values():
                raise ValueError("this file does not hold the kept packets")
            doc, table = json.loads(z.read(names["doc"])), pq.read_table(io.BytesIO(z.read(names["sidecar"])))
    else:
        doc, table = json.loads(path.read_text(encoding="utf-8")), pq.read_table(_sidecar(path))
    if doc.get("format") != "heat3d-wows-match":
        raise ValueError("not a World of Warships battle")
    return doc, table


def replay(doc: dict[str, Any], table: Any) -> bw.Replay:
    """The replay as `bigworld.read_replay` gives it. ValueError when a piece of it is missing."""
    counts = (doc.get("selfCheck") or {}).get("completeness") or {}
    types = counts.get("types") or {}
    if counts.get("lost") != 0:
        raise ValueError("the first conversion did not keep everything")
    raws: dict[int, bytes] = {}
    single: dict[str, bytes] = {}
    packets: list[tuple[float, int, int, bytes]] = []
    cols = table.select(["time", "type", "packet", "payload", "text"]).to_pydict()
    for t, typ, kind, payload, text in zip(cols["time"], cols["type"], cols["packet"], cols["payload"], cols["text"]):
        if kind is not None:
            packets.append((float(t), _ORDER.get(kind, _REST), kind, payload))
        elif typ.startswith("block "):
            raws[int(typ[6:])] = text.encode("utf-8") if text is not None else payload
        else:
            single[typ] = payload
    # What the first conversion read whole is in the match document alone.
    end = max((p[0] for p in packets), default=0.0)
    for e in doc.get("entities") or []:
        packets += [(float(t), _LEAVES, sc.LEAVE, struct.pack("<I", e["entity"])) for t in e["left"]]
    for name, value in (("version", doc.get("streamVersion")), ("results", doc.get("results"))):
        kind = next((int(k.split()[1]) for k, v in types.items() if v.get("name") == name and v.get("decoded")), None)
        if kind is not None and value is not None:
            body = (value if name == "version" else json.dumps(value, ensure_ascii=False)).encode("utf-8")
            packets.append((0.0 if name == "version" else end, _REST, kind, struct.pack("<I", len(body)) + body))
    pieces = len(packets) + len(raws) + len(single)
    if pieces != counts.get("seen"):
        raise ValueError(f"{pieces:,} of {counts.get('seen'):,} pieces of the replay are here")
    packets.sort(key=lambda p: p[:2])
    stream = b"".join(struct.pack("<IIf", len(b), kind, t) + b for t, _, kind, b in packets) + single.get("stream tail", b"")
    ordered = [raws[i] for i in sorted(raws)]
    blocks = []
    for raw in ordered:
        try:
            blocks.append(json.loads(raw.decode("utf-8")))
        except ValueError:
            blocks.append(None)
    return bw.Replay(blocks, stream, truncated=bool(doc.get("truncated")), raw_blocks=ordered,
                     sizes=single.get("container sizes", b""), leftover=single.get("cipher tail", b""),
                     unused=single.get("deflate tail", b""))
