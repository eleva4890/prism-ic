"""Opt-in process test. Isolated Linux only. No live GitHub, operator key or operator home."""
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
from unittest.mock import patch

# Use the original installed Engine throughout, including the fixture's signed vote.
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def exercise():
    if (not __debug__ or not sys.flags.isolated or not sys.dont_write_bytecode
            or pwd.getpwuid(os.geteuid()).pw_name != 'nobody'
            or Path(sys.prefix) != Path.home()/'venv' or not Path.home().name.startswith('m37-')
            or os.access('/home/prism-gate', os.X_OK) or os.access('/home/prism-worker', os.X_OK)):
        raise ValueError('disposable unprivileged test environment required')
    from prism_runtime import release
    from prism_core.canonical import digest
    assert Path(release.__file__).resolve().is_relative_to(Path(sys.prefix))
    sys.path.extend([str(HERE), str(ROOT/'tools/yubikey'), str(ROOT/'packages/prism-cli/tests'),
                     str(ROOT/'packages/prism-cli/tests_legacy'), str(ROOT/'packages/prism-cli')])
    import build
    import test_binding
    import test_hg1
    import test_undine_ci as ci
    engine = Path(os.environ['E_ROOT'])
    revision, workflow = os.environ['E_PIN'], os.environ['C_PIN']
    verifier = os.environ['V_PIN']
    home = Path.home()
    for fixtures in (ci, test_binding):
        fixtures.ENGINE, fixtures.PIN = revision, workflow
    case = test_hg1.BridgeTests()
    try:
        setup = ci.UndineCITests.setup_project
        with patch.object(ci.UndineCITests, 'setup_project',
                          lambda self, **kw: setup(self, real=True, engine_root=engine, **kw)):
            case.setUp()
        case.prepare()
        case.recorded('approved_pending_merge')
        c = case.chip
        print('Original Engine: disposable ES256 approval, checkpoint and real Undine OK', flush=True)
        merged = c.manual_merge()
        c.merged_links(merged)
        ci.git(c.root, 'switch', '-q', '-c', 'main')
        old = {f.name: f.read_bytes() for f in c.ledger.iterdir()}
        row = ci.load_json(case.event)
        target = dict(repo=c.repo, repo_id=123, pr=7, run_id=42, attempt=2, sequence=1,
                      subject_sha256=case.vote['subject_sha256'], decision_sha256=digest(row),
                      merged_sha=merged, engine_sha=revision, ci_sha=workflow)
        scope = dict(home=str(c.temp), user='nobody', engine=str(engine), root=str(c.root), venv=sys.prefix,
                     pdk=os.environ['PRISM_PDK_ROOT'], undine=os.environ['PRISM_UNDINE_ROOT'], target=target)
        # This executable is made only in the fresh test venv. Reject every operation except fixture GETs.
        with (home/'venv/bin/gh').open('x') as stub:
            stub.write("""#!/usr/bin/python3 -IB
import json,sys,os
assert sys.argv[1:6]==['api','--hostname','github.com','--method','GET'] and len(sys.argv)==7
prefix='repos/eleva4890/prism-stage0-dac4'
endpoint=sys.argv[6]
assert endpoint==prefix or endpoint.startswith(prefix+'/')
with open(os.path.join(os.environ['HOME'],'responses.json')) as f:
    print(json.dumps(json.load(f)[endpoint[len(prefix):].lstrip('/')]))
""")
        (home/'venv/bin/gh').chmod(0o500)
        def fixture(table):
            (c.temp/'responses.json').write_text(json.dumps(table))
        fixture(c.api)

        def invoke(folder, action, ok=True):
            res = subprocess.run([home/folder/'run', action], capture_output=True, timeout=240)
            if res.returncode != (0 if ok else 2):
                raise AssertionError((action, res.returncode, res.stderr.decode()[-280:]))
            if ok:
                summary = json.loads(res.stdout)
                assert summary['verifier_sha'] == verifier and summary['target_sha256'] == digest(target)
                assert summary['subject_sha256'] == target['subject_sha256'] and summary['signature_verified']
                assert not any(summary[k] for k in ('can_promote', 'can_merge', 'can_tapeout'))
                return summary
            assert not res.stdout

        def work(ok):
            res = subprocess.run([home/'venv/bin/prism', 'undine-work', '--mode', 'undine', '--root', c.root,
                                  '--repo-id', '123', '--engine-root', engine, '--engine-sha', revision,
                                  '--ci-sha', workflow, '--status', '--json'], capture_output=True, timeout=90)
            assert res.returncode == (0 if ok else 2)
            return json.loads(res.stdout)

        checksum = build.build(ROOT, verifier, scope, home/'expected')
        assert checksum == build.build(ROOT, verifier, scope, home/'copy')
        invalid = home/'copy/verifier.pyz'
        invalid.chmod(0o600)
        invalid.write_bytes(invalid.read_bytes()+b'!')
        invoke('copy', '--activate', False)
        invoke('expected', '--latest', False)
        for field, value in [('decision_sha256', 'e'*64), ('merged_sha', c.merge), ('subject_sha256', 'c'*64)]:
            build.build(ROOT, verifier, dict(scope, target=dict(target, **{field: value})), home/field)
            invoke(field, '--activate', False)
        assert work(False)['result'] == 'Blocked'
        damaged = ci.load_json(case.event)
        damaged['response']['assertion']['response']['signature'] = 'AAAA'
        case.event.write_bytes(ci.canonical(damaged))
        invoke('expected', '--activate', False)
        case.event.write_bytes(old[case.event.name])
        # A changed installed file must also block before an anchor can be written.
        installed = Path(release.__file__).with_name('observe.py')
        assert installed.resolve().is_relative_to(Path(sys.prefix)) and installed.stat().st_nlink == 1
        source = installed.read_bytes()
        try:
            installed.write_bytes(source+b'\n')
            invoke('expected', '--activate', False)
        finally:
            installed.write_bytes(source)
        assert not c.frozen.exists()
        print('Bad package, option, receipt, subject, main, signature and installed file rejected. Work still blocked.', flush=True)
        checked = invoke('expected', '--check')
        assert checked['status'] == 'verified_pending_activation' and not checked['work_released']
        assert checked['freeze_sha256'] is None and not checked['g1_frozen']
        assert {f.name: f.read_bytes() for f in c.ledger.iterdir()} == old
        print('Read-only preflight OK, no ledger changes', flush=True)
        fixture(dict(c.api, **{f'commits/{merged}/pulls?per_page=2': []}))
        invoke('expected', '--activate', False)
        assert not c.frozen.exists()
        fixture(c.api)
        active = invoke('expected', '--activate')
        assert active['g1_frozen'] and active['work_released'] and active['status']=='frozen'
        assert invoke('expected', '--status') == active
        invoke('expected', '--activate', False)
        frozen = c.frozen.read_bytes()
        assert {f.name: f.read_bytes() for f in c.ledger.iterdir() if f!=c.frozen} == old
        state = work(True)
        assert state['work_released'] and state['node']=='W_dac' and state['freeze_sha256']==active['freeze_sha256']
        assert not state['can_promote'] and not state['can_merge'] and not state['can_tapeout']
        print('Single Freeze, status and original unmodified Work reader OK', flush=True)
        case.revoke()
        invoke('expected', '--status', False)
        assert work(False)['result']=='Blocked' and c.frozen.read_bytes()==frozen
        print('Revocation stops both readers. Original receipt and anchor retained.', flush=True)
    finally:
        case.doCleanups()


if __name__ == '__main__':
    exercise()
