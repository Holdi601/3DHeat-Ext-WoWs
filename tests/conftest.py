"""Every test runs as on a PC without the game: an install found in the usual places would load its whole parameter
table (gigabytes) into tests built on synthetic replays."""

import pytest

from heat3d_ext_wows import gamefiles


@pytest.fixture(autouse=True)
def no_install_found(monkeypatch):
    monkeypatch.setattr(gamefiles, "_candidates", lambda: [])
