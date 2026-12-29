"""Disposable Git only. The branch lookup and Pi transport are offline test doubles."""
import json
import os
from hashlib import sha256
from unittest.mock import patch
from copy import deepcopy
from prism_runtime import hg2_audit

from prism_core.canonical import canonical, digest
from prism_runtime import verification_release as release
from prism_runtime.oracle_amendment_runner import amendment_signer_fingerprint
from tests.test_rev51_contract import make_plan, measured_g1, _controls


def configure(test, repo, ext, git):
    from tests.test_adversarial_p0_budget import _minimal_gds
    ledger = ext/'epoch.json'
    folder = ext/'owner'
    files = repo/'governance/plan.json'
    plan = json.loads(files.read_bytes())
    c = make_plan()['design_contract']
    c['distribution'] = dict(repository_id=77, signer_sha256=amendment_signer_fingerprint(folder),
                             ledger_path_sha256=sha256(os.fsencode(ledger.resolve())).hexdigest())
    c['inspection'] = dict(node='I_top' if 'integration_gate' in plan else 'W_digital', gds='final_gds.gds', schematic='top.sch')
    plan['compute_budget']['hg2_cpu_minutes'] = 10
    plan['design_contract'] = c
    rule = c['requirements'].pop('R1')
    for idx, (metric, limit) in enumerate([('area_um2', 50000), ('idd_ua', 500)], 1):
        c['requirements'][f'MUST-{idx:02d}'] = dict(rule, metric=metric, check='func_tb', node='W_digital',
            qualification_id='R1', unit='', limit_scaled=limit, domain={'corner':['tt']},
            conditions={'tt':{'corner':'tt'}}, calculation='resource measurement', evidence='resources.json')
    c['qualification']['R1']['kind'] = 'numeric'
    files.write_bytes(canonical(plan))
    (repo/'verify/run_l1.py').write_text('print(' + repr(json.dumps(measured_g1())) + ')')
    work = repo/'verify/run_work.py'
    insert = """
if art_dir and 'PRISM_EFFECTIVE_PLAN_SHA256' in os.environ:
    def emit(name, body):
        data = json.dumps(body, sort_keys=True).encode()
        (Path(art_dir)/name).write_bytes(data)
        out['artifacts'][name] = hashlib.sha256(data).hexdigest()
    emit('resources.json', out['budget_usage'])
    rows = {rid:dict(tt=dict(point=spec['conditions']['tt'], valid=True, value=out['budget_usage'][spec['metric']],
                    contract_sha256=key, idealizations=[], file='resources.json', sha256=out['artifacts']['resources.json']))
            for rid, (spec, key) in bound.items()}
    emit('prism_review.json', dict(schema='prism.review-measurements/v1', node='W_digital',
        requirements=rows, frozen_commit=os.environ['PRISM_FROZEN_COMMIT'],
        candidate_commit=os.environ['PRISM_CANDIDATE_COMMIT'], plan_sha256=os.environ['PRISM_EFFECTIVE_PLAN_SHA256'],
        oracle_tree_sha256=os.environ['PRISM_ORACLE_TREE_SHA256']))
"""
    bound = {k: (v, digest(v)) for k, v in c['requirements'].items()}
    work.write_text(work.read_text().replace('print(json.dumps(out))','bound = '+repr(bound)+insert+'print(json.dumps(out))'))
    if 'integration_gate' in plan:
        for variant in ('good', 'bad'):
            src = repo/'verify/fixtures/W_digital'/variant/'rtl/sar_ctrl.v'
            dst = repo/'verify/fixtures/I_top'/variant/'workspace/cells/W_digital/rtl/sar_ctrl.v'
            dst.parent.mkdir(parents=True)
            dst.write_bytes(src.read_bytes())
        top = repo/'verify/run_integration.py'
        sch = b'v {xschem version=3.4.5 file_version=1.2}\nN 0 0 1 0 {}'
        top.write_text(top.read_text().replace('b"TOP-GDS-" + rtl.encode("utf-8")', repr(_minimal_gds('top')))
                       .replace('print(json.dumps(out))',
                                f"""if art_dir:
    (Path(art_dir)/'top.sch').write_bytes({sch!r})
    out['artifacts'].update({{'top.sch':hashlib.sha256({sch!r}).hexdigest(), 'final_gds.gds':gds_sha}})
print(json.dumps(out))"""))
    _controls(repo, plan)
    git(repo, 'add', '.')
    git(repo, 'commit', '-qm', 'prepare executable contract and controls')
    head = git(repo, 'rev-parse', 'HEAD')
    # Caller owns the temporary toolchain environment. Do not restore its
    # expired directory at unittest cleanup, after patch.dict has exited.
    os.environ.update(PRISM_EPOCH_LEDGER=str(ledger), PRISM_AMENDMENTS_FOLDER=str(folder))

    def stage(qualification, manifest):
        output = ext/'distribution'
        release.export(repo, head, head, folder, output, qualification, hg1_manifest=json.loads(manifest.read_bytes()))
        with patch.dict(os.environ, GIT_INDEX_FILE=str(ext/'release-index')):
            git(repo, '--work-tree='+str(output), 'add', '--all', '--', '.')
            tree = git(repo, 'write-tree')
            tip = git(repo, 'commit-tree', tree, '-m', 'signed generation zero')
        lookup = patch.object(release, 'remote_head', return_value=tip)
        test.verifier_lookup = lookup.start()
        test.addCleanup(lookup.stop)

    test.stage_publication = stage
    return head


