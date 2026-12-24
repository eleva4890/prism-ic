"""The sealed post-merge entry point. No caller-provided paths, evidence or credentials."""
import os
from pathlib import Path
import pwd
import sys
from zipfile import ZipFile

from prism_core.canonical import canonical, commit_sha, digest
from prism_runtime import personal, release
from prism_runtime.documents import parse_json, resolve_root
from prism_runtime.git_snapshot import require_external
from prism_hg1_postmerge import approval


def run(option, pin):
    if option not in ('--check', '--activate', '--status'):
        raise ValueError('expected one post-merge operation')
    target = pin['target']
    verifier = commit_sha(pin['verifier_sha'])
    revision, ci = target['engine_sha'], target['ci_sha']
    if (verifier in (revision, ci) or not sys.flags.isolated or not sys.dont_write_bytecode
            or pwd.getpwuid(os.geteuid()).pw_name != pin['user']
            or str(Path.home()) != pin['home'] or sys.prefix != pin['venv']):
        raise ValueError('wrong post-merge environment')
    root, engine = (resolve_root(Path(pin[k])) for k in ('root', 'engine'))
    require_external(root, Path(sys.argv[0]))
    release.verify_local(root, engine, revision, ci)
    with personal.locked(root, target['repo_id']) as (folder, owner):
        state = approval.decide_locked(folder, owner, root, target['repo_id'], engine, revision, ci,
                                       target=target, preflight=option == '--check',
                                       activate=option == '--activate', status=option == '--status')
    # Keep signed records and the human response inside the existing store.
    summary = {k: state[k] for k in ('status', 'approval_mode', 'signature_verified', 'subject_sha256',
                                      'g1_frozen', 'work_released', 'can_merge', 'can_promote', 'can_tapeout')}
    return dict(summary, verifier_sha=verifier, target_sha256=digest(target),
                freeze_sha256=digest(state['anchor']) if 'anchor' in state else None)


if __name__ == '__main__':
    try:
        if len(sys.argv) != 2:
            raise ValueError('one option required')
        with ZipFile(sys.argv[0]) as archive:
            policy = parse_json(archive.read('pin.json'))
        print(canonical(run(sys.argv[1], policy)).decode())
    except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
        # Do not print API responses, paths from the chip, or assertion details.
        print('post-merge verification blocked (' + type(exc).__name__ + ')', file=sys.stderr)
        sys.exit(2)
