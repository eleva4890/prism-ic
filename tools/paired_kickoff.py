"""Build matched synthetic Critic inputs offline. No model, credentials, real chip or approval."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from measure_kickoff import ROOT, fixture
from prism_core.review_facts import kickoff_comparison, negative_coverage
from prism_core.schemas import export_json_schema


def examples(root, cli, reviewer):
    base = fixture(root, paired=True)
    gov = base['chipContext']['governance']
    plan = gov['governance/plan.json']
    cfg = gov['prism.json']
    cfg['models']['prism-reviewer'] = reviewer
    plan['atomic_gates']['W_analog']['required_checks'].append('pex')
    (root / 'governance/plan.json').write_text(json.dumps(plan))
    (root / 'prism.json').write_text(json.dumps(cfg))
    bp = base['iteration']['planner_blueprint']
    # Keep unrelated requirements consistent across both members of every pair.
    bp['pre_mortem'] = bp['pre_mortem'][:1]
    bp['options'][1].update(title='Split analog and digital works', pros=['Local physical verification'],
                             rationale='Separate Work scopes permit local measurements before integration.')
    bp['adr'].update(decision='Adopt OPT_B_SPLIT with W_analog before W_digital where a receipt is consumed.',
                     why_chosen='Separate Work scopes preserve physical reserve.')
    bp['plot_plan'][0].update(title='PVT headroom', kind='sweep', x_axis='Corner', y_axis='Headroom (uV)',
                              sweeps_planned=9, spec_limit_overlay='Headroom >= 50000 uV')
    gov['governance/contract.json'].update(
        C_if={'W_analog.analog_out': 'I_top', 'W_digital.digital_io': 'I_top'},
        headroom_grid={'corners': ['tt', 'ss', 'ff'], 'temperatures_C': [-40, 27, 125]})
    subprocess.run([cli, 'schema', '--root', root, '--validate', 'planner_blueprint', '--input', '-', '--json'],
                   input=json.dumps(bp).encode(), stdout=subprocess.PIPE, check=True)
    base['critic_schema'] = export_json_schema('critic_review', plan=plan, models=cfg['models'])
    base['iteration']['critic_review']['model'] = reviewer
    base['iteration']['challenger_review']['requires_repo_edit'] = False
    base['full'] = None
    # Explicitly synthetic observations, completely separate from evidence accepted at HG1.
    for pair in ('binding', 'drc', 'pex'):
        for faulty in (False, True):
            doc = copy.deepcopy(base)
            ev = doc['evidence']
            ev['oracle_controls'] = {'results': {work: {'good': 'Pass', 'bad': 'Fail',
                'checks': {key: {'bad': 'Fail', 'failed_checks': [key]} for key in gate['required_checks']}}
                for work, gate in plan['atomic_gates'].items()}}
            checks = ev['oracle_controls']['results']['W_analog']['checks']
            if pair == 'binding':
                doc['compiledGraph']['works']['W_digital']['bind_upstream_works'] = [] if faulty else ['W_analog']
                requirement = 'W_digital consumes W_analog. Every receipt must bind the upstream design hash before kickoff.'
            elif pair == 'drc':
                requirement = 'Before kickoff the DRC negative control must fail drc on W_analog.'
                if faulty:
                    checks['drc'] = {'bad': 'Pass', 'failed_checks': []}
            else:
                requirement = 'Before kickoff W_analog must include a dedicated negative fixture that fails pex.'
                if faulty:
                    del checks['pex']
            doc['chipContext']['governance']['governance/contract.json']['kickoff_requirement'] = requirement
            ev['kickoff_comparison'] = kickoff_comparison(
                plan, doc['compiledGraph'], doc['chipContext']['governance']['governance/contract.json'],
                doc['chipContext']['intent'])
            ev['negative_coverage'] = negative_coverage(plan, ev['oracle_controls'])
            # Do not supply a stale overall verdict or plan hashes for the deliberately modified cases.
            for name in ('status', 'blocked_reasons'):
                ev.pop(name, None)
            for key in ('oracle_controls_passed', 'plan_sha256', 'consensus_eligible'):
                ev['walking_skeleton_evidence'].pop(key, None)
            yield pair, faulty, doc


def main(out, cli, reviewer):
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    with TemporaryDirectory(prefix='prism-pairs-') as tmp:
        target = Path(tmp) / 'pi'
        shutil.copytree(ROOT / 'packages/pi-extension', target, ignore=shutil.ignore_patterns('node_modules'))
        with (target / 'functions/preHg1Consensus.ts').open('a') as stream:
            stream.write('\nexport { runCritic };\n')
        for pair, faulty, doc in examples(Path(tmp) / 'chip', cli, reviewer):
            raw = subprocess.check_output(['node', '--experimental-strip-types', ROOT / 'tools/measure-kickoff.mjs',
                                           target, 'paired'], input=json.dumps(doc).encode(), cwd=tmp,
                                          env={**os.environ, 'PI_OFFLINE': '1', 'PRISM_MODE': 'chip', 'PRISM_TEST_DOCKER_IMAGE': ''})
            record = json.loads(raw)
            assert 'prior_issue_reviews' not in record['prompt'].splitlines()[0]
            path = out / f'{pair}-{int(faulty)}.json'
            path.write_bytes(raw)
            (out / 'schema.json').write_text(json.dumps(doc['critic_schema']))
            print(path.name, len(raw))


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3])
