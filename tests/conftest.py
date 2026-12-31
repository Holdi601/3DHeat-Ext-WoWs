"""Every test runs as on a PC without the game: an install found in the usual places would load its whole parameter
table (gigabytes) into tests built on synthetic replays. Installs a test builds in its temporary folder are still found.

A map's ground picture is as wide as its detail says (8192 pixels at high): on the tests' few cells it holds
nothing more at 1024, and the full size took gigabytes per test."""

import tempfile
from pathlib import Path

import pytest

from heat3d_ext_wows import gamefiles, maplevel

#: The ground picture's side in tests, at every detail.
TEST_GROUND_SIDE = 1024


@pytest.fixture(autouse=True)
def no_install_found(monkeypatch):
    real = gamefiles._candidates
    temp = Path(tempfile.gettempdir()).resolve()

    def only_test_installs():
        return [c for c in real() if temp in Path(c).resolve().parents]

    monkeypatch.setattr(gamefiles, "_candidates", only_test_installs)


@pytest.fixture(autouse=True)
def small_ground_picture(monkeypatch):
    monkeypatch.setattr(maplevel, "DETAIL", {k: (*v[:3], min(v[3], TEST_GROUND_SIDE)) for k, v in maplevel.DETAIL.items()})
