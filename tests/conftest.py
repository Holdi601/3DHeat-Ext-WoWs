"""Every test runs as on a PC without the game: an install found in the usual places would load its whole parameter
table (gigabytes) into tests built on synthetic replays. Installs a test builds in its temporary folder are still found."""

import tempfile
from pathlib import Path

import pytest

from heat3d_ext_wows import gamefiles


@pytest.fixture(autouse=True)
def no_install_found(monkeypatch):
    real = gamefiles._candidates
    temp = Path(tempfile.gettempdir()).resolve()

    def only_test_installs():
        return [c for c in real() if temp in Path(c).resolve().parents]

    monkeypatch.setattr(gamefiles, "_candidates", only_test_installs)
