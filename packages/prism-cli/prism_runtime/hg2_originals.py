"""Owner-controlled HG2 originals. No decisions, receipts or authorization flags on disk here."""
import os

from prism_core import hg2
from prism_core.canonical import canonical
from .documents import parse_json, read_file, safe_path
from .git_snapshot import require_external

FILES = ('authorization.json', 'submission.zip', 'test.zip', 'independent-lvs.zip', 'rationale.json')


def _read(folder):
    if (not folder.is_absolute() or folder.resolve(strict=True) != folder or not folder.is_dir()
            or folder.stat().st_uid != os.geteuid() or folder.stat().st_mode & 0o077
            or {p.name for p in folder.iterdir()} != set(FILES)):
        raise ValueError('expected private Gatekeeper originals')
    result = {}
    for name in FILES:
        path = safe_path(folder, name)
        st = path.stat()
        if st.st_uid != os.geteuid() or st.st_mode & 0o022 or st.st_nlink != 1:
            raise ValueError('unsafe HG2 input file')
        result[name] = read_file(path)
    return result


def bind(root, folder, refresh):
    """Only the trusted server selects this directory and live verifier. Recheck before every operation."""
    require_external(root, folder)
    inputs = _read(folder)
    # A grant is the scheduler's pre-measurement assignment, never an approval.
    # A canonical null allows a review without CI but cannot authenticate a run.
    grant = None if inputs['authorization.json'] == b'null' else parse_json(inputs['authorization.json'])
    if canonical(grant) != inputs['authorization.json']:
        raise ValueError('noncanonical runner assignment')
    reason = parse_json(inputs['rationale.json'])
    if canonical(reason) != inputs['rationale.json'] or reason is None:
        raise ValueError('expected canonical HG2 rationale')

    def unchanged():
        if _read(folder) != inputs:
            raise ValueError('HG2 originals changed')

    def current():
        unchanged()
        evidence = refresh()
        unchanged()
        hg2.check_rationale(reason, hg2.subject(evidence['candidate'], evidence['build']))
        return evidence

    return dict(archive=inputs['submission.zip'], test_zip=inputs['test.zip'], lvs_zip=inputs['independent-lvs.zip'],
                grant=grant, rationale=reason, refresh=current, check_originals=unchanged)
