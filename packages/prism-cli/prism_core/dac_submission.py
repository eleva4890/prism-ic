"""DAC shuttle checks. Verified layout observations do not prove GitHub origin or sign-off."""
import re

from . import dac_density
from .canonical import canonical, commit_sha, digest, fields, hex_digest

CONVERTER_SHA256 = '23480767fec91bc9a15e075a9bd6906ba85cd7fdda8b4040dde4ffc95c26a742'

ACTION = 'df73a1e7b52e940423ff55f9354b2b8140d38cb7'
TOOLS = 'f4a413270d9a64242e5bdbd5275d2f736a76a1e6'
PREVIEW_ACTION = 'c3bc88b5690120c76e1dbd802544452cd36fa40c'
PREVIEW_TOOLS = 'a329b99ef7e38e8c7953c06e2a02fb94bf67dbdd'
ACTION_PDK = '0536d02d875c8f67dd7cca3902ac457e62f20005'
CHECKS = (
    'Magic DRC', 'Magic LEF read', 'KLayout FEOL', 'KLayout BEOL', 'KLayout offgrid',
    'KLayout pin label overlapping drawing', 'KLayout zero area', 'KLayout Checks',
    'Pin check', 'Boundary check', 'Power pin check', 'Layer check', 'Cell name check',
    'urpm/nwell check', 'hvtp/nwell check', 'lvtn/nwell check', 'Analog pin check',
    'Verilog syntax check',
)


def profile(spec):
    top = spec['interface']['top']
    if (spec['reference_shuttle'] != 'ttsky26e' or spec['reference_only'] is not True
            or spec['interface']['tiles'] != '1x2' or not re.fullmatch(r'tt_um_[a-z0-9_]+', top)):
        raise ValueError('expected the reference-only DAC 1x2 contract')
    return top


def source_paths(top):
    paths = submission_paths(top)
    return {
        'info.yaml': paths['info'], 'docs/info.md': paths['docs'], 'src/project.v': paths['verilog'],
        f'gds/{top}.gds': paths['gds'], f'lef/{top}.lef': paths['lef'],
    }


def submission_paths(top):
    prefix = 'tt_submission/' + top
    return {'gds': prefix+'.gds', 'oas': prefix+'.oas', 'lef': prefix+'.lef', 'verilog': prefix+'.v',
            'info': 'info.yaml', 'docs': 'docs/info.md', 'license': 'LICENSE'}


def validate_origin(expected, commit, pdk, license_sha):
    fields(expected, ('repo', 'head', 'run', 'license_sha256', 'artifact_sha256'), 'independent artifact pins')
    repo = expected['repo']
    run = expected['run']
    if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*', repo)
            or type(run) is not int or not 0 < run < 2**53):
        raise ValueError('invalid repository or run ID')
    hex_digest(expected['artifact_sha256'], 'artifact digest')
    url = 'https://github.com/' + repo
    if (commit != {'app': 'custom_gds action', 'repo': url, 'commit': commit_sha(expected['head']),
                   'workflow_url': f'{url}/actions/runs/{run}'}
            or pdk != {'PDK': 'sky130A'}
            or hex_digest(expected['license_sha256'], 'license digest') != license_sha):
        raise ValueError('custom_gds origin, PDK or license mismatch')


def validate_comparison(facts, top, die_nm):
    fields(facts, {'top', 'die_nm', 'dbu_nm', 'layers', 'labels', 'same_layout', 'same_labels',
                   'same_coverage', 'shape_counts', 'klayout_db'}, 'stream comparison')
    counts, version = facts['shape_counts'], facts['klayout_db']
    if (facts['top'] != top or canonical(facts['die_nm']) != canonical(die_nm)
            or not isinstance(version, str) or not re.fullmatch(r'0\.30\.(?:[89]|[1-9][0-9]+)', version)
            or any(facts[k] is not True for k in ('same_layout', 'same_labels', 'same_coverage'))
            or not isinstance(counts, list) or len(counts) != 2
            or any(type(n) is not int or not 0 < n < 2**53 for n in (*counts, facts['dbu_nm'], facts['labels'],
                                                                    facts['layers']))
            or facts['dbu_nm'] != 1 or facts['labels'] != 53 or min(counts) < max(facts['labels'], facts['layers'])):
        raise ValueError('GDS/OASIS geometry, labels or boundary differ')


