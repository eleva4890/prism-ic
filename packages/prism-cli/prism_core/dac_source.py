"""Public observations from the trusted DAC Git walk. No approval or receipt issuer."""
from .canonical import canonical, commit_sha, digest, fields, hex_digest
from .dac_work import DESIGN, WORK

CHECKS = ('write_scope', 'protected_inputs')
SUBMISSION = {'info': 'info.yaml', 'docs': 'docs/info.md', 'verilog': 'src/project.v'}
PINS = ('head', 'engine_sha', 'ci_sha', 'epoch', 'design_sha256', 'lock_sha256')
ROOTS = ('base_sha', 'request_head', 'hg1_merged_sha')
DIGESTS = ('request_sha256', 'contract_sha256', 'history_sha256', 'recipe_sha256')


def snapshot(build, recipe, request_path, request_head, base, history):
    """History is in first-parent order, after checking each tree and any side parent."""
    sources = dict(build['sources'])
    if (sources.pop(request_path) != build['request_sha256']
            or sources.pop(DESIGN) != digest(build['design'])):
        raise ValueError('different request or DAC design bytes')
    skeleton = {**sources, DESIGN: digest({'work': WORK, 'implemented': False})}
    if digest(skeleton) != build['contract_sha256']:
        raise ValueError('different protected DAC inputs')
    return {'schema': 'prism.dac-source/v1', 'head': build['commit_sha'], 'lock_sha256': build['undine_lock_hash'],
            'design_sha256': digest(build['design']), 'request_head': request_head, 'base_sha': base,
            **{k: build[k] for k in ('epoch', 'engine_sha', 'ci_sha', 'hg1_merged_sha', 'request_sha256', 'contract_sha256')},
            'recipe_sha256': digest(recipe), 'history_sha256': digest(history), 'changes': len(history),
            'merges': sum(len(step['parents']) == 2 for step in history), 'protected_files': len(sources),
            'submission': {k: sources[path] for k, path in SUBMISSION.items()}}


def bind(source, candidate, build):
    fields(source, (*PINS, *ROOTS, *DIGESTS, 'schema', 'changes', 'merges', 'protected_files', 'submission'),
           'DAC Git observation')
    for k in DIGESTS:
        hex_digest(source[k], k)
    if (source['schema'] != 'prism.dac-source/v1'
            or len({commit_sha(source[k]) for k in (*ROOTS, 'head')}) != 4
            or any(type(source[k]) is not int for k in ('changes', 'merges', 'protected_files'))
            or not 0 <= source['merges'] <= source['changes'] or source['changes'] < 1
            or source['protected_files'] < len(SUBMISSION)
            or any(canonical(source[k]) != canonical(candidate[k]) for k in PINS)
            or source['recipe_sha256'] != digest(build)
            or source['submission'] != {k: candidate['files'][k] for k in SUBMISSION}):
        raise ValueError('different DAC Git history, release, recipe or submission inputs')
    return source


def evidence(name, source):
    if name not in CHECKS:
        raise ValueError('unexpected DAC source check')
    return digest({'check': name, 'source': source})
