"""The extractors manager calls outputs of an older output format outdated, so its normal extract rewrites them."""

from heat3d_ext_wows.app.manifest import older
from heat3d_ext_wows.standalone_spec import SPEC


def test_older_outputs_are_outdated():
    # ship packs of 0.7.0 (unit files v2) and maps before 0.15.0 (stand-in trees, untextured models) are written
    # again by the app's extract
    for g in SPEC.games:
        assert older("0.7.0", g.output_version), g.key
        assert older("0.14.0", g.output_version), g.key
        assert not older("0.15.0", g.output_version), g.key
