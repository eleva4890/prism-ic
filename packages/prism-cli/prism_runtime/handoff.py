"""Give the operator read access to one completed review or checkpoint, never a whole Pi home."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import pwd
import re
import subprocess

from adapters.undine import dac, sensor
from prism_core.attestation import RUN_ID
from prism_core.canonical import canonical, digest, hex_digest
from .documents import file_hashes, load_json, parse_json, parse_metadata, read_file, safe_path
from .intake import RECORDS, require
from .native_evidence import ARTIFACTS

_REVIEW_WRAPPER = 'return await prismTapeoutGate(args);\n'


def selected(home, run, measurement, *, work_review=False):
    require(home.parent == Path('/var/tmp') and re.fullmatch(r'prism-pi\.[a-zA-Z0-9_]{8}', home.name),
            f'isolated_home: expected /var/tmp/prism-pi.<8-chars> (mktemp -d /var/tmp/prism-pi.XXXXXXXX), actual {home}')
    require(run.is_relative_to(home/'.pi/workflows/projects') and run.parent.name == 'runs'
            and run.parents[2].name == 'sessions' and RUN_ID.fullmatch(run.name)
            and RUN_ID.fullmatch(run.parents[1].name), 'expected isolated workflow home and run')
    dirs = [run] if work_review else [run/'evidence', run]
    while dirs[-1] != home:
        dirs.append(dirs[-1].parent)
    files = [safe_path(run, k) for k in RECORDS]
    result = load_json(run/'result.json')
    refs = result['archive']
    if work_review:
        report_obj = result.get('report') if isinstance(result, dict) else None
        report_schema = report_obj.get('schema') if isinstance(report_obj, dict) else None
        require(measurement is None and refs == {} and report_schema in (
                    'prism.work-review-result/v1', 'prism.chip-review-result/v1'),
                'expected a standalone Work or chip review')
        raw_wf = read_file(safe_path(run, 'workflow.js'))
        snap = load_json(safe_path(run, 'snapshot.json'))
        st = parse_metadata(read_file(safe_path(run, 'state.json')))
        journal = parse_json(read_file(safe_path(run, 'journal.json')))
        require(raw_wf == _REVIEW_WRAPPER.encode() and snap.get('script') == _REVIEW_WRAPPER,
                'workflow_wrapper: wrapper script mismatch')
        require(st.get('id') == run.name and st.get('sessionId') == run.parent.parent.name,
                'session_id: run id or session id mismatch')
        require('parentRunId' not in st and 'retry' not in st,
                'standalone_run: parentRunId or retry present')
        require(st.get('workflowName') == 'tapeout-gate' and snap.get('metadata', {}).get('name') == 'tapeout-gate',
                f'workflow_name: expected tapeout-gate, actual {st.get("workflowName")!r}')
        require(snap.get('identityVersion') == 6,
                f'identity_version: expected 6, actual {snap.get("identityVersion")!r}')
        require(snap.get('launchMode') == 'foreground' and st.get('delivery') == {'mode': 'foreground', 'state': 'delivered'},
                f'delivery_mode: expected foreground delivered, actual {st.get("delivery")!r}')
        require(journal.get('awaiting') == {} and journal.get('decisions') == {},
                'journal_clean: pending awaiting/decisions present')
        req_sha = report_obj.get('request_sha256') if isinstance(report_obj, dict) else None
        require(isinstance(req_sha, str) and len(req_sha) == 64 and snap.get('args') == {'work_review_sha256': req_sha},
                f'request_sha256: snapshot.args mismatch against report.request_sha256 ({snap.get("args")!r})')
        raw_b_snap = snap.get('budget')
        raw_b_state = st.get('budget')
        require(canonical(raw_b_snap) == canonical(raw_b_state),
                'agent_budget: snapshot and state budgets differ')
        b_hard = raw_b_state.get('agentLaunches', {}).get('hard') if isinstance(raw_b_state, dict) and isinstance(raw_b_state.get('agentLaunches'), dict) else None
        allowed_budgets = (1,) if report_schema == 'prism.work-review-result/v1' else (1, 2, 3)
        require(
            type(b_hard) is int
            and b_hard in allowed_budgets
            and canonical(raw_b_state) == canonical({'agentLaunches': {'hard': b_hard}}),
            f'agent_budget: expected hard in {allowed_budgets}, actual {raw_b_state!r}',
        )
        assert isinstance(b_hard, int)
        launches = st.get('usage', {}).get('agentLaunches') if isinstance(st.get('usage'), dict) else None
        require(type(launches) is int and 1 <= launches <= b_hard,
                f'agent_launches: expected 1..{b_hard}, actual {launches!r}')
        assert isinstance(launches, int)
        agents = st.get('agents')
        require(isinstance(agents, list) and len(agents) == launches,
                f'agents_count: expected {launches}, actual {len(agents) if isinstance(agents, list) else type(agents).__name__}')
        sessions_all = st.get('agentSessions')
        require(isinstance(sessions_all, list) and len(sessions_all) == launches,
                f'agent_sessions: expected {launches}, actual {len(sessions_all) if isinstance(sessions_all, list) else type(sessions_all).__name__}')
        sess_ids: list[str] = []
        for s_item in sessions_all:
            if isinstance(s_item, dict):
                sid = s_item.get('sessionId')
                if isinstance(sid, str) and sid.strip():
                    sess_ids.append(sid)
        require(len(sess_ids) == launches and len(set(sess_ids)) == launches,
                'session_reuse: distinct non-empty sessionId required per attempt')
        require(snap.get('tools') == [],
                f'foreground_tools: expected [] (start Pi with --tools workflow), actual {snap.get("tools")!r}')
        require(st.get('scriptCalls', []) == [],
                f'script_calls: expected [], actual {st.get("scriptCalls")!r}')
        require(st.get('state') == 'completed',
                f'run_state: expected completed, actual {st.get("state")!r}')
    expected = set() if work_review else {'HG1Intent.json'} if measurement is None else {
        'ReviewManifest.json', 'MachineFacts.json', 'HG1Submission.json', 'Narrative.json',
        'AuditReport.json', 'review_manifest.md', 'WalkingSkeleton.html'}
    require(set(refs) == expected, 'unexpected archive selection')
    for ref in refs.values():
        pin = hex_digest(ref['sha256'], 'Pi item')
        path = safe_path(run, f'evidence/{pin}.txt')
        require(ref['path'] == str(path) and sha256(read_file(path)).hexdigest() == pin, 'different Pi item')
        files.append(path)
    if measurement is not None:
        item = result['report']['measurement']
        require(measurement.parent == Path('/tmp') and item['path'] == str(measurement), 'wrong measurement')
        bench, = [b for b in (dac, sensor) if measurement.name.startswith(f'prism-{b.PROJECT}-')]
        dirs.extend([measurement/'evidence', measurement])
        manifest = safe_path(measurement, 'evidence/ReviewManifest.json')
        require(sha256(read_file(manifest)).hexdigest() == item['manifest_sha256'], 'different measurement')
        files.append(manifest)
        for name in (*ARTIFACTS, *bench.EXTRA_ARTIFACTS, 'BuildSpec.json', 'EnvDigest.json', bench.TB+'.sch',
                     bench.SPICE, 'MachineFacts.json', 'review_manifest.md'):
            files.append(safe_path(measurement, 'evidence/'+name))
    for path in dirs + files:
        info = path.lstat()
        require(path.resolve(strict=True) == path and info.st_uid == os.geteuid()
                and not info.st_mode & 0o027
                and (path.is_dir() if path in dirs else path.is_file() and info.st_nlink == 1),
                'expected direct controller-owned paths')
    return dirs, files


def share(home, run, measurement, gate, *, work_review=False):
    dirs, files = selected(home, run, measurement, work_review=work_review)
    require(gate > 0 and gate != os.geteuid(), 'separate operator required')
    # Only traverse the selected path. No default ACL, directory listing or write permission.
    for access, paths in [('r--', files), ('--x', dirs)]:
        subprocess.run(['/usr/bin/setfacl', '-P', '-m', f'u:{gate}:{access}', '--', *paths],
                       check=True, timeout=10, stdin=subprocess.DEVNULL)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--pi-run', type=Path, required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--evidence', type=Path)
    group.add_argument('--work-review', action='store_true')
    parser.add_argument('--dry-run', action='store_true', help='validate handoff preconditions without modifying ACLs')
    args = parser.parse_args()
    if args.dry_run:
        _, files = selected(Path.home(), args.pi_run, args.evidence, work_review=args.work_review)
        print('Handoff preflight OK (dry-run; ACLs unchanged).')
        if args.work_review:
            print('Review records SHA-256', digest(file_hashes({k: read_file(safe_path(args.pi_run, k)) for k in RECORDS})))
    else:
        require(pwd.getpwuid(os.geteuid()).pw_name == 'prism-worker', 'controller required')
        share(Path.home(), args.pi_run, args.evidence, pwd.getpwnam('prism-gate').pw_uid, work_review=args.work_review)
        if args.work_review:
            print('Review records SHA-256', digest(file_hashes({k: read_file(safe_path(args.pi_run, k)) for k in RECORDS})))
        print('Selected files shared read-only. Gatekeeper verification required.')
