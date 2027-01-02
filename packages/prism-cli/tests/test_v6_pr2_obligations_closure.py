"""Tests for PRISM v6.0 PR 2: contract-derived obligation closure, NO_NEW_FINDING, reacquisition, and domain warnings."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import canonical, digest
from prism_core.design_contract import continuous_endpoint_warnings, validate_contract
from prism_core.hg2_dossier import build_chip_layer0_signoff
from prism_core.obligations import (
    apply_audit_finding_to_hold,
    closure_status,
    contract_items,
    no_new_finding_preserves_pending,
    obligation_next_open,
    obligation_predicate_closed,
    requirement_margin,
)
from prism_runtime.evidence_reacquire import (
    OBLIGATION_REACQUISITION_SCHEMA,
    reacquire_and_evaluate_obligations,
)
from prism_runtime.hg1_precheck import diagnose
from prism_runtime.oracle_runner import ARTIFACT_MANIFEST_SCHEMA


def _case(n: int) -> dict:
    return {
        'input': f'verify/fixtures/g1/{n}',
        'sha256': sha256(str(n).encode()).hexdigest(),
        'expected': {'value': n * 2},
    }


def _vref_rule(*, node: str = 'W_bgr', check: str = 'vref_min', limit_scaled: int = 11400, **overrides) -> dict:
    rule = {
        'mode': 'deterministic',
        'node': node,
        'check': check,
        'metric': 'vref_uv',
        'owner': 'analog_owner',
        'stimulus': 'nominal_startup',
        'window': 'steady',
        'calculation': 'dc_avg',
        'rounding': 'exact',
        'invalid_policy': 'reject',
        'evidence': 'vref.dat',
        'direction': 'min',
        'limit_scaled': limit_scaled,
        'scale': 10000,
        'unit': 'V',
        'idealizations': [],
        'domain': {
            'temp': {'min': -40, 'max': 85, 'unit': 'C'},
            'corner': ['tt', 'ss'],
        },
        'conditions': {
            '0': {'temp': -40, 'corner': 'tt'},
            '1': {'temp': 85, 'corner': 'tt'},
            '2': {'temp': -40, 'corner': 'ss'},
            '3': {'temp': 85, 'corner': 'ss'},
        },
    }
    rule.update(overrides)
    return rule


def _make_contract_plan(rule: dict | None = None, *, extra_obligations: list[dict] | None = None, schema: str = 'prism.design-contract/v1') -> dict:
    req = rule if rule is not None else _vref_rule()
    node = req['node']
    check = req['check']
    obligations = list(extra_obligations or [
        {
            'id': 'OBL_VREF',
            'node': node,
            'check': check,
            'requirement_id': 'R_VREF',
            'summary': 'BGR reference voltage >= 1.1400 V across temp/corner',
            'source': 'spec',
            'owner': 'analog_owner',
            'evidence': req['evidence'],
            'criterion': 'all planned corners >= 1.1400 V',
            'scope': 'W_bgr',
        }
    ])
    return {
        'epoch': 1,
        'atomic_gates': {
            node: {'required_checks': [check], 'oracle_cmd': 'verify/run_work.py'},
        },
        'design_contract': {
            'schema': schema,
            'requirements': {'R_VREF': req},
            'obligations': obligations,
            'inspection': {'node': node, 'schematic': 'top.sch', 'gds': 'top.gds'},
            'probes': {'functional': _case(1), 'environment': _case(2), 'feasibility': _case(3)},
            'qualification': {
                'R_VREF': {
                    'kind': 'numeric',
                    'source': 'independent',
                    'cases': {'good': _case(4), 'bad': _case(5), 'boundary': _case(6), 'missing': _case(7)},
                }
            },
        },
    }


def _build_bundle(
    plan: dict,
    *,
    values: dict[str, int | str] | None = None,
    valid_map: dict[str, bool] | None = None,
    specific_check: str = 'Pass',
    parent_check: str = 'Pass',
    closure_result: str = 'Pass',
    contract_sha_override: str | None = None,
    idealizations_override: list[str] | None = None,
    mc_samples: dict[str, list[dict]] | None = None,
    omit_conditions: tuple[str, ...] = (),
    frozen_commit: str = 'a' * 40,
) -> tuple[dict, dict, dict, dict, dict, bytes, bytes]:
    contract = plan['design_contract']
    rule = contract['requirements']['R_VREF']
    item = contract_items(contract)[0]
    node, check = item['node'], item['check']
    keys = {
        'frozen_commit': frozen_commit,
        'candidate_commit': 'b' * 40,
        'plan_sha256': digest(plan),
        'oracle_tree_sha256': 'd' * 64,
    }
    ev_name = rule['evidence']
    rule_digest = digest(rule)

    if rule.get('evidence_format') == 'condition-values/v1':
        assert values is not None
        raw_ev_obj = {
            'schema': 'prism.condition-values/v1',
            'contract_sha256': rule_digest,
            'values': {k: values[k] for k in rule['conditions']},
        }
        ev_bytes = canonical(raw_ev_obj)
        ev_sha = digest(raw_ev_obj)
    else:
        ev_bytes = b'measured-evidence-payload\n'
        ev_sha = sha256(ev_bytes).hexdigest()

    rows = {}
    for cid, pt in rule['conditions'].items():
        if cid in omit_conditions:
            continue
        row = {
            'point': pt,
            'contract_sha256': contract_sha_override if contract_sha_override is not None else rule_digest,
            'valid': True if valid_map is None else valid_map.get(cid, True),
            'file': ev_name,
            'sha256': ev_sha,
            'idealizations': [] if idealizations_override is None else list(idealizations_override),
        }
        if mc_samples is not None:
            row['samples'] = mc_samples[cid]
        else:
            row['value'] = 11450 if values is None else values[cid]
        rows[cid] = row

    doc = {
        **keys,
        'node': node,
        'schema': 'prism.review-measurements/v1',
        'closures': [{
            **keys,
            'check': check,
            'obligation_id': item['obligation_id'],
            'obligation_sha256': digest(item),
            'evidence': ev_name,
            'sha256': ev_sha,
            'result': closure_result,
        }],
        'requirements': {'R_VREF': rows},
    }
    doc_bytes = canonical(doc)
    doc_sha = sha256(doc_bytes).hexdigest()
    files_meta = {
        ev_name: {'sha256': ev_sha, 'bytes': len(ev_bytes), 'relpath': f'{node}/{ev_name}'},
        'prism_review.json': {'sha256': doc_sha, 'bytes': len(doc_bytes), 'relpath': f'{node}/prism_review.json'},
    }
    archive = {**keys, 'schema': ARTIFACT_MANIFEST_SCHEMA, 'nodes': {node: {'files': files_meta}}}
    meas = {
        'checks': {check: parent_check, 'closure:' + digest(item): specific_check},
        'artifacts': {ev_name: ev_sha, 'prism_review.json': doc_sha},
    }
    report = {
        **keys,
        'artifact_manifest_sha256': digest(archive),
        'work_results': {node: {'measurement': meas}},
    }
    return item, report, {node: doc}, archive, meas, ev_bytes, doc_bytes


def _write_archive(art_dir: Path, node: str, ev_name: str, ev_bytes: bytes, doc_bytes: bytes, archive: dict) -> None:
    node_dir = art_dir / node
    node_dir.mkdir(parents=True, exist_ok=True)
    (node_dir / ev_name).write_bytes(ev_bytes)
    (node_dir / 'prism_review.json').write_bytes(doc_bytes)
    (art_dir / 'artifact_manifest.json').write_bytes(canonical(archive))


def _git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(['git', *args], cwd=cwd, text=True).strip()


class ContractDerivedClosureTests(unittest.TestCase):
    def test_numeric_closure_pass_fail_and_non_override(self) -> None:
        plan = _make_contract_plan()
        validate_contract(plan)
        contract = plan['design_contract']

        # Normal passing evidence -> closed.
        item, report, docs, archive, _, _, _ = _build_bundle(
            plan, values={'0': 11420, '1': 11410, '2': 11400, '3': 11405},
        )
        self.assertEqual(
            closure_status(item, report=report, documents=docs, archive=archive, archive_sha=digest(archive), contract=contract),
            'closed',
        )

        # AB-5/AB-6 violation (11388 < 11400) -> failed EVEN IF oracle closure + parent check claim Pass.
        item, report, docs, archive, _, _, _ = _build_bundle(
            plan, values={'0': 11420, '1': 11410, '2': 11388, '3': 11405},
            specific_check='Pass', parent_check='Pass', closure_result='Pass',
        )
        self.assertEqual(
            closure_status(item, report=report, documents=docs, archive=archive, archive_sha=digest(archive), contract=contract),
            'failed',
        )

        # Passing numeric values CANNOT override missing oracle closure pass, parent Fail, stale plan, or bad archive SHA.
        for label, kwargs, expected in (
            ('missing_oracle_closure', {'specific_check': 'Unverified'}, 'unverified'),
            ('failed_parent_check', {'parent_check': 'Fail'}, 'unverified'),
            ('stale_contract_sha', {'contract_sha_override': '0' * 64}, 'stale'),
            ('invalid_condition', {'valid_map': {'2': False}}, 'unverified'),
            ('unapproved_idealization', {'idealizations_override': ['ideal_supply']}, 'unverified'),
            ('missing_condition', {'omit_conditions': ('3',)}, 'unverified'),
        ):
            with self.subTest(case=label):
                item, report, docs, archive, _, _, _ = _build_bundle(
                    plan, values={'0': 11450, '1': 11450, '2': 11450, '3': 11450}, **kwargs,
                )
                self.assertEqual(
                    closure_status(item, report=report, documents=docs, archive=archive, archive_sha=digest(archive), contract=contract),
                    expected,
                )

        # Mismatched archive SHA cannot be overridden by passing numeric measurements.
        item, report, docs, archive, _, _, _ = _build_bundle(plan, values={'0': 11450, '1': 11450, '2': 11450, '3': 11450})
        self.assertEqual(
            closure_status(item, report=report, documents=docs, archive=archive, archive_sha='f' * 64, contract=contract),
            'unverified',
        )

        # Bound requirement_id with contract=None MUST fail closed.
        self.assertEqual(
            closure_status(item, report=report, documents=docs, archive=archive, archive_sha=digest(archive), contract=None),
            'unverified',
        )

    def test_range_enum_mc_and_float_rejection(self) -> None:
        # Float values are strictly rejected (integer scaled arithmetic only).
        min_rule = _vref_rule(limit_scaled=11400)
        with self.assertRaises(ValueError):
            requirement_margin(min_rule, 11400.5)
        with self.assertRaises(ValueError):
            requirement_margin(min_rule, True)

        # Range rule.
        range_rule = _vref_rule(direction='range', limit_scaled=11000, min_scaled=11000, max_scaled=12000)
        range_plan = _make_contract_plan(range_rule)
        item, report, docs, archive, _, _, _ = _build_bundle(
            range_plan, values={'0': 11000, '1': 12000, '2': 11500, '3': 11400},
        )
        self.assertEqual(
            closure_status(item, report=report, documents=docs, archive=archive, archive_sha=digest(archive), contract=range_plan['design_contract']),
            'closed',
        )
        item, report, docs, archive, _, _, _ = _build_bundle(
            range_plan, values={'0': 10999, '1': 12000, '2': 11500, '3': 11400},
        )
        self.assertEqual(
            closure_status(item, report=report, documents=docs, archive=archive, archive_sha=digest(archive), contract=range_plan['design_contract']),
            'failed',
        )

        # Enum rule.
        enum_rule = _vref_rule(direction='enum', limit_scaled=0, allowed_values=['LOCKED', 'SAFE'])
        enum_plan = _make_contract_plan(enum_rule)
        item, report, docs, archive, _, _, _ = _build_bundle(
            enum_plan, values={'0': 'LOCKED', '1': 'SAFE', '2': 'LOCKED', '3': 'SAFE'},
        )
        self.assertEqual(
            closure_status(item, report=report, documents=docs, archive=archive, archive_sha=digest(archive), contract=enum_plan['design_contract']),
            'closed',
        )
        item, report, docs, archive, _, _, _ = _build_bundle(
            enum_plan, values={'0': 'LOCKED', '1': 'DRIFT', '2': 'LOCKED', '3': 'SAFE'},
        )
        self.assertEqual(
            closure_status(item, report=report, documents=docs, archive=archive, archive_sha=digest(archive), contract=enum_plan['design_contract']),
            'failed',
        )

        # MC rule (max_violations=1 out of 3 samples).
        mc_cfg = {
            'model': 'sky_mc', 'variation': 'mismatch', 'outliers': 'keep',
            'statistic': 'violations', 'invalid': 'reject',
            'first_seed': 10, 'samples': 3, 'max_violations': 1,
        }
        mc_rule = _vref_rule(mode='mc', mc=mc_cfg, limit_scaled=11400)
        mc_plan = _make_contract_plan(mc_rule)
        ok_samples = [
            {'seed': 10, 'valid': True, 'value': 11420},
            {'seed': 11, 'valid': True, 'value': 11390},
            {'seed': 12, 'valid': True, 'value': 11410},
        ]
        bad_samples = [
            {'seed': 10, 'valid': True, 'value': 11380},
            {'seed': 11, 'valid': True, 'value': 11390},
            {'seed': 12, 'valid': True, 'value': 11410},
        ]
        item, report, docs, archive, _, _, _ = _build_bundle(
            mc_plan, mc_samples={'0': ok_samples, '1': ok_samples, '2': ok_samples, '3': ok_samples},
        )
        self.assertEqual(
            closure_status(item, report=report, documents=docs, archive=archive, archive_sha=digest(archive), contract=mc_plan['design_contract']),
            'closed',
        )
        item, report, docs, archive, _, _, _ = _build_bundle(
            mc_plan, mc_samples={'0': ok_samples, '1': ok_samples, '2': bad_samples, '3': ok_samples},
        )
        self.assertEqual(
            closure_status(item, report=report, documents=docs, archive=archive, archive_sha=digest(archive), contract=mc_plan['design_contract']),
            'failed',
        )

    def test_condition_values_v1_sha_binding(self) -> None:
        rule = _vref_rule(evidence='vref.values.json', evidence_format='condition-values/v1')
        plan = _make_contract_plan(rule)
        validate_contract(plan)
        item, report, docs, archive, _, _, _ = _build_bundle(
            plan, values={'0': 11420, '1': 11410, '2': 11400, '3': 11405},
        )
        self.assertEqual(
            closure_status(item, report=report, documents=docs, archive=archive, archive_sha=digest(archive), contract=plan['design_contract']),
            'closed',
        )
        # Tamper a single numeric value without updating the canonical condition-values/v1 digest.
        docs_tampered = deepcopy(docs)
        docs_tampered['W_bgr']['requirements']['R_VREF']['2']['value'] = 11500
        self.assertEqual(
            closure_status(item, report=report, documents=docs_tampered, archive=archive, archive_sha=digest(archive), contract=plan['design_contract']),
            'unverified',
        )

    def test_validate_contract_rejects_mismatched_obligation_requirement_id(self) -> None:
        bad_obl = {
            'id': 'OBL_BAD',
            'node': 'W_bgr',
            'check': 'vref_min',
            'requirement_id': 'NO_SUCH_REQ',
            'summary': 'bad link',
            'source': 'spec',
            'owner': 'analog_owner',
            'evidence': 'vref.dat',
            'criterion': 'must match',
            'scope': 'W_bgr',
        }
        plan = _make_contract_plan(extra_obligations=[bad_obl])
        with self.assertRaisesRegex(ValueError, 'requirement_id'):
            validate_contract(plan)

    def test_layer0_blocks_when_bound_obligation_fails_contract_limit(self) -> None:
        plan = _make_contract_plan()
        item, report, docs, archive, meas, _, _ = _build_bundle(
            plan, values={'0': 11420, '1': 11410, '2': 11388, '3': 11405},
        )
        full_plan = {
            **plan,
            'schema': 'prism.plan/v1',
            'subagent_tasks': {'W_bgr': {'write_scope': ['workspace/W_bgr/**'], 'max_attempts': 4}},
            'dag': {'integration_nodes': []},
        }
        full_plan['atomic_gates']['W_bgr'].update(
            pass_criteria={'vref_min': 'Pass'},
            must={'vref_uv_min': 11400},
            budget_axes=[],
        )
        dag_report = {
            **report,
            'schema': 'prism.oracle-dag-report/v1',
            'dag_passed': True,
            'freeze_verified': True,
            'compute_budget_status': {'attempts_used': 1, 'usage_verified': True, 'hard_stop': False, 'reasons': []},
            'work_results': {
                'W_bgr': {
                    'passed': True,
                    'measurement': {
                        **meas,
                        'schema': 'prism.work-measurement/v1',
                        'work_id': 'W_bgr',
                        'commit_sha': 'b' * 40,
                        'corners': ['tt', 'ss'],
                        'metrics': {'vref_uv': 11388},
                    },
                }
            },
            'integration_results': {},
        }
        hg1_manifest = {
            'schema': 'prism.hg1-manifest/v1',
            'project': 'prism-pr2-test',
            'commit_sha': 'a' * 40,
            'plan_sha256': digest(plan),
            'hg2_closure_items': [item],
        }
        layer0 = build_chip_layer0_signoff(
            dag_report=dag_report,
            hg1_manifest=hg1_manifest,
            plan=full_plan,
            budget={'area_um2': 100000},
            candidate_id='cand_001',
            official_ci_run_id='ci-1',
            artifact_manifest=archive,
            review_documents=docs,
            artifact_manifest_sha256=digest(archive),
            attempts_used=1,
        )
        self.assertEqual(layer0['review_evidence']['obligation_results'][item['obligation_id']], 'failed')
        self.assertTrue(any('unclosed_hg2_closure_item' in b and ': failed)' in b for b in layer0['hard_blockers']))


class NoNewFindingInvariantTests(unittest.TestCase):
    def test_no_new_finding_never_clears_pending_without_mechanical_closure(self) -> None:
        # Truth table matches formal/hg2/HG2.lean.
        self.assertTrue(no_new_finding_preserves_pending(True, False, False))
        self.assertFalse(no_new_finding_preserves_pending(True, False, True))
        self.assertTrue(no_new_finding_preserves_pending(True, True, True))
        self.assertTrue(no_new_finding_preserves_pending(False, True, True))
        self.assertFalse(no_new_finding_preserves_pending(False, False, False))

        # PR21-1: Even prior='closed' NEVER stays 'closed' when mechanical closure is lost.
        self.assertTrue(obligation_next_open(False, False))
        self.assertTrue(obligation_next_open(True, False))
        self.assertTrue(obligation_next_open(True, True))
        self.assertFalse(obligation_next_open(False, True))
        with self.assertRaisesRegex(ValueError, 'strict bool'):
            obligation_next_open(False, 'true')
        for degraded in ('stale', 'unverified', 'hold'):
            self.assertEqual(
                apply_audit_finding_to_hold('closed', new_finding_present=False, closure_result=degraded),
                degraded,
            )

        self.assertEqual(
            apply_audit_finding_to_hold('hold', new_finding_present=False, closure_result='unverified'),
            'hold',
        )
        self.assertEqual(
            apply_audit_finding_to_hold('hold', new_finding_present=False, closure_result='stale'),
            'hold',
        )
        self.assertEqual(
            apply_audit_finding_to_hold('hold', new_finding_present=False, closure_result='closed'),
            'closed',
        )
        self.assertEqual(
            apply_audit_finding_to_hold('hold', new_finding_present=False, closure_result='failed'),
            'failed',
        )
        self.assertEqual(
            apply_audit_finding_to_hold('closed', new_finding_present=True, closure_result='closed'),
            'hold',
        )
        self.assertTrue(obligation_predicate_closed(True, True, True, True, True, True, True))
        for idx in range(7):
            args = [True] * 7
            args[idx] = False
            self.assertFalse(obligation_predicate_closed(*args))

        # PR2-P2-02: Strict bool enforcement and valid status set.
        self.assertFalse(obligation_predicate_closed('false', True, True, True, True, True, True))
        self.assertFalse(obligation_predicate_closed(1, True, True, True, True, True, True))
        with self.assertRaisesRegex(ValueError, 'strict bool'):
            no_new_finding_preserves_pending(True, False, 'false')
        with self.assertRaisesRegex(ValueError, 'invalid closure_result'):
            apply_audit_finding_to_hold('hold', new_finding_present=False, closure_result='Pass')
        with self.assertRaisesRegex(ValueError, 'invalid prior_status'):
            apply_audit_finding_to_hold('pending', new_finding_present=False, closure_result='unverified')
        with self.assertRaisesRegex(ValueError, 'strict bool'):
            apply_audit_finding_to_hold('hold', new_finding_present='no', closure_result='closed')

    def test_independent_method_float_crash_order_invariance_and_effective_plan(self) -> None:
        # PR2-P1-01: independent_method missing -> unverified; violation/disagreement -> failed; valid -> closed.
        ind_rule = _vref_rule(
            independent_method='ind_dc_checker',
            independent_cmd='verify/ind_check.py',
        )
        ind_plan = _make_contract_plan(ind_rule)
        validate_contract(ind_plan)
        item, report, docs, archive, _, _, _ = _build_bundle(
            ind_plan, values={'0': 11420, '1': 11410, '2': 11400, '3': 11405},
        )
        self.assertEqual(
            closure_status(item, report=report, documents=docs, archive=archive, archive_sha=digest(archive), contract=ind_plan['design_contract']),
            'unverified',
        )
        worst_row = docs['W_bgr']['requirements']['R_VREF']['2']
        ind_entry = {
            'method': 'ind_dc_checker',
            'valid': True,
            'point': worst_row['point'],
            'contract_sha256': digest(ind_rule),
            'idealizations': [],
            'command': 'verify/ind_check.py',
            'input_sha256': worst_row['sha256'],
            'file': worst_row['file'],
            'sha256': worst_row['sha256'],
            'value': 11400,
        }
        docs_ind_ok = deepcopy(docs)
        docs_ind_ok['W_bgr']['requirements']['R_VREF']['2']['independent'] = ind_entry
        self.assertEqual(
            closure_status(item, report=report, documents=docs_ind_ok, archive=archive, archive_sha=digest(archive), contract=ind_plan['design_contract']),
            'closed',
        )
        docs_ind_bad = deepcopy(docs_ind_ok)
        docs_ind_bad['W_bgr']['requirements']['R_VREF']['2']['independent']['value'] = 11380
        self.assertEqual(
            closure_status(item, report=report, documents=docs_ind_bad, archive=archive, archive_sha=digest(archive), contract=ind_plan['design_contract']),
            'failed',
        )

        # max and eq directions.
        for direction, limit, ok_val, bad_val in (('max', 500, 499, 501), ('eq', 1000, 1000, 1001)):
            d_rule = _vref_rule(direction=direction, limit_scaled=limit)
            d_plan = _make_contract_plan(d_rule)
            d_item, d_rep, d_docs, d_arch, _, _, _ = _build_bundle(
                d_plan, values={k: ok_val for k in ('0', '1', '2', '3')},
            )
            self.assertEqual(
                closure_status(d_item, report=d_rep, documents=d_docs, archive=d_arch, archive_sha=digest(d_arch), contract=d_plan['design_contract']),
                'closed',
            )
            d_item, d_rep, d_docs, d_arch, _, _, _ = _build_bundle(
                d_plan, values={'0': ok_val, '1': bad_val, '2': ok_val, '3': ok_val},
            )
            self.assertEqual(
                closure_status(d_item, report=d_rep, documents=d_docs, archive=d_arch, archive_sha=digest(d_arch), contract=d_plan['design_contract']),
                'failed',
            )

        # PR2-P1-04: Float inside condition-values/v1 and inside row['point'] -> unverified (no crash).
        cv_rule = _vref_rule(evidence='vref.values.json', evidence_format='condition-values/v1')
        cv_plan = _make_contract_plan(cv_rule)
        cv_item, cv_rep, cv_docs, cv_arch, _, _, _ = _build_bundle(
            cv_plan, values={'0': 11420, '1': 11410, '2': 11400, '3': 11405},
        )
        cv_float = deepcopy(cv_docs)
        cv_float['W_bgr']['requirements']['R_VREF']['0']['value'] = 11420.5
        self.assertEqual(
            closure_status(cv_item, report=cv_rep, documents=cv_float, archive=cv_arch, archive_sha=digest(cv_arch), contract=cv_plan['design_contract']),
            'unverified',
        )
        pt_float = deepcopy(cv_docs)
        pt_float['W_bgr']['requirements']['R_VREF']['0']['point']['temp'] = -40.0
        self.assertEqual(
            closure_status(cv_item, report=cv_rep, documents=pt_float, archive=cv_arch, archive_sha=digest(cv_arch), contract=cv_plan['design_contract']),
            'unverified',
        )

        # PR2-P1-04: Condition ID order invariance (stale beats failed regardless of key order).
        plan_ord = _make_contract_plan()
        item_o, rep_o, docs_o, arch_o, _, _, _ = _build_bundle(
            plan_ord, values={'0': 11388, '1': 11450, '2': 11450, '3': 11450},
        )
        docs_a = deepcopy(docs_o)
        docs_a['W_bgr']['requirements']['R_VREF']['1']['contract_sha256'] = '1' * 64
        res_a = closure_status(item_o, report=rep_o, documents=docs_a, archive=arch_o, archive_sha=digest(arch_o), contract=plan_ord['design_contract'])
        docs_b = deepcopy(docs_o)
        docs_b['W_bgr']['requirements']['R_VREF']['0']['value'] = 11450
        docs_b['W_bgr']['requirements']['R_VREF']['0']['contract_sha256'] = '1' * 64
        docs_b['W_bgr']['requirements']['R_VREF']['1']['value'] = 11388
        res_b = closure_status(item_o, report=rep_o, documents=docs_b, archive=arch_o, archive_sha=digest(arch_o), contract=plan_ord['design_contract'])
        self.assertEqual(res_a, 'stale')
        self.assertEqual(res_b, 'stale')

        # PR2-P2-01: effective_plan_sha256=None never matches missing plan_sha256.
        rep_none = {**rep_o, 'effective_plan_sha256': None}
        docs_no_plan = deepcopy(docs_o)
        docs_no_plan['W_bgr'].pop('plan_sha256')
        self.assertEqual(
            closure_status(item_o, report=rep_none, documents=docs_no_plan, archive=arch_o, archive_sha=digest(arch_o), contract=plan_ord['design_contract']),
            'stale',
        )

        # PR2-P3-01: prism_review.json forbidden as requirement/obligation evidence.
        bad_ev_plan = _make_contract_plan(_vref_rule(evidence='prism_review.json'))
        with self.assertRaisesRegex(ValueError, 'prism_review.json'):
            validate_contract(bad_ev_plan)


class EvidenceReacquisitionTests(unittest.TestCase):
    def test_reacquire_external_archive_binds_to_frozen_commit_plan(self) -> None:
        plan = _make_contract_plan()
        extra_plan = deepcopy(plan)
        extra_plan['design_contract']['obligations'].append({
            'id': 'OBL_SECOND',
            'node': 'W_bgr',
            'check': 'vref_min',
            'summary': 'second frozen obligation',
            'source': 'spec',
            'owner': 'analog_owner',
            'evidence': 'vref.dat',
            'criterion': 'must also close',
            'scope': 'W_bgr',
        })
        with TemporaryDirectory() as td:
            root = Path(td)
            chip = root / 'chip'
            gov = chip / 'governance'
            gov.mkdir(parents=True)
            _git(chip, 'init', '-b', 'main')
            _git(chip, 'config', 'user.name', 'PRISM Test')
            _git(chip, 'config', 'user.email', 'test@prism.invalid')
            gov_plan = gov / 'plan.json'
            gov_plan.write_text(json.dumps(plan), encoding='utf-8')
            _git(chip, 'add', 'governance/plan.json')
            _git(chip, 'commit', '-m', 'freeze plan')
            frozen_sha = _git(chip, 'rev-parse', 'HEAD')

            # Passing archive -> derived directly from frozen_commit (items=None).
            pass_dir = root / 'arch_pass'
            item, report, _, archive, _, ev_bytes, doc_bytes = _build_bundle(
                plan, values={'0': 11420, '1': 11410, '2': 11400, '3': 11405}, frozen_commit=frozen_sha,
            )
            _write_archive(pass_dir, 'W_bgr', 'vref.dat', ev_bytes, doc_bytes, archive)
            res_pass = reacquire_and_evaluate_obligations(
                pass_dir, report=report, chip_root=chip,
            )
            self.assertEqual(res_pass['schema'], OBLIGATION_REACQUISITION_SCHEMA)
            self.assertEqual(res_pass['results'][item['obligation_id']], 'closed')
            self.assertTrue(res_pass['all_closed'])
            # PR21-2: Hardcoded governance_mutated claim removed.
            self.assertNotIn('governance_mutated', res_pass)

            # Violating archive -> mechanically transitions to failed.
            fail_dir = root / 'arch_fail'
            item_f, report_f, _, archive_f, _, ev_f, doc_f = _build_bundle(
                plan, values={'0': 11420, '1': 11410, '2': 11388, '3': 11405}, frozen_commit=frozen_sha,
            )
            _write_archive(fail_dir, 'W_bgr', 'vref.dat', ev_f, doc_f, archive_f)
            res_fail = reacquire_and_evaluate_obligations(
                fail_dir, report=report_f, items=[item_f], chip_root=chip,
            )
            self.assertEqual(res_fail['results'][item_f['obligation_id']], 'failed')
            self.assertFalse(res_fail['all_closed'])
            self.assertEqual(res_fail['failed_ids'], [item_f['obligation_id']])

            # PR21-2: plan_sha256 mismatch against frozen commit rejected.
            with self.assertRaisesRegex(ValueError, 'disagrees with frozen commit'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report={**report, 'plan_sha256': '1' * 64}, chip_root=chip,
                )

            # PR21-2: Partial items omitting a frozen contract obligation rejected.
            other_item = {**item, 'obligation_id': 'critic:EXTRA_ONLY'}
            with self.assertRaisesRegex(ValueError, 'missing frozen contract obligation'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report=report, items=[other_item], chip_root=chip,
                )

            # PR21-2: Caller cannot pass forged tolerances or contract override kwargs.
            with self.assertRaises(TypeError):
                reacquire_and_evaluate_obligations(
                    pass_dir, report=report, chip_root=chip, tolerances={'W_bgr.vref_uv': 10**9},
                )

            # Reject archive located inside chip_root.
            inside = chip / 'embedded_archive'
            _write_archive(inside, 'W_bgr', 'vref.dat', ev_bytes, doc_bytes, archive)
            with self.assertRaises(ValueError):
                reacquire_and_evaluate_obligations(
                    inside, report=report, items=[item], chip_root=chip,
                )

            # Reject tampered archived evidence bytes.
            tampered_dir = root / 'arch_tampered'
            _write_archive(tampered_dir, 'W_bgr', 'vref.dat', b'TAMPERED', doc_bytes, archive)
            with self.assertRaisesRegex(ValueError, 'tampered'):
                reacquire_and_evaluate_obligations(
                    tampered_dir, report=report, items=[item], chip_root=chip,
                )

            # Reject foreign candidate_commit.
            bad_report = {**report, 'candidate_commit': 'e' * 40}
            with self.assertRaisesRegex(ValueError, 'candidate_commit'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report=bad_report, items=[item], chip_root=chip,
                )

            # PR2-P1-03: Reject symlink inside chip_root pointing to external archive.
            link_inside = chip / 'linked_archive'
            link_inside.symlink_to(pass_dir)
            with self.assertRaisesRegex(ValueError, 'external artifact'):
                reacquire_and_evaluate_obligations(
                    link_inside, report=report, items=[item], chip_root=chip,
                )

            # PR2-P2-01: Reject empty items and effective_plan_sha256=None.
            with self.assertRaisesRegex(ValueError, 'non-empty list'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report=report, items=[], chip_root=chip,
                )
            with self.assertRaisesRegex(ValueError, 'effective_plan_sha256'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report={**report, 'effective_plan_sha256': None}, items=[item], chip_root=chip,
                )


class ContinuousAxisWarningTests(unittest.TestCase):
    def test_zero_and_negative_ranges_warn_without_blocking_and_suppress_via_axis_justifications(self) -> None:
        # Both negative min (-40..85) and zero min (0..3500) must warn cleanly without ZeroDivisionError.
        rule = _vref_rule(
            domain={
                'temp': {'min': -40, 'max': 85, 'unit': 'C'},
                'iload_ua': {'min': 0, 'max': 3500, 'unit': 'uA'},
            },
            conditions={
                '0': {'temp': -40, 'iload_ua': 0},
                '1': {'temp': 85, 'iload_ua': 0},
                '2': {'temp': -40, 'iload_ua': 3500},
                '3': {'temp': 85, 'iload_ua': 3500},
            },
        )
        plan = _make_contract_plan(rule)
        validate_contract(plan)  # Warning only, never a hard stop!
        warnings = continuous_endpoint_warnings(plan)
        self.assertEqual([w['axis'] for w in warnings], ['iload_ua', 'temp'])
        self.assertTrue(all(w['requires_hg1_disposition'] is True for w in warnings))
        self.assertTrue(all(w['severity'] == 'warning' for w in warnings))

        # Interior point on iload_ua suppresses iload_ua warning while keeping temp warning.
        rule_mid = deepcopy(rule)
        rule_mid['conditions']['4'] = {'temp': -40, 'iload_ua': 1000}
        warnings_mid = continuous_endpoint_warnings(_make_contract_plan(rule_mid))
        self.assertEqual([w['axis'] for w in warnings_mid], ['temp'])

        # A/B Discovery 3: TT interior point MUST NOT hide SS endpoint-only slice!
        rule_corner = _vref_rule(
            domain={'temp': {'min': -40, 'max': 85, 'unit': 'C'}, 'corner': ['tt', 'ss']},
            conditions={
                '0': {'temp': -40, 'corner': 'tt'},
                '1': {'temp': 25, 'corner': 'tt'},
                '2': {'temp': 85, 'corner': 'tt'},
                '3': {'temp': -40, 'corner': 'ss'},
                '4': {'temp': 85, 'corner': 'ss'},
            },
        )
        validate_contract(_make_contract_plan(rule_corner))
        corner_warns = continuous_endpoint_warnings(_make_contract_plan(rule_corner))
        self.assertEqual(len(corner_warns), 1)
        self.assertEqual(corner_warns[0]['slice'], {'corner': 'ss'})

        # Adding interior point to SS clears all warnings.
        rule_corner['conditions']['5'] = {'temp': 25, 'corner': 'ss'}
        validate_contract(_make_contract_plan(rule_corner))
        self.assertEqual(continuous_endpoint_warnings(_make_contract_plan(rule_corner)), [])

        # PR21-6: Limit-breaking analytic_bound in axis_justifications is rejected by validate_contract
        # (even on v1) AND does not suppress warnings!
        scope_full = {'temp': {'min': -40, 'max': 85}, 'iload_ua': {'min': 0, 'max': 3500}}
        rule_bad_bound = deepcopy(rule)
        rule_bad_bound['axis_justifications'] = {
            'temp': {
                'reason': 'bad bound below min limit',
                'justification': 'analytic_bound',
                'formula_ref': 'doc:eq2',
                'analytic_bound_scaled': 11000,
                'scale': 10000,
                'unit': 'V',
                'scope': scope_full,
            },
        }
        with self.assertRaisesRegex(ValueError, 'falls below min'):
            validate_contract(_make_contract_plan(rule_bad_bound))
        self.assertEqual([w['axis'] for w in continuous_endpoint_warnings(_make_contract_plan(rule_bad_bound))], ['iload_ua', 'temp'])

        # min == max degenerate axis does not warn.
        rule_degen = _vref_rule(domain={'temp': {'min': 25, 'max': 25, 'unit': 'C'}}, conditions={'0': {'temp': 25}})
        self.assertEqual(continuous_endpoint_warnings(_make_contract_plan(rule_degen)), [])

        # PR21-3: Measuring BOTH endpoints + axis_justifications passes validate_contract() AND clears warnings!
        rule_just = deepcopy(rule)
        rule_just['axis_justifications'] = {
            'iload_ua': {
                'reason': 'monotonic load curve',
                'justification': 'monotonicity',
                'monotonic_direction': 'increasing',
                'backing_evidence': 'meas:load_sweep',
                'scope': scope_full,
            },
            'temp': {
                'reason': 'closed-form bound',
                'justification': 'analytic_bound',
                'formula_ref': 'doc:eq2',
                'analytic_bound_scaled': 11500,
                'scale': 10000,
                'unit': 'V',
                'scope': scope_full,
            },
        }
        just_plan = _make_contract_plan(rule_just)
        validate_contract(just_plan)
        self.assertEqual(continuous_endpoint_warnings(just_plan), [])

    def test_hg1_precheck_surfaces_domain_warnings_and_handles_nonlist_exclusions(self) -> None:
        rule = _vref_rule(
            domain={'iload_ua': {'min': 0, 'max': 3500, 'unit': 'uA'}},
            conditions={'0': {'iload_ua': 0}, '1': {'iload_ua': 3500}},
        )
        plan = _make_contract_plan(rule)
        with TemporaryDirectory() as td:
            repo = Path(td)
            _git(repo, 'init', '-b', 'main')
            _git(repo, 'config', 'user.name', 'PRISM Test')
            _git(repo, 'config', 'user.email', 'test@prism.invalid')
            (repo / 'governance').mkdir()
            (repo / 'governance/plan.json').write_text(json.dumps(plan), encoding='utf-8')
            (repo / 'governance/dag.yaml').write_text(
                'nodes:\n  - id: W_bgr\n    kind: Work\n    deps: []\n',
                encoding='utf-8',
            )
            (repo / 'governance/budget.yaml').write_text('area_um2: 100000\n', encoding='utf-8')
            (repo / 'verify').mkdir()
            (repo / 'verify/run_work.py').write_text('print("{}")\n', encoding='utf-8')
            _git(repo, 'add', '.')
            _git(repo, 'commit', '-m', 'init')
            diag = diagnose(repo)
            self.assertIn('domain_warnings', diag)
            self.assertEqual([w['axis'] for w in diag['domain_warnings']], ['iload_ua'])
            self.assertFalse(diag['can_promote'])

            # PR2-P2-03: Draft plan with non-list exclusions does not crash diagnose().
            bad_plan = deepcopy(plan)
            bad_plan['design_contract']['requirements']['R_VREF']['exclusions'] = 123
            (repo / 'governance/plan.json').write_text(json.dumps(bad_plan), encoding='utf-8')
            _git(repo, 'add', 'governance/plan.json')
            _git(repo, 'commit', '-m', 'bad exclusions')
            diag_bad = diagnose(repo)
            self.assertEqual(diag_bad['contract']['structure'], 'incomplete')
            self.assertEqual([w['axis'] for w in diag_bad['domain_warnings']], ['iload_ua'])


if __name__ == '__main__':
    unittest.main()
