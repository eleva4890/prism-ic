"""Measure PRISM's actual Critic role + hook + Worker prompt. Local history, no inference."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'packages/prism-cli'
sys.path[:0] = [str(CLI), str(CLI / 'tests')]


def fixture(root, *, paired=False):
    from test_pre_hg1 import _build_ralplan_from_evidence, _git, _init_chip_repo, _install_control_oracle, _sample_intent

    from prism_core.dag import compile_dag
    from prism_core.graph_compiler import compile_execution_graph
    from prism_core.pre_hg1 import evaluate_interview_ambiguity
    from prism_core.pre_hg1_diff import compute_pre_hg1_condition_diff
    from prism_core.schemas import export_json_schema
    from prism_runtime.documents import parse_dag, parse_quantities
    from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass

    _init_chip_repo(root)
    _install_control_oracle(root)
    for work, area, idd in [('W_analog', 18000, 20), ('W_digital', 16000, 12)]:
        for variant in ('good', 'bad'):
            path = root / 'verify/fixtures' / work / variant
            path.mkdir(parents=True)
            (path / 'design.json').write_text(json.dumps(dict(implemented=True, area_um2=area, idd_ua=idd,
                                                             drc_clean=True, functional_pass=variant == 'good')))
        target = root / 'workspace/cells' / work / 'design.json'
        design = json.loads(target.read_bytes())
        design.update(implemented=True, drc_clean=True, functional_pass=True)
        target.write_text(json.dumps(design))
    _git(root, 'add', 'verify', 'workspace')
    _git(root, 'commit', '-qm', 'Synthetic controls')
    intent = _sample_intent()
    if paired:
        intent['project'] = 'Synthetic paired audit'
        intent['specifications'][0]['conditions'] = 'tt, ss, ff each at -40, 27 and 125 degC'
        intent['tradeoff_hierarchy'].update(
            non_negotiable=['SPEC-01 headroom and SPEC-02 area limits'],
            frozen_at_hg1=['C_if port map', 'PVT/PEX testbenches', 'Total spend cap'])
    evidence = run_ralplan_evidence_pass(root, intent_spec=intent)
    assert evidence['status'] == 'EVIDENCE_READY'
    iteration = _build_ralplan_from_evidence(intent, evidence)['iterations'][0]
    gov = {}
    for name in ['prism.json', 'governance/contract.json', 'governance/plan.json', 'governance/dag.yaml', 'governance/budget.yaml']:
        raw = (root / name).read_text()
        gov[name] = json.loads(raw) if name.endswith('.json') else raw
    graph = compile_execution_graph(compile_dag(parse_dag(gov['governance/dag.yaml'].encode())), gov['governance/plan.json'],
                                    parse_quantities(gov['governance/budget.yaml'].encode()), models=gov['prism.json']['models'])

    def limits(n):
        return {'verify/limits.py': '\n'.join(f'LIM_{i}_MAX = {n}' for i in range(86)).encode()}

    preview, full = [compute_pre_hg1_condition_diff(limits(10), limits(20), full=flag) for flag in (False, True)]
    assert len(preview['relaxations']) == 64 and len(full['relaxations']) == 86
    assert all(len(x['detail']) <= 240 and max(len(x['before']), len(x['after'])) <= 160 for x in preview['relaxations'])
    return dict(critic_schema=export_json_schema('critic_review'), iteration=iteration, evidence=evidence, preview=preview, full=full, compiledGraph=graph,
                interview=evaluate_interview_ambiguity(intent), chipContext=dict(intent=intent, governance=gov))


def check_captured_cases(sample):
    """Replay the exact normalized ballots delivered by Pi to schema --validate."""
    from test_pre_hg1 import _build_ralplan_from_evidence

    from prism_core.pre_hg1 import evaluate_pre_hg1_gate
    from prism_core.schemas import validate_structured_output

    tests = ROOT / 'packages/pi-extension/tests'
    items = json.loads((tests / 'kickoff-cases.json').read_bytes())
    cases = {case['id']: case for case in items}
    assert len(cases) == len(items) == 10, 'expected ten distinct diagnostic cases'
    snapshot = sample['evidence']['snapshot_sha256']
    env = {**os.environ, 'PI_OFFLINE': '1', 'PRISM_SYNTHETIC_KICKOFF_SNAPSHOT': snapshot}
    out = subprocess.check_output(['node', '--experimental-strip-types', '--test', '--test-reporter=tap',
                                   '--test-name-pattern=ten synthetic kickoff', 'prehg1_split.test.mjs'], env=env, cwd=tests)
    intent = sample['chipContext']['intent']
    plan = sample['chipContext']['governance']['governance/plan.json']
    for line in out.splitlines():
        if not line.startswith(b'# PRISM-SYNTHETIC '):
            continue
        captured = json.loads(base64.b64decode(line.split()[-1], validate=True))
        case = cases.pop(captured['id'])
        answer = captured['answer']
        assert validate_structured_output('critic_review', answer)['valid'], case['id']
        assert answer['snapshot_sha256'] == snapshot
        for key, value in case['evidence'].items():
            if key == 'kickoff_comparison':
                assert captured[key] == value, case['id']
            else:
                assert captured['measured'][key] == value, case['id']
        ev = dict(sample['evidence'])
        ev['walking_skeleton_evidence'] = {**ev['walking_skeleton_evidence'],
                                           **captured['measured'].get('walking_skeleton_evidence', {})}
        rp = _build_ralplan_from_evidence(intent, ev)
        rp['iterations'][0]['critic_review'] = answer
        gate = evaluate_pre_hg1_gate(intent_spec=intent, ralplan=rp, plan=plan, expected_snapshot_sha256=snapshot)
        assert bool(gate['review_dissent']) == (answer['verdict'] == 'REJECT'), case['id']
        assert gate['freeze_allowed'] == (not gate['pending_checks'] and not gate['hard_blockers']), case['id']
    assert not cases, cases.keys()
    print(f'{len(items)} synthetic cases: evidence delivery and mock ballot wiring only (no model inference)')


def check_mechanical_control(root):
    """A verifier that passes the bad fixture must stop before a ballot can be requested."""
    from test_pre_hg1 import _git
    from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass

    oracle = root / 'verify/run_work.py'
    lines = oracle.read_text().splitlines()
    assert sum(line.startswith('ok = ') for line in lines) == 1
    oracle.write_text('\n'.join('ok = True' if line.startswith('ok = ') else line for line in lines) + '\n')
    _git(root, 'add', 'verify/run_work.py')
    _git(root, 'commit', '-qm', 'Synthetic non-discriminating control')
    blocked = run_ralplan_evidence_pass(root)
    assert blocked['status'] == 'MECHANICAL_BLOCKED', blocked['status']
    assert any(reason['code'] == 'WORK_CONTROLS_FAILED' for reason in blocked['blocked_reasons'])
    print('Mechanical control: Work verifier accepting the bad fixture stopped before inference')


def main():
    history = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT
    with TemporaryDirectory(prefix='prism-kickoff-') as tmp:
        sample = fixture(Path(tmp) / 'chip')
        check_captured_cases(sample)
        check_mechanical_control(Path(tmp) / 'chip')
        historical = dict(sample, evidence={k: v for k, v in sample['evidence'].items() if k != 'kickoff_comparison'})
        baseline = None
        for ref in ['e0704acc3e606937f0030d122c0d0c06ea42bc47', 'b3814d4059fe5cc415710488d63d65f72cf4d657', 'candidate']:
            target = Path(tmp) / ref
            target.mkdir()
            if ref == 'candidate':
                shutil.copytree(ROOT / 'packages/pi-extension', target / 'pi', ignore=shutil.ignore_patterns('node_modules'))
            else:
                path = 'packages/pi-extension/'
                archive = subprocess.check_output(['git', '-C', history, 'archive', ref, path])
                subprocess.run(['tar', '-xf', '-', '-C', target], input=archive, check=True)
                (target / path).rename(target / 'pi')
            # The temporary copy only exports the production entry point for observation.
            with (target / 'pi/functions/preHg1Consensus.ts').open('a') as stream:
                stream.write('\nexport { runCritic };\n')
            env = {**os.environ, 'PI_OFFLINE': '1', 'PRISM_MODE': 'chip', 'PRISM_TEST_DOCKER_IMAGE': ''}
            data = json.dumps(sample if ref == 'candidate' else historical).encode()
            raw = subprocess.check_output(['node', '--experimental-strip-types', ROOT / 'tools/measure-kickoff.mjs',
                                           target / 'pi', ref[:7]], input=data, env=env, cwd=target)
            sizes = json.loads(raw)
            baseline = baseline or sizes['bytes']
            print(ref[:9], sizes, f"{sizes['bytes'] * 100 / baseline:.1f}% of baseline")


if __name__ == '__main__':
    main()
