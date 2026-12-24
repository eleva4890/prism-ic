"""Mock-only declaration checks. Personal decisions cannot authorize a simulated release."""
from collections.abc import Mapping
from types import MappingProxyType

from prism_core.canonical import commit_sha, digest
from prism_core.dag import G1
from .documents import file_hashes, parse_json
from .git_snapshot import Revision, commit_parents, common_dir, git
from .scaffold import PROJECT

# Intentionally empty in the distribution. Only isolated test processes supply Mock anchors.
_MOCK_BINDINGS: Mapping[tuple[str, int], tuple[str, str]] = MappingProxyType({})


def declaration_subject(files, history):
    """Bind the reviewed Git target, environment, project pins and exact declaration receipts."""
    records = history['records']
    declarations = {k: v for k, v in records.items() if v['evidence']['schema'] == 'prism.declaration-pass/v1'}
    if G1 not in declarations or not declarations[G1]['evidence']['frozen']:
        raise ValueError('blocked: no frozen G1 declaration')
    protected = file_hashes({k: raw for k, raw in files.items()
                             if (k.startswith(('governance/', 'workspace/testbenches/')) or k == 'workspace/undine.lock')
                             and k != 'governance/passes.json'})
    return digest({'schema': 'prism.declaration-subject/v1', 'domain': 'mock',
                   'ci_sha': parse_json(files[PROJECT])['ci_sha'], 'protected': protected,
                   'reviewed_sha': declarations[G1]['evidence']['commit_sha'], 'declarations': declarations})


def require_declarations(root, revision, files, history):
    if not history['records']:
        return  # Open Phase 0. No receipt means no Unlock.
    subject = declaration_subject(files, history)
    review = history['records'][G1]['evidence']
    binding = _MOCK_BINDINGS.get((str(common_dir(root)), review['epoch']))
    if binding is None:
        raise ValueError('blocked: no external HG1 binding for this repository and epoch')
    anchor, expected = binding
    git(root, 'merge-base', '--is-ancestor', commit_sha(anchor), revision)
    # A changed binding is legal only through the last exact Level 1 merge. Its replay
    # starts from the earlier launch (recursively verified), never from the new budget.
    from .gate import HISTORY, PLAN
    change = git(root, 'rev-list', '-1', '--first-parent', f'{anchor}..{revision}', '--', PLAN).decode().strip()
    if not change and subject == expected:
        return
    if change:
        from .eco import verify_eco_commit
        parents = commit_parents(root, change)
        if len(parents) == 2:
            launch, head = parents
            git(root, 'merge-base', '--is-ancestor', anchor, launch)
            ci = parse_json(files[PROJECT])['ci_sha']
            verify_eco_commit(root, launch, head, change, ci)
            prior = Revision.at(root, change).read_head()
            if declaration_subject(prior, parse_json(prior[HISTORY])) == subject:
                return
    raise ValueError('blocked: changed HG1 declarations or invalid budget contract')
