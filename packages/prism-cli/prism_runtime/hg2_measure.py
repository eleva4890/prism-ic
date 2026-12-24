"""Fresh DAC measurements. Only the six checks implemented here can have rows."""
from hashlib import sha256

from adapters.undine import dac
from prism_core import dac_submission, hg2
from prism_core.canonical import canonical, digest
from . import dac_lvs, dac_rebuild, dac_tile, tt_archive, tt_inspect, tt_test, undine_phase0
from .documents import parse_json, read_file, safe_path


def measure(candidate, build, raw, archive, test_zip, lvs_zip, paths):
    """Reconstruct, compare and rerun before returning any evidence. No input receipt or XML."""
    pin = hg2.subject(candidate, build)
    installed = undine_phase0.inputs(dac)
    if (canonical(build) != canonical(dac_tile.recipe(installed))
            or digest(parse_json(installed[undine_phase0.LOCK])) != candidate['lock_sha256']
            or candidate['target']['shuttle'] != build['contracts']['reference_shuttle']):
        raise ValueError('different DAC measurement recipe or lock')
    spec = build['contracts']
    top = dac_submission.profile(spec)
    dac_submission.require_recipe(candidate['target'])
    files = tt_archive.verify_payload(archive, candidate, top)
    tt_test.verify_kit(test_zip, spec, candidate['files'])
    if type(lvs_zip) is not bytes or not lvs_zip:
        raise ValueError('expected immutable independent LVS ZIP')
    template = safe_path(paths.tools, dac_rebuild.DEF)
    original = read_file(template)
    fresh = dac_rebuild.rebuild(raw, candidate['design_sha256'], original)
    if (canonical(fresh['build']) != canonical(build) or fresh['lvs'] != lvs_zip
            or any(files[k] != value for k, value in fresh['sources'].items())):
        raise ValueError('submission or LVS differs from freshly generated DAC')
    lvs = dac_lvs.verify(fresh['lvs'], sha256(lvs_zip).hexdigest(), build, candidate['files']['gds'])
    observed = tt_inspect.recheck_submission(archive, candidate, spec, paths)
    if (hg2.subject(candidate, build) != pin or read_file(template) != original
            or undine_phase0.inputs(dac) != installed):
        raise ValueError('DAC inputs changed during independent run')
    return hg2.remeasurement(pin, candidate, build, fresh['facts'], lvs, observed)
