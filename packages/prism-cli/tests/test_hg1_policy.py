"""Guards on the trusted projection and on the set of authority-producing entry points."""
import ast
from collections import Counter
from pathlib import Path
import unittest

from prism_core import hg1
from prism_core._hg1_table import RULES

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parents[1]


def sites(tree):
    """Resolve static issuer imports, including direct, qualified and renamed calls."""
    aliases = {}
    modules = {'personal', 'hg1', 'hg2', 'hg2_ci', 'hg2_audit', 'hg2_originals', 'dac_rehearsal', 'dac_gates', 'gates', 'decision', 'hg2_review', 'undine_work', 'tt_origin', 'webauthn', 'approval', 'confirmation', '_hg1_table'}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = (node.module or '').split('.')[-1]
            for item in node.names:
                if item.name == '*' and module in modules:
                    raise ValueError('unclassified authority wildcard')
                if module in modules or item.name in modules:
                    aliases[item.asname or item.name] = (module+'.' if module in modules else '') + item.name
        elif isinstance(node, ast.Import):
            for item in node.names:
                if item.asname:
                    aliases[item.asname] = item.name.split('.')[-1]
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute)):
            first, *rest = ast.unparse(node.func).split('.')
            name = '.'.join([aliases.get(first, first), *rest])
            names.append(name.removeprefix('prism_runtime.').removeprefix('prism_core.'))
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if isinstance(key, ast.Constant) and not (isinstance(value, ast.Constant) and value.value is False):
                    names.append(key.value)
        if isinstance(node, ast.keyword) and not (isinstance(node.value, ast.Constant) and node.value.value is False):
            names.append(node.arg)
        for name in names:
            parent = parents[node]
            while parent in parents and not isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
                parent = parents[parent]
            yield name, getattr(parent, 'name', '<module>')