def records(root, run, request, audit, models):
    role = 'prism-reviewer'
    key = 'agent/work_review'
    model = {'provider': 'openai-codex', 'model': 'gpt-6.3-astra', 'thinking': 'high'}
    setup = {'cwd': str(root), 'model': model, 'tools': ['workflow_result'], 'hookNames': ['prismGuard'],
             'resourceSelectors': {'tools': [], 'skills': [], 'extensions': []}}
    session = {'sessionId': '33333333-3333-3333-3333-333333333333', 'transport': 'local'}
    attempt = {'attempt': 1, 'setup': setup, 'transport': 'local', 'session': session}
    agent = {'label': 'work_review', 'name': 'work_review', 'resultPath': key, 'model': model,
             'state': 'completed', 'attempts': 1, 'tools': [], 'toolCalls': [], 'attemptDetails': [attempt]}
    agent['prompt'] = request['instruction']+'\n'+canonical(request['facts']).decode()
    state = {'id': run.name, 'sessionId': run.parent.parent.name, 'cwd': str(root), 'state': 'completed',
             'workflowName': 'tapeout-gate', 'delivery': {'mode': 'foreground', 'state': 'delivered'},
             'agents': [agent], 'agentSessions': [deepcopy(session)],
             'usage': {'agentLaunches': 1}, 'budget': {'agentLaunches': {'hard': 1}}}
    config = {'label': 'work_review', 'model': model, 'projectTrusted': True, 'tools': [], 'contextFiles': []}
    snapshot = {'identityVersion': 6, 'metadata': {'name': 'tapeout-gate'}, 'launchMode': 'foreground',
                'script': hg2_audit.WRAPPER, 'args': {'work_review_sha256': digest(request)},
                'modelAliases': dict(models), 'settings': {'modelAliases': dict(models)}, 'tools': [],
                'agentConfigurations': {key: config}, 'budget': deepcopy(state['budget'])}
    assert model['provider']+'/'+model['model']+':'+model['thinking'] == models[role]
    result = {'report': {'schema': 'prism.chip-review-result/v1', 'request_sha256': digest(request),
                         'facts_sha256': request['facts_sha256'], 'audit': audit}, 'archive': {}}
    values = {key: audit, 'function/prismTapeoutGate/1': result}
    journal = {'completed': {k: {'path': k, 'value': deepcopy(v)} for k, v in values.items()},
               'awaiting': {}, 'decisions': {}}
    return {'state.json': state, 'snapshot.json': snapshot, 'journal.json': journal, 'result.json': result}


def encode(documents):
    return {'workflow.js': hg2_audit.WRAPPER.encode(), **{k: canonical(v) for k, v in documents.items()}}


