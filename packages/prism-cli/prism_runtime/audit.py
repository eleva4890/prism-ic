"""Audit a clean Git HEAD. Replay saved traces without trusting a manifest or rerunning EDA."""
from prism_core.canonical import hex_digest
from prism_core.dag import compile_dag
from prism_core.merkle import audit_budget
from .documents import load_json, parse_dag, read_file, safe_path
from .gate import DAG, load_project, replay_history, verify_work
from .authority import require_declarations
from .git_snapshot import Source, require_external


def audit_project(root, *, gate=None, exhausted=None, evidence_sha=None):
    if gate is not None and exhausted is not None:
        raise ValueError('choose a passing gate or an exhausted attempt')
    folder = gate or exhausted
    if folder is None:
        if evidence_sha is not None:
            raise ValueError('evidence pin requires a saved bundle')
        source = Source.current(root)
        head = source.head
        files = source.read_head()
        dag = parse_dag(files[DAG]) if DAG in files else None
        current, _, history, plan = load_project(compile_dag(dag), files, head)
        require_declarations(root, head, files, history)
        replay_history(root, head, history)
        return audit_budget(dag, current, history, plan)

    pin = hex_digest(evidence_sha, 'external gate-check evidence SHA-256')
    require_external(root, folder)
    if not folder.is_dir():
        raise ValueError('expected an external artifact directory')
    build = load_json(safe_path(folder, 'BuildSpec.json'))
    source = Source.open(root, build.get('base_sha'))
    if build.get('commit_sha') != source.head or build.get('run') != 'full':
        raise ValueError('expected full evidence for the current HEAD')
    report, expected, audit = verify_work(source, build.get('node'), trace=read_file(safe_path(folder, 'trace.json')),
                                          exhausted=exhausted is not None, check_history=True)
    if report['evidence_sha256'] != pin:
        raise ValueError('reprojected measurement differs from external gate-check pin')
    if audit is None or report['result'] != ('Pass' if gate else 'Fail'):
        raise ValueError('wrong result for requested audit')
    # Regenerate every byte, including the gate, waveform, receipt and manifest.
    if {path.name for path in folder.iterdir()} != expected.keys():
        raise ValueError('unexpected artifact set')
    for key, data in expected.items():
        if read_file(safe_path(folder, key)) != data:
            raise ValueError(f'artifact replay mismatch: {key}')
    return audit