def validate_precheck(names, revision=TOOLS):
    expected: tuple[str, ...] = CHECKS
    if revision == PREVIEW_TOOLS:
        index = CHECKS.index('Analog pin check')
        expected = (*CHECKS[:index], 'Special CL check', *CHECKS[index:])
    elif revision != TOOLS:
        raise ValueError('unknown precheck revision')
    if tuple(names) != expected:
        raise ValueError('missing, duplicated or unexpected Tiny Tapeout check')


def stream_facts(inspection, top):
    """Retain replayable facts. Per-run XML timing and raw hashes stay with the diagnostic."""
    paths = submission_paths(top)
    inputs = {k: inspection['sources'][paths[k]] for k in ('lef', 'verilog', 'info')}
    streams = inspection['precheck']
    fields(streams, {'gds', 'oas'}, 'precheck streams')
    return {'tools_sha': inspection['tools_commit'], 'action_sha': inspection['action_recipe'],
            'pdk_sha': inspection['pdk'], 'def_sha256': inspection['def_sha256'],
            'converter_sha256': inspection['converter_sha256'], 'geometry': inspection['geometry'],
            'inputs': inputs, 'streams': {kind: {k: entry[k] for k in ('checks', 'sha256', 'clear_area')}
                                           for kind, entry in streams.items()}}


def require_recipe(target):
    # Only this toolchain supports independent archive replay. Preview tools cannot issue a Pass.
    if (target['action_sha'], target['tools_sha'], target['pdk_sha']) != (ACTION, TOOLS, ACTION_PDK):
        raise ValueError('preview or unavailable submission recheck recipe')


def stream_audit(facts, spec, files, *, target=None):
    """Check both encodings against the same candidate, not just a reported check count."""
    fields(facts, {'tools_sha', 'action_sha', 'pdk_sha', 'def_sha256', 'converter_sha256',
                   'geometry', 'inputs', 'streams'}, 'precheck evidence')
    revision = commit_sha(facts['tools_sha'])
    action = {TOOLS: ACTION, PREVIEW_TOOLS: PREVIEW_ACTION}.get(revision)
    if (not action or facts['action_sha'] != action or facts['converter_sha256'] != CONVERTER_SHA256
            or hex_digest(facts['def_sha256'], 'analog DEF') != spec['def_sha256']):
        raise ValueError('unknown or mixed precheck recipe')
    commit_sha(facts['pdk_sha'])
    if target is not None:
        require_recipe(target)
        if any(facts[k] != target[k] for k in ('action_sha', 'tools_sha', 'pdk_sha')):
            raise ValueError('different target precheck recipe')
    if facts['inputs'] != {k: hex_digest(files[k], k) for k in ('lef', 'verilog', 'info')}:
        raise ValueError('precheck describes different interface files')
    top, die = spec['interface']['top'], spec['die_nm']
    validate_comparison(facts['geometry'], top, die)
    streams = facts['streams']
    fields(streams, {'gds', 'oas'}, 'precheck streams')
    for kind, row in streams.items():
        fields(row, {'checks', 'sha256', 'clear_area'}, 'precheck result')
        if row['sha256'] != hex_digest(files[kind], kind) or not isinstance(row['checks'], list):
            raise ValueError('different or missing precheck input')
        validate_precheck(row['checks'], revision)
    clear = dac_density.compare(streams, top, die)
    return {'checks_per_stream': len(streams['gds']['checks']), 'geometry': facts['geometry'],
            'def_sha256': facts['def_sha256'], 'converter_sha256': facts['converter_sha256'],
            'evidence_sha256': digest(facts), 'clear_area': clear}
