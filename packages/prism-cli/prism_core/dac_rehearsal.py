"""A separate, non-authoritative domain for the closed SKY130 reference rehearsal."""
from . import dac_submission, hg2, hg2_ci
from .attestation import positive_id
from .canonical import canonical, commit_sha, digest, fields, hex_digest

REPO = 'eleva4890/prism-dac4-hg2-rehearsal'
ARTIFACT = 'eleva4890/prism-dac4-tt-rehearsal'
REQUEST = 'prism.dac-reference-request/v2'
SOURCES = ('design.json', 'submission.zip', 'test.zip', 'independent-lvs.zip')


def checks_sha256():
    return digest({'checks': hg2.checklist(), 'remeasured': list(hg2.REMEASURED)})


def validate(request):
    fields(request, ('schema', 'repo', 'repo_id', 'head', 'engine_sha', 'ci_sha', 'artifact_repo_id',
                     'artifact_run', 'pins', 'files', 'reference_sha256', 'checks_sha256'), 'protected reference request')
    pins = request['pins']
    fields(pins, ('repo', 'head', 'run', 'license_sha256', 'artifact_sha256'), 'reference artifact')
    fields(request['files'], SOURCES, 'reference files')
    for name, value in request['files'].items():
        hex_digest(value, name)
    hex_digest(request['reference_sha256'], 'reference ZIP')
    hex_digest(pins['license_sha256'], 'LICENSE')
    if (request['schema'] != REQUEST or request['repo'] != REPO or pins['repo'] != ARTIFACT
            or request['checks_sha256'] != checks_sha256()
            or positive_id(request['repo_id']) == positive_id(request['artifact_repo_id'])
            or positive_id(request['artifact_run']) != positive_id(pins['run'])
            or pins['artifact_sha256'] != request['files']['submission.zip']
            or commit_sha(request['head']) == commit_sha(pins['head'])
            or commit_sha(request['engine_sha']) == commit_sha(request['ci_sha'])):
        raise ValueError('wrong rehearsal domain, target or generation run')
    return digest(request)


def authorize(request, run, attempt, runner):
    pin = validate(request)
    grant = hg2_ci.assignment(pin, run, attempt, runner)
    return hg2_ci.check_assignment(grant, pin, request['artifact_run'], rehearsal=True)


def proof(request, report, build, lock_sha256, run, attempt, runner):
    """Recompute the ordered projection from a fresh replay, never from a supplied result digest."""
    grant = authorize(request, run, attempt, runner)
    pin = grant['request_sha256']
    spec = build['contracts']
    if (spec['reference_only'] is not True or not isinstance(report, dict)
            or report.get('schema') != 'prism.dac-tt-rebuild/v1' or report.get('preview') is not None
            or report.get('reference_only') is not True or report.get('can_tapeout') is not False
            or report.get('can_promote') is not False or report.get('submission_pins') != request['pins']
            or report.get('reference_sha256') != request['reference_sha256']):
        raise ValueError('expected a fresh reference rebuild for this request')
    inventory = hg2.reference_inventory(spec, report)
    files = inventory['files']
    facts = report['rebuild']
    if (inventory['missing_files'] or canonical(inventory) != canonical(report['hg2_inventory'])
            or facts['reference_sha256'] != request['reference_sha256']
            or files['test'] != request['files']['test.zip'] or facts['lvs_sha256'] != request['files']['independent-lvs.zip']
            or inventory['lvs_audit'] is None):
        raise ValueError('different reference inventory, test or LVS')
    target = {'action_sha': dac_submission.ACTION, 'tools_sha': dac_submission.TOOLS, 'pdk_sha': dac_submission.ACTION_PDK}
    inputs = {'design_sha256': request['files']['design.json'], 'lock_sha256': lock_sha256, 'files': files, 'target': target}
    observed = {'mask': report['mask'], 'interface': report['test'],
                'inspection': dac_submission.stream_facts(report, dac_submission.profile(spec))}
    projection = hg2.remeasurement(pin, inputs, build, facts, inventory['lvs_audit'], observed)
    # Retain both stream checks and absent obligations, excluding per-run XML timings.
    result = {'schema': 'prism.dac-reference-result/v2', 'request_sha256': pin, 'facts': facts,
              'inventory': inventory, 'projection': projection, 'tool_files': report['tool_files'],
              'decks': report['pdk_files'], 'can_promote': False, 'can_tapeout': False, 'reference_only': True}
    name = hg2_ci.receipt(pin, digest(result), run, attempt, runner, rehearsal=True)
    return result, name.removeprefix(hg2_ci.PREFIX)