class HG1PolicyTests(unittest.TestCase):
    def test_exact_evidence_and_clock(self):
        for (phase, op), (result, checks) in RULES.items():
            facts = dict.fromkeys(checks.split(), True)
            self.assertEqual(hg1.transition(phase, op, facts), result)
            for check in facts:
                for wrong in (False, None, 1, 'true'):
                    self.assertIsNone(hg1.transition(phase, op, dict(facts, **{check: wrong})))
                self.assertIsNone(hg1.transition(phase, op, {k: True for k in facts if k != check}))
        self.assertIsNone(hg1.transition('frozen', 'tapeout', {}))
        self.assertIsNone(hg1.transition('unknown', 'work', {}))
        for now in (1, 86403, True, 2.0):
            self.assertFalse(hg1.timely(2, now))
        for now in (2, 86402):
            self.assertTrue(hg1.timely(2, now))
        self.assertFalse(hg1.timely(True, 2))

    def test_all_cli_entries_are_classified(self):
        tree = ast.parse((PACKAGE/'prism_runtime/cli.py').read_text())
        commands = [n.args[0].value for n in ast.walk(tree) if isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute) and n.func.attr == 'add_parser']
        # TT commands publish only local diagnostics and staging files. No authority sites below.
        self.assertCountEqual(commands, """
            dashboard init sync doctor launch dag-status gate-check work-receipt gate-ci hg1-request
            ci-verify hg1-intake hg1-decision hg1-trustful undine-work tt-stage tt-origin tt-inspect tt-rebuild
            tt-repo-check tt-rename-check tt-chip-import tt-chip-stage tt-chip-verify
            budget-audit eco prepare try-design select-winner
            work-pr review distill epoch-init epoch-transition ci-verifier oracle-l1 oracle-work oracle-dag oracle-amend hg2-layer0 hg2-decision hg2-dossier
            interview interview-check hg1-precheck work-controls ralplan ralplan-evidence ralplan-check hg1-dossier compile-graph pre-hg1-diff spice-check schema toolchain""".split())

    def test_aliases_and_dynamic_outputs_are_counted(self):
        for line in ('from .personal import append as save; save()', 'from .personal import append; append()',
                     'from . import personal as p; p.append()', 'import prism_runtime.personal as p; p.append()',
                     'import prism_runtime.personal; prism_runtime.personal.append()'):
            self.assertIn(('personal.append', '<module>'), list(sites(ast.parse(line))))
        self.assertIn(('dac_rehearsal.proof', '<module>'),
                      list(sites(ast.parse('from prism_core import dac_rehearsal as policy; policy.proof()'))))
        for line in ('dict(work_released=flag)', '{"work_released": flag}'):
            self.assertIn(('work_released', '<module>'), list(sites(ast.parse(line))))

    def test_authority_call_sites_and_positive_outputs(self):
        # A change to an issuer, ledger writer, or positive output needs an explicit mapping review.
        expected = {
            'confirmation.confirm': ['bridge.run', 'trustful.run'],
            'confirmation.confirm_direct': ['trustful.run'],
            'confirmation.confirm_v1_strict': ['bridge.run'],
            'confirmation.confirm_v1_trustful': ['trustful.run'],
            'confirmation.revoke': ['bridge.run', 'trustful.run'],
            'personal.register_owner': ['bridge.enroll', 'trustful.run'],
            'personal.append': ['confirmation.confirm', 'confirmation.confirm_direct',
                                'confirmation._confirm_v1_impl', 'confirmation.revoke'],
            'personal.store': ['approval.enroll', 'approval.decide_locked', 'approval.decide_locked',
                               'approval.activate_v1_freeze',
                               'epoch_transition.run_epoch_transition', 'epoch_transition.run_epoch_transition',
                               'epoch_transition.run_epoch_transition',
                               'undine_work.run', 'hg2_chip.prepare_strict_challenge',
                               'hg2_chip.record', 'hg2_chip.record'],
            'hg1.replay': ['personal.history'],
            'hg1.authority': ['approval.active_freeze', 'approval.verify_oracle_freeze_locked',
                              'approval.activate_v1_freeze', 'approval.activate_v1_freeze',
                              'approval.decide_locked', 'approval.decide_locked'],
            'approval.active_freeze': ['undine_work.active'],
            'undine_work.review_source': ['hg2_review._verified_subject'],
            'hg2.verify_freeze': ['undine_work.review_source'],
            '_verified_subject': ['hg2_review._review', 'hg2_review.select_review'],
            'hg2_ci.observe': ['hg2_review._review'],
            'hg2_audit.observe': ['hg2_review._review'],
            'hg2_audit.verified_run': ['hg2_review.select_review'],
            'hg2_review.select_review': [],
            'hg2_originals.bind': ['hg2_link.record', 'hg2_link.preflight'],
            'hg2_ci.verify_jobs': ['hg2_ci._observe'],
            'hg2_ci.check_assignment': ['hg2_ci._stable', 'dac_rehearsal.authorize', 'hg2_rehearsal._context'],
            'hg2_ci.execution': ['hg2.assess'],
            'hg2_ci.receipt': ['dac_rehearsal.proof'],
            'dac_rehearsal.proof': ['hg2_rehearsal.measure'],
            'hg2.remeasurement': ['dac_rehearsal.proof', 'hg2_measure.measure'],
            'tt_origin.observe_submission': ['hg2_review._review'],
            'approval.decide_locked': ['confirmation._snapshot', 'confirmation.confirm_direct',
                                       'confirmation.confirm_direct', 'entry.run'],
            'work_released': ['approval.decide_locked', 'approval.activate_v1_freeze',
                              'undine_work.run', 'oracle_runner.run_work_oracle', 'oracle_runner.run_chip_dag'],
            'g1_frozen': ['approval.decide_locked', 'approval.activate_v1_freeze'],
            'can_tapeout': ['hg2.assess', 'hg2_dossier.build_chip_layer0_signoff',
                            'hg2_dossier.build_chip_layer0_signoff'],
            'hg2.assess': ['hg2_review._review'],
            'dac_gates.pull': ['hg2.assess'],
            'gates.pull': ['dac_gates.pull', 'bank_gates.project'],
            # The reference graph is a separate domain. It has no HG1/HG2 consumer.
            'bank_gates.project': ['bank_ci.recheck'],
            'gates.project': ['bank_acceptance.project'],
            'gates.admit': [],
            'admit': ['gates.pull'],
            'decision.ci_fresh': ['hg2.assess'],
            'decision.tapeout': ['hg2.assess'],
            'decision.effect': ['hg2_review.ceremony', 'hg2_review.next_epoch', 'hg2_dossier.evaluate_human_decision'],
            'effect': ['decision.release', 'hg2_review.ceremony', 'hg2_dossier.evaluate_human_decision',
                       'hg2_chip.prepare_strict_challenge',
                       'hg2_chip.record', 'hg2_chip.record', 'hg2_chip.verify_preship'],
            'decision.file_digests': ['hg2_review.preflight'],
            'hg2_review.ceremony': ['hg2_link.record'],
            'hg2_review.preflight': ['hg2_link.preflight'],
            'decision.release': ['hg2_review.preflight'],
            'hg2_review._save': [],
            '_save': ['hg2_review.ceremony'],
            'webauthn.verify_hg2': ['hg2_review.ceremony', 'hg2_review.preflight', 'hg2_review.next_epoch'],
            'webauthn.verify_chip_hg2': ['hg2_chip._hg2_records', 'hg2_chip.record', 'personal._verify_epoch_transition_bundle'],
            'webauthn.verify_freeze_attestation': [
                'approval.export_freeze_attestation_locked', 'approval.verify_freeze_attestation',
            ],
            'hg2_review.next_epoch': [],
            '_verify_assertion': ['webauthn.verify', 'webauthn.verify_hg2', 'webauthn.verify_chip_hg2',
                                  'webauthn.verify_freeze_attestation'],
            'webauthn._verify_assertion': [],
            'can_ship': ['hg2_review.preflight', 'hg2_chip.verify_preship'],
        }
        actual: Counter = Counter()
        paths = list((PACKAGE/'prism_runtime').rglob('*.py')) + list((PACKAGE/'prism_core').rglob('*.py'))
        helpers = ('bridge', 'confirm', 'windows', 'hg2_dialog', 'hg2_link', 'hg2_session')
        paths += [ROOT/'tools/yubikey'/f'{name}.py' for name in helpers]
        paths.append(ROOT/'tools/hg1_postmerge/entry.py')
        paths += [p for p in (ROOT/'ci/undine').glob('*.py') if not p.name.startswith('test_')]
        for path in paths:
            for name, function in sites(ast.parse(path.read_text())):
                if name in expected:
                    actual[name, path.stem+'.'+function] += 1
        self.assertEqual(actual, Counter((key, site) for key, sites in expected.items() for site in sites))