def install_controller(test, repo, ext, layer, hg1, engine, ci, audit):
    from prism_runtime import chip_audit, intake
    from prism_runtime.git_snapshot import Revision
    from prism_runtime.documents import parse_json
    parent = json.loads(hg1.read_bytes())
    files = Revision.at(repo, parent['commit_sha']).read_head()
    models = parse_json(files['prism.json'])['models']
    req = chip_audit.audit_request(chip_audit._facts(layer, files, files, parent), files, [], models, engine, ci)
    run = ext/'11111111-1111-4111-8111-111111111111/runs/22222222-2222-4222-8222-222222222222'
    run.mkdir(parents=True)
    raw = encode(records(repo, run, req, audit, models))
    for fn, ret in [('controller', 1101), ('controller_records', raw)]:
        transport = patch.object(intake, fn, return_value=ret)
        transport.start()
        test.addCleanup(transport.stop)
    return run


def exercise_generations(test, repo, ext, git, run_cli, head, candidate, manifest):
    from prism_core.oracle_amendment import AMENDMENT_SCHEMA
    from prism_runtime.git_snapshot import Revision
    from prism_runtime.oracle_tree import oracle_tree_digest
    from prism_runtime.oracle_amendment_runner import load_verified_amendments
    folder = ext/'owner'
    args = ['--root', str(repo), '--folder', str(folder), '--json']
    source = repo/'verify/run_work.py'
    good = source.read_text()
    bad = good.replace('value=x*2', 'value=x*2+1')
    test.assertNotEqual(bad, good)
    last = head
    previous = test.verifier_lookup.return_value
    for i, content in enumerate((bad, good), 1):
        source.write_text(content)
        git(repo, 'add', 'verify/run_work.py')
        git(repo, 'commit', '-qm', 'exercise verifier generation '+str(i))
        rev = git(repo, 'rev-parse', 'HEAD')
        proposal = dict(schema=AMENDMENT_SCHEMA, epoch=1, amendment_id='r'+str(i), frozen_commit=head,
            changed_files=['verify/run_work.py'], affected_works=['W_digital'],
            base_oracle_tree_sha256=oracle_tree_digest(Revision.at(repo, last).read_head()),
            new_oracle_tree_sha256=oracle_tree_digest(Revision.at(repo, rev).read_head()),
            estimated_reverify_cpu_minutes=1, direction='bugfix', reason='exercise recovery')
        change = ext/'proposal.json'
        change.write_bytes(canonical(proposal))
        approve = ['oracle-amend', 'approve', *args, '--amendment', str(change), '--amended-oracle-revision']
        rc, _ = run_cli([*approve, last])
        test.assertEqual(rc, 2)
        test.assertEqual(len(load_verified_amendments(folder)), i-1)
        rc, data = run_cli([*approve, rev])
        test.assertEqual(rc, 0, data)
        call = ['oracle-work', '--root', str(repo), '--frozen', head, '--candidate', candidate,
                '--work', 'W_digital', '--repo-id', '77', '--json']
        rc, blocked = run_cli(call)
        test.assertEqual(rc, 2, blocked)
        output = ext/f'public-{i}'
        rc, row = run_cli(['oracle-amend', 'stage', *args, '--frozen-commit', head, '--hg1-manifest', str(manifest),
                           '--release-out', str(output), '--previous-release', previous, '--amended-oracle-revision', rev])
        test.assertEqual(rc, 1 if i == 1 else 0, row)
        test.assertEqual(row['qualified'], i==2)
        with patch.dict(os.environ, GIT_INDEX_FILE=str(ext/'release-index')):
            git(repo, '--work-tree='+str(output), 'add', '--all', '--', '.')
            tree = git(repo, 'write-tree')
            previous = git(repo, 'commit-tree', tree, '-p', previous, '-m', 'generation '+str(i))
        test.verifier_lookup.return_value = previous
        rc, result = run_cli(call)
        test.assertEqual(rc, 2 if i == 1 else 0, result)
        if i == 2:
            test.assertEqual(result['gate']['result'], 'Pass')
        last = rev
    history = [json.loads(p.read_bytes()) for p in folder.glob('qualification-*.json')]
    test.assertEqual(sorted(r['qualified'] for r in history), [False, True])
    test.assertTrue(all(r['cpu_end_ms'] > r['cpu_start_ms'] for r in history))
