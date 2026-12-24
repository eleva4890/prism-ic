"""Scope fixed at HG1. No environment, current time, post-design commit or run is an approval input."""
import re

from . import assurance, dac_submission, tt_origin
from .attestation import positive_id
from .canonical import commit_sha, fields, hex_digest

RISK_CHECKS = ('mismatch', 'switch_pad_glitches')


def validate_target(target):
    fields(target, {'shuttle', 'template_sha', 'action_sha', 'tools_sha', 'pdk_sha', 'terms_sha256',
                    'slot_sha256', 'opens_at', 'deadline', 'submission'}, 'shuttle qualification')
    for key in ('template_sha', 'action_sha', 'tools_sha', 'pdk_sha'):
        commit_sha(target[key])
    for key in ('terms_sha256', 'slot_sha256'):
        hex_digest(target[key], key)
    if (not isinstance(target['shuttle'], str) or not re.fullmatch('ttsky[0-9]{2}[a-z]', target['shuttle'])
            or positive_id(target['deadline']) <= positive_id(target['opens_at'])):
        raise ValueError('invalid shuttle or acceptance window')


def production_profile(reference_only, approved, selected):
    return reference_only is False and approved == selected and selected not in ('ttsky26e', 'ttsky27a')


def frozen(spec):
    """Return a qualified target declaration or the original, strictly reference-only contract."""
    if spec['reference_only'] is True and 'release' not in spec:
        return None
    profile = spec.get('release')
    fields(profile, ('schema', 'repo', 'repo_id', 'target', 'license_sha256', 'tile_benches_sha256',
                     'risk_limits'), 'HG1 release')
    target, repo = profile['target'], profile['repo']
    validate_target(target)
    if (profile['schema'] != 'prism.hg2-release/v1' or 'tapeout_commit' in spec
            or not production_profile(spec['reference_only'], spec['reference_shuttle'], target['shuttle'])
            or not isinstance(repo, str) or repo.lower().endswith('.git')
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*', repo)):
        raise ValueError('invalid HG1 release or reference-only shuttle')
    tt_origin.validate_publication(target['submission'], repo, profile['repo_id'])
    dac_submission.require_recipe(target)
    hex_digest(profile['license_sha256'], 'release license')
    hex_digest(profile['tile_benches_sha256'], 'release tile benches')
    assurance.validate_limits(profile['risk_limits'], RISK_CHECKS, ())
    return profile
