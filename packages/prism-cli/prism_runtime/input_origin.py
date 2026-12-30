"""Compare only known input paths without executing Git filters."""
from prism_core.plan import PLAN_PATH
from .git_snapshot import Revision
from .documents import read_file, safe_path

TRACKED = (PLAN_PATH, 'governance/toolchain.json', 'governance/toolchain.lock.json',
           'governance/dag.yaml', 'governance/budget.yaml', 'governance/contract.json')


def source_info(root, revision, files=None):
    if files is None:
        files = Revision.at(root, revision).read_head()
    changed = []
    for path in TRACKED:
        try:
            live = read_file(safe_path(root, path))
        except (ValueError, OSError):
            live = None
        if live != files.get(path):
            changed.append(path)
    return {'source': 'commit', 'commit_sha': revision, 'different_worktree_inputs': changed,
            'next_action': 'Review and commit the intended inputs, then rerun.' if changed else ''}
