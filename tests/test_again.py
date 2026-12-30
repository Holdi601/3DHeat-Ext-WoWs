"""A battle converted once more from what its first conversion kept (`again`), on the made-up replay of the other tests."""

from __future__ import annotations

import json
from collections import Counter

import pytest

from heat3d_ext_wows import again
from heat3d_ext_wows import bigworld as bw
from heat3d_ext_wows.cli import main
from heat3d_ext_wows.replay import KEY, read
from test_completeness import replay


def packets(rep: bw.Replay) -> Counter:
    idx = bw.index(rep.stream)
    return Counter((int(r["type"]), float(r["time"]), rep.stream[int(r["at"]) : int(r["at"]) + int(r["size"])])
                   for r in idx if not rep.stream[int(r["at"]) + 4 : int(r["at"]) + 5] == b"{")


def test_the_replay_is_put_together_again():
    m = read(replay())
    rep = again.replay(json.loads(json.dumps(m.summary)), m.messages)
    was = bw.read_replay(replay(), KEY)
    assert packets(rep) == packets(was)
    assert rep.raw_blocks == was.raw_blocks and rep.sizes == was.sizes
    back = read(rep)
    assert back.rows == m.rows
    assert back.summary["results"] == m.summary["results"] and back.summary["entities"] == m.summary["entities"]


def test_a_missing_piece_is_said():
    m = read(replay())
    with pytest.raises(ValueError, match="pieces of the replay are here"):
        again.replay(m.summary, m.messages.slice(0, m.messages.num_rows - 1))
    m.summary["selfCheck"]["completeness"]["lost"] = 3
    with pytest.raises(ValueError, match="did not keep everything"):
        again.replay(m.summary, m.messages)


def test_the_command_converts_a_folder_of_battles_again(tmp_path, capsys):
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "b.wowsreplay").write_bytes(replay())
    assert main([str(tmp_path / "in"), "-o", str(tmp_path / "first")]) == 0
    assert main(["--again", str(tmp_path / "first"), "-o", str(tmp_path / "second")]) == 0
    one, two = ([p for p in (tmp_path / d).rglob("*.match.json")] for d in ("first", "second"))
    assert len(one) == len(two) == 1 and one[0].name == two[0].name
    assert json.loads(two[0].read_text(encoding="utf-8"))["rebuilt"] is True
    assert main(["--again", str(tmp_path / "in"), "-o", str(tmp_path / "third")]) == 2
    assert "no converted battles" in capsys.readouterr().err
