"""Tests for PRISM v6.0 PR 4: live deterministic hold closure/reacquisition and verification boundary."""
from __future__ import annotations

from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from prism_core.canonical import canonical, digest
from prism_core.design_contract import (
    VERIFICATION_BOUNDARY_SCHEMA,
    summarize_verification_boundary,
    validate_contract,
)
from prism_core.obligations import canonical_observation_window, contract_items
from prism_core.review_comparison import compare_review
from prism_runtime import chip_audit, hg2_chip
from prism_runtime.cli import main as cli_main
from prism_runtime.evidence_reacquire import (
    OBLIGATION_REACQUISITION_SCHEMA,
    PRIOR_HOLDS_ENVELOPE_SCHEMA,
    attach_layer0_reacquisition,
    parse_prior_hold_input,
    reacquire_and_evaluate_obligations,
)
from prism_runtime.i18n import display_language
from prism_runtime.oracle_amendment_runner import (
    amendment_signer_fingerprint,
    approve_oracle_amendment,
)
from prism_runtime.oracle_runner import ARTIFACT_MANIFEST_SCHEMA, run_chip_dag
from prism_runtime.oracle_sandbox import run_l1_oracle
from prism_runtime.oracle_tree import oracle_tree_digest
from prism_runtime.review_layout import _contract_tables

from test_v6_pr2_obligations_closure import (
    _build_bundle,
    _case,
    _make_contract_plan,
    _vref_rule,
    _write_archive,
)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(
        ['git', '-c', 'user.name=PRISM Test', '-c', 'user.email=test@prism.invalid', *args],
        cwd=cwd,
        text=True,
    ).strip()


def _v2_obs_window(start: int = 0, end: int = 1000) -> dict:
    return {'window_kind': 'interval', 'start_scaled': start, 'end_scaled': end, 'scale': 1000, 'unit': 'us'}


def _init_git_repo(root: Path, files: dict[str, bytes]) -> str:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, 'init', '-b', 'main')
    _git(root, 'config', 'user.name', 'PRISM Test')
    _git(root, 'config', 'user.email', 'test@prism.invalid')
    for rel, raw in files.items():
        fpath = root / rel
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_bytes(raw)
    _git(root, 'add', '.')
    _git(root, 'commit', '-m', 'init repo')
    return _git(root, 'rev-parse', 'HEAD')


def _commit_files(root: Path, files: dict[str, bytes], msg: str) -> str:
    for rel, raw in files.items():
        fpath = root / rel
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_bytes(raw)
    _git(root, 'add', '.')
    _git(root, 'commit', '-m', msg)
    return _git(root, 'rev-parse', 'HEAD')


def _make_full_v2_plan() -> dict:
    req = _vref_rule(
        domain={'temp': {'min': -40, 'max': 85, 'unit': 'C'}, 'corner': ['tt', 'ss']},
        exclusions=[
            {
                'point': {'temp': 85, 'corner': 'tt'},
                'justification': 'inapplicable',
                'reason': 'covered by separate silicon qualification',
                'backing_evidence': 'doc:qual-waiver-01',
                'scope': {'temp': {'min': -40, 'max': 85}, 'corner': ['tt', 'ss']},
            }
        ],
        observation_window=_v2_obs_window(),
        idealizations=['ideal_supply_rail'],
        conditions={
            '0': {'temp': -40, 'corner': 'tt'},
            '1': {'temp': 25, 'corner': 'tt'},
            '3': {'temp': -40, 'corner': 'ss'},
            '4': {'temp': 85, 'corner': 'ss'},
        },
        axis_justifications={
            'temp': {
                'reason': 'analytic bound verified across -40..85 C',
                'justification': 'analytic_bound',
                'formula_ref': 'doc:bgr-tc-eq1',
                'analytic_bound_scaled': 11410,
                'scale': 10000,
                'unit': 'V',
                'scope': {'temp': {'min': -40, 'max': 85}, 'corner': ['tt', 'ss']},
            }
        },
    )
    # Remove axis_justifications on a second check? Keep a second requirement with an un-justified slice gap!
    req_gap = _vref_rule(
        node='W_bgr',
        check='pm_min',
        metric='pm_deg',
        unit='deg',
        scale=10,
        limit_scaled=500,
        evidence='pm.dat',
        domain={'temp': {'min': -40, 'max': 85, 'unit': 'C'}, 'corner': ['tt', 'ss']},
        conditions={
            '0': {'temp': -40, 'corner': 'tt'},
            '1': {'temp': 25, 'corner': 'tt'},
            '2': {'temp': 85, 'corner': 'tt'},
            '3': {'temp': -40, 'corner': 'ss'},
            '4': {'temp': 85, 'corner': 'ss'},
        },
        observation_window=_v2_obs_window(10, 50),
    )
    plan = {
        'schema': 'prism.plan/v1',
        'epoch': 1,
        'subagent_tasks': {'W_bgr': {'write_scope': ['workspace/W_bgr/**'], 'max_attempts': 4}},
        'dag': {'integration_nodes': []},
        'atomic_gates': {
            'W_bgr': {
                'required_checks': ['vref_min', 'pm_min', 'lvs_ok'],
                'oracle_cmd': 'verify/run_work.py',
                'pass_criteria': {'vref_min': 'Pass', 'pm_min': 'Pass', 'lvs_ok': 'Pass'},
                'must': {'vref_uv_min': 11400},
                'budget_axes': [],
            }
        },
        'design_contract': {
            'schema': 'prism.design-contract/v2',
            'requirements': {'R_VREF': req, 'R_PM': req_gap},
            'obligations': [
                {
                    'id': 'OBL_VREF',
                    'node': 'W_bgr',
                    'check': 'vref_min',
                    'requirement_id': 'R_VREF',
                    'summary': 'BGR voltage >= 1.1400 V',
                    'source': 'spec',
                    'owner': 'analog_owner',
                    'evidence': 'vref.dat',
                    'criterion': 'all corners >= 1.1400 V',
                    'scope': 'W_bgr',
                },
                {
                    'id': 'OBL_LVS',
                    'node': 'W_bgr',
                    'check': 'lvs_ok',
                    'non_numeric_kind': 'structural_lvs',
                    'non_numeric_reason': 'Netlist vs layout structural equivalence check',
                    'summary': 'LVS clean for BGR',
                    'source': 'spec',
                    'owner': 'layout_owner',
                    'evidence': 'lvs.rpt',
                    'criterion': 'netgen match',
                    'scope': 'W_bgr',
                },
            ],
            'inspection': {'node': 'W_bgr', 'schematic': 'top.sch', 'gds': 'top.gds'},
            'probes': {'functional': _case(1), 'environment': _case(2), 'feasibility': _case(3)},
            'qualification': {
                'R_VREF': {
                    'kind': 'numeric',
                    'source': 'independent',
                    'cases': {'good': _case(4), 'bad': _case(5), 'boundary': _case(6), 'missing': _case(7)},
                },
                'R_PM': {
                    'kind': 'numeric',
                    'source': 'independent',
                    'cases': {'good': _case(8), 'bad': _case(9), 'boundary': _case(10), 'missing': _case(11)},
                },
            },
        },
    }
    return plan


def _has_float(obj) -> bool:
    if isinstance(obj, float):
        return True
    if isinstance(obj, dict):
        return any(_has_float(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_float(v) for v in obj)
    return False


class DeterministicHoldReacquisitionTests(unittest.TestCase):
    def test_parse_prior_hold_input_shapes_and_fail_closed(self) -> None:
        # Flat map
        p1, f1 = parse_prior_hold_input({'contract:OBL_VREF': 'hold'})
        self.assertEqual(p1, {'contract:OBL_VREF': 'hold'})
        self.assertEqual(f1, set())

        # Transition envelope
        p2, f2 = parse_prior_hold_input({
            'prior_statuses': {'contract:OBL_VREF': 'closed'},
            'new_finding_ids': ['contract:OBL_VREF'],
        })
        self.assertEqual(p2, {'contract:OBL_VREF': 'closed'})
        self.assertEqual(f2, {'contract:OBL_VREF'})

        # Previous reacquisition output chains next_results (preferred) or results
        p3, f3 = parse_prior_hold_input({
            'schema': OBLIGATION_REACQUISITION_SCHEMA,
            'results': {'contract:OBL_VREF': 'closed'},
            'next_results': {'contract:OBL_VREF': 'hold'},
        })
        self.assertEqual(p3, {'contract:OBL_VREF': 'hold'})
        self.assertEqual(f3, set())
        p4, _ = parse_prior_hold_input({
            'schema': OBLIGATION_REACQUISITION_SCHEMA,
            'results': {'contract:OBL_VREF': 'failed'},
        })
        self.assertEqual(p4, {'contract:OBL_VREF': 'failed'})

        # Envelope with matching schema passes; wrong schema fails closed (P2-1).
        p2s, f2s = parse_prior_hold_input({
            'schema': PRIOR_HOLDS_ENVELOPE_SCHEMA,
            'prior_statuses': {'contract:OBL_VREF': 'hold'},
            'new_finding_ids': [],
        })
        self.assertEqual(p2s, {'contract:OBL_VREF': 'hold'})
        self.assertEqual(f2s, set())

        # Fail-closed rejections
        for bad in (
            ['contract:OBL_VREF'],
            {'contract:OBL_VREF': 'pending'},
            {'prior_statuses': {'contract:OBL_VREF': 'hold'}, 'new_finding_ids': 'contract:OBL_VREF'},
            {'prior_statuses': {'contract:OBL_VREF': 'hold'}, 'new_finding_ids': ['a', 'a']},
            {'new_finding_ids': ['contract:OBL_VREF']},
            {'prior_statuses': {}, 'extra': 1},
            {'schema': 'wrong/v99', 'prior_statuses': {'contract:OBL_VREF': 'hold'}},
            {'schema': OBLIGATION_REACQUISITION_SCHEMA},
            {
                'schema': OBLIGATION_REACQUISITION_SCHEMA,
                'results': {'contract:OBL_VREF': 'closed'},
                'prior_statuses': {'contract:OBL_VREF': 'hold'},
                'new_finding_ids': ['contract:OBL_VREF'],
            },
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_prior_hold_input(bad)

    def test_hold_release_violation_degradation_and_unknown_ids(self) -> None:
        plan = _make_contract_plan()
        with TemporaryDirectory() as td:
            root = Path(td)
            chip = root / 'chip'
            frozen_sha = _init_git_repo(chip, {'governance/plan.json': canonical(plan)})

            # 1) Passing evidence releases hold deterministically with zero AI re-judgment.
            pass_dir = root / 'arch_pass'
            item, report, _, archive, _, ev_bytes, doc_bytes = _build_bundle(
                plan, values={'0': 11420, '1': 11410, '2': 11400, '3': 11405}, frozen_commit=frozen_sha,
            )
            _write_archive(pass_dir, 'W_bgr', 'vref.dat', ev_bytes, doc_bytes, archive)
            oid = item['obligation_id']
            released = reacquire_and_evaluate_obligations(
                pass_dir,
                report=report,
                chip_root=chip,
                prior_statuses={oid: 'hold'},
                new_finding_ids=[],
            )
            self.assertEqual(released['results'][oid], 'closed')
            self.assertEqual(released['next_results'][oid], 'closed')
            self.assertEqual(released['released_hold_ids'], [oid])
            self.assertEqual(released['remaining_open_ids'], [])
            self.assertTrue(released['all_next_closed'])

            # 2) New Reviewer finding keeps a closed obligation on hold.
            reheld = reacquire_and_evaluate_obligations(
                pass_dir,
                report=report,
                chip_root=chip,
                prior_statuses={oid: 'closed'},
                new_finding_ids=[oid],
            )
            self.assertEqual(reheld['next_results'][oid], 'hold')
            self.assertEqual(reheld['released_hold_ids'], [])
            self.assertEqual(reheld['remaining_open_ids'], [oid])
            self.assertFalse(reheld['all_next_closed'])

            # 3) Chain previous reacquisition output back in via parse_prior_hold_input.
            chained_prior, chained_findings = parse_prior_hold_input(reheld)
            self.assertEqual(chained_prior, {oid: 'hold'})
            self.assertEqual(chained_findings, set())

            # 4) Numeric violation (11388 < 11400) overrides oracle Pass and transitions hold/closed -> failed.
            fail_dir = root / 'arch_fail'
            _, report_f, _, archive_f, _, ev_f, doc_f = _build_bundle(
                plan, values={'0': 11420, '1': 11410, '2': 11388, '3': 11405}, frozen_commit=frozen_sha,
            )
            _write_archive(fail_dir, 'W_bgr', 'vref.dat', ev_f, doc_f, archive_f)
            for prior_st in ('hold', 'closed'):
                res_f = reacquire_and_evaluate_obligations(
                    fail_dir, report=report_f, chip_root=chip, prior_statuses={oid: prior_st}, new_finding_ids=[],
                )
                self.assertEqual(res_f['next_results'][oid], 'failed')
                self.assertEqual(res_f['released_hold_ids'], [])
                self.assertFalse(res_f['all_next_closed'])

            # 5) NO_NEW_FINDING with stale or unverified evidence keeps hold open and degrades closed.
            for label, kwargs, expected_meas in (
                ('stale', {'contract_sha_override': '0' * 64}, 'stale'),
                ('unverified', {'omit_conditions': ('3',)}, 'unverified'),
            ):
                d_sub = root / f'arch_{label}'
                _, rep_s, _, arch_s, _, ev_s, doc_s = _build_bundle(
                    plan, values={'0': 11450, '1': 11450, '2': 11450, '3': 11450}, frozen_commit=frozen_sha, **kwargs,
                )
                _write_archive(d_sub, 'W_bgr', 'vref.dat', ev_s, doc_s, arch_s)
                stay_hold = reacquire_and_evaluate_obligations(
                    d_sub, report=rep_s, chip_root=chip, prior_statuses={oid: 'hold'}, new_finding_ids=[],
                )
                self.assertEqual(stay_hold['results'][oid], expected_meas)
                self.assertEqual(stay_hold['next_results'][oid], 'hold')
                self.assertEqual(stay_hold['released_hold_ids'], [])
                degraded = reacquire_and_evaluate_obligations(
                    d_sub, report=rep_s, chip_root=chip, prior_statuses={oid: 'closed'}, new_finding_ids=[],
                )
                self.assertEqual(degraded['next_results'][oid], expected_meas)

            # 6) Fail-closed on unknown obligation IDs, bare string, or missing prior_statuses.
            with self.assertRaisesRegex(ValueError, 'unknown obligation_id in prior_statuses'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report=report, chip_root=chip, prior_statuses={'contract:TYPO': 'hold'},
                )
            with self.assertRaisesRegex(ValueError, 'unknown obligation_id in new_finding_ids'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report=report, chip_root=chip, prior_statuses={oid: 'hold'}, new_finding_ids=['contract:TYPO'],
                )
            with self.assertRaisesRegex(ValueError, 'new_finding_ids requires prior_statuses'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report=report, chip_root=chip, new_finding_ids=[oid],
                )
            with self.assertRaisesRegex(ValueError, 'set, list, or tuple'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report=report, chip_root=chip, prior_statuses={oid: 'hold'}, new_finding_ids=oid,  # type: ignore[arg-type]
                )
            with self.assertRaisesRegex(ValueError, 'duplicate obligation_id in new_finding_ids'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report=report, chip_root=chip, prior_statuses={oid: 'hold'}, new_finding_ids=[oid, oid],
                )
            # P1-2: Asymmetric freeze_verified / verification_release combinations fail closed.
            with self.assertRaisesRegex(ValueError, 'requires freeze_verified=True'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report={**report, 'freeze_verified': False, 'verification_release': 'c' * 40}, chip_root=chip,
                )
            with self.assertRaisesRegex(ValueError, 'requires verification_release'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report={**report, 'freeze_verified': True}, chip_root=chip,
                )
            with self.assertRaisesRegex(ValueError, 'must be a bool'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report={**report, 'freeze_verified': 1}, chip_root=chip,
                )

    def test_signed_amendment_ledger_and_spoofing_rejection(self) -> None:
        plan = _make_contract_plan()
        dag_yaml = b'nodes:\n  W_bgr:\n    depends_on: []\n'
        verify_v1 = b'print("v1")\n'
        verify_v2 = b'print("v2")\n'
        with TemporaryDirectory() as td:
            root = Path(td)
            chip = root / 'chip'
            amd_dir = root / 'amendments'
            frozen_sha = _init_git_repo(chip, {
                'governance/plan.json': canonical(plan),
                'governance/dag.yaml': dag_yaml,
                'verify/run_work.py': verify_v1,
            })
            base_oracle = oracle_tree_digest({'verify/run_work.py': verify_v1})
            new_oracle = oracle_tree_digest({'verify/run_work.py': verify_v2})

            # Unamended spoof checks fail closed.
            pass_dir = root / 'arch_unamended'
            item, report, _, archive, _, ev_bytes, doc_bytes = _build_bundle(
                plan, values={'0': 11420, '1': 11410, '2': 11400, '3': 11405}, frozen_commit=frozen_sha,
            )
            report['oracle_tree_sha256'] = base_oracle
            archive['oracle_tree_sha256'] = base_oracle
            doc_obj = json.loads(doc_bytes.decode())
            doc_obj['oracle_tree_sha256'] = base_oracle
            doc_obj['closures'][0]['oracle_tree_sha256'] = base_oracle
            doc_bytes = canonical(doc_obj)
            doc_sha = sha256(doc_bytes).hexdigest()
            archive['nodes']['W_bgr']['files']['prism_review.json']['sha256'] = doc_sha
            archive['nodes']['W_bgr']['files']['prism_review.json']['bytes'] = len(doc_bytes)
            report['work_results']['W_bgr']['measurement']['artifacts']['prism_review.json'] = doc_sha
            report['artifact_manifest_sha256'] = digest(archive)
            _write_archive(pass_dir, 'W_bgr', 'vref.dat', ev_bytes, doc_bytes, archive)

            with self.assertRaisesRegex(ValueError, 'oracle_tree_sha256 disagrees'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report={**report, 'oracle_tree_sha256': 'f' * 64}, chip_root=chip,
                )
            with self.assertRaisesRegex(ValueError, 'verified amendment ledger'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report={**report, 'applied_amendments': [{'amendment_id': 'A1'}]}, chip_root=chip,
                )
            with self.assertRaisesRegex(ValueError, 'effective_plan_sha256 differs'):
                reacquire_and_evaluate_obligations(
                    pass_dir, report={**report, 'effective_plan_sha256': 'e' * 64}, chip_root=chip,
                )

            # Create owner-signed amendment updating verify/run_work.py -> verify/run_work_v2.py (allowed wiring diff).
            amended_plan = deepcopy(plan)
            amended_plan['atomic_gates']['W_bgr']['oracle_cmd'] = 'verify/run_work_v2.py'
            amended_rev = _commit_files(chip, {
                'governance/plan.json': canonical(amended_plan),
                'verify/run_work_v2.py': verify_v2,
            }, 'amend verifier wiring')
            new_oracle = oracle_tree_digest({'verify/run_work.py': verify_v1, 'verify/run_work_v2.py': verify_v2})
            with patch('prism_runtime.oracle_amendment_runner._assert_human_owner_operator'):
                signer_fp = amendment_signer_fingerprint(amd_dir)
                amd_rec = approve_oracle_amendment(
                    amd_dir,
                    {
                        'schema': 'prism.oracle-amendment/v1',
                        'amendment_id': 'AMD-001',
                        'frozen_commit': frozen_sha,
                        'epoch': 1,
                        'direction': 'bugfix',
                        'reason': 'Switch W_bgr oracle_cmd to fixed run_work_v2.py',
                        'changed_files': ['governance/plan.json', 'verify/run_work_v2.py'],
                        'affected_works': ['W_bgr'],
                        'base_oracle_tree_sha256': base_oracle,
                        'new_oracle_tree_sha256': new_oracle,
                    },
                    dag_nodes={'W_bgr': {'depends_on': []}},
                    plan=plan,
                    base_plan=plan,
                    new_plan=amended_plan,
                    expected_signer_fingerprint=signer_fp,
                )

            # Build archive measured under amended plan (11395 violates 11400 limit -> failed).
            amd_item = contract_items(amended_plan['design_contract'])[0]
            amd_rule = amended_plan['design_contract']['requirements']['R_VREF']
            ev_b = b'amended-evidence\n'
            ev_s = sha256(ev_b).hexdigest()
            rows = {
                cid: {
                    'point': pt,
                    'contract_sha256': digest(amd_rule),
                    'valid': True,
                    'file': 'vref.dat',
                    'sha256': ev_s,
                    'idealizations': [],
                    'value': 11395 if cid == '2' else 11420,
                }
                for cid, pt in amd_rule['conditions'].items()
            }
            a_doc = {
                'frozen_commit': frozen_sha,
                'candidate_commit': 'b' * 40,
                'plan_sha256': digest(amended_plan),
                'oracle_tree_sha256': new_oracle,
                'node': 'W_bgr',
                'schema': 'prism.review-measurements/v1',
                'closures': [{
                    'frozen_commit': frozen_sha,
                    'candidate_commit': 'b' * 40,
                    'plan_sha256': digest(amended_plan),
                    'oracle_tree_sha256': new_oracle,
                    'check': 'vref_min',
                    'obligation_id': amd_item['obligation_id'],
                    'obligation_sha256': digest(amd_item),
                    'evidence': 'vref.dat',
                    'sha256': ev_s,
                    'result': 'Pass',
                }],
                'requirements': {'R_VREF': rows},
            }
            a_doc_b = canonical(a_doc)
            a_doc_s = sha256(a_doc_b).hexdigest()
            a_arch = {
                'schema': ARTIFACT_MANIFEST_SCHEMA,
                'frozen_commit': frozen_sha,
                'candidate_commit': 'b' * 40,
                'plan_sha256': digest(plan),
                'oracle_tree_sha256': new_oracle,
                'nodes': {'W_bgr': {'files': {
                    'vref.dat': {'sha256': ev_s, 'bytes': len(ev_b), 'relpath': 'W_bgr/vref.dat'},
                    'prism_review.json': {'sha256': a_doc_s, 'bytes': len(a_doc_b), 'relpath': 'W_bgr/prism_review.json'},
                }}},
            }
            a_rep = {
                'frozen_commit': frozen_sha,
                'candidate_commit': 'b' * 40,
                'plan_sha256': digest(plan),
                'effective_plan_sha256': digest(amended_plan),
                'oracle_tree_sha256': new_oracle,
                'applied_amendments': [amd_rec],
                'artifact_manifest_sha256': digest(a_arch),
                'work_results': {'W_bgr': {'measurement': {
                    'checks': {'vref_min': 'Pass', 'closure:' + digest(amd_item): 'Pass'},
                    'artifacts': {'vref.dat': ev_s, 'prism_review.json': a_doc_s},
                }}},
            }
            amd_arch_dir = root / 'arch_amended'
            _write_archive(amd_arch_dir, 'W_bgr', 'vref.dat', ev_b, a_doc_b, a_arch)

            res_amd = reacquire_and_evaluate_obligations(
                amd_arch_dir,
                report=a_rep,
                chip_root=chip,
                amendments_folder=amd_dir,
                expected_signer_fingerprint=signer_fp,
                amended_oracle_revision=amended_rev,
                prior_statuses={amd_item['obligation_id']: 'hold'},
                new_finding_ids=[],
            )
            self.assertEqual(res_amd['applied_amendment_count'], 1)
            self.assertEqual(res_amd['results'][amd_item['obligation_id']], 'failed')
            self.assertEqual(res_amd['next_results'][amd_item['obligation_id']], 'failed')

            with self.assertRaisesRegex(ValueError, 'fingerprint mismatch'):
                reacquire_and_evaluate_obligations(
                    amd_arch_dir,
                    report=a_rep,
                    chip_root=chip,
                    amendments_folder=amd_dir,
                    expected_signer_fingerprint='0' * 64,
                    amended_oracle_revision=amended_rev,
                )

            # P1-1: build_layer0_from_dag + attach_layer0_reacquisition plumb amended_oracle_revision consistently.
            amd_reacq_p = root / 'amd_reacq.json'
            amd_full_plan = {
                'schema': 'prism.development-plan/v1',
                'epoch': 1,
                'dag': {'work_nodes': ['W_bgr'], 'integration_nodes': ['I_top']},
                'atomic_gates': {
                    'W_bgr': {
                        'oracle_cmd': 'verify/run_work.py',
                        'recipe': 'ana/v1',
                        'testbench': 'verify/run_work.py',
                        'corners': ['tt', 'ss'],
                        'required_checks': ['vref_min'],
                        'budget_axes': ['area_um2'],
                    },
                },
                'subagent_tasks': {
                    'W_bgr': {
                        'write_scope': ['workspace/cells/W_bgr/design.json'],
                        'architect': 'prism-architect',
                        'builder': 'prism-builder',
                        'reviewer': 'prism-reviewer',
                        'max_attempts': 4,
                        'escalation': 'human_hg1',
                    },
                },
                'abort_policy': {
                    'stagnation_limit': 3,
                    'physical_impossibility_pct': 30,
                    'max_oracle_failures': 2,
                },
                'integration_gate': {
                    'node': 'I_top',
                    'oracle_cmd': 'verify/run_integration.py',
                    'recipe': 'top/v1',
                    'corners': ['tt'],
                    'required_checks': ['top_drc'],
                },
                'design_contract': plan['design_contract'],
            }
            amd_full_plan_v2 = deepcopy(amd_full_plan)
            amd_full_plan_v2['atomic_gates']['W_bgr']['oracle_cmd'] = 'verify/run_work_v2.py'
            chip2 = root / 'chip_amd_l0'
            amd_dir2 = root / 'amd_dir2'
            dag_yaml2 = (
                b'schema: prism.dag/v1\n'
                b'nodes:\n'
                b'  - id: C_if\n    kind: Contract\n    ports: [spec]\n'
                b'  - id: C_budget\n    kind: Contract\n    ports: [W_bgr, total]\n'
                b'  - id: G1_walking_skeleton\n    kind: Integration\n    ports: [skeleton]\n'
                b'  - id: W_bgr\n    kind: Work\n    level: L2\n    ports: [out, budget]\n'
                b'    write_scope:\n      - workspace/cells/W_bgr/design.json\n'
                b'  - id: A_budget_check\n    kind: Check\n    ports: [verdict]\n'
                b'  - id: I_top\n    kind: Integration\n    ports: [top]\n'
                b'edges:\n'
                b'  - {from: C_if, to: G1_walking_skeleton, kind: bind, port: spec}\n'
                b'  - {from: G1_walking_skeleton, to: W_bgr, kind: unlock, requires: Frozen}\n'
                b'  - {from: C_if, to: W_bgr, kind: bind, port: spec}\n'
                b'  - {from: C_budget, to: W_bgr, kind: bind, port: W_bgr}\n'
                b'  - {from: W_bgr, to: A_budget_check, kind: bind, port: budget}\n'
                b'  - {from: C_budget, to: A_budget_check, kind: bind, port: total}\n'
                b'  - {from: W_bgr, to: I_top, kind: bind, port: out}\n'
                b'  - {from: A_budget_check, to: I_top, kind: unlock, requires: Pass}\n'
            )
            budget_yaml2 = (
                b'schema: prism.budget/v1\n'
                b'epoch: 1\n'
                b'total:\n  area_um2: 50000\n'
                b'reserve:\n  area_um2: 10000\n'
                b'allocations:\n  W_bgr:\n    area_um2: 30000\n'
                b'estimates:\n  W_bgr:\n    area_um2: 15000\n'
                b'rules:\n  area_um2: Sum\n'
            )
            frozen2 = _init_git_repo(chip2, {
                'governance/plan.json': canonical(amd_full_plan),
                'governance/budget.yaml': budget_yaml2,
                'governance/dag.yaml': dag_yaml2,
                'verify/run_work.py': verify_v1,
            })
            amd_rev2 = _commit_files(chip2, {
                'governance/plan.json': canonical(amd_full_plan_v2),
                'verify/run_work_v2.py': verify_v2,
            }, 'amend full plan')
            with patch('prism_runtime.oracle_amendment_runner._assert_human_owner_operator'):
                fp2 = amendment_signer_fingerprint(amd_dir2)
                amd_rec2 = approve_oracle_amendment(
                    amd_dir2,
                    {
                        'schema': 'prism.oracle-amendment/v1',
                        'amendment_id': 'AMD-002',
                        'frozen_commit': frozen2,
                        'epoch': 1,
                        'direction': 'bugfix',
                        'reason': 'Switch W_bgr oracle_cmd to run_work_v2.py',
                        'changed_files': ['governance/plan.json', 'verify/run_work_v2.py'],
                        'affected_works': ['W_bgr'],
                        'base_oracle_tree_sha256': base_oracle,
                        'new_oracle_tree_sha256': new_oracle,
                    },
                    dag_nodes={'W_bgr': {'depends_on': []}},
                    plan=amd_full_plan,
                    base_plan=amd_full_plan,
                    new_plan=amd_full_plan_v2,
                    expected_signer_fingerprint=fp2,
                )
            amd_item2 = contract_items(amd_full_plan_v2['design_contract'])[0]
            amd_rule2 = amd_full_plan_v2['design_contract']['requirements']['R_VREF']
            rows2 = {
                cid: {
                    'point': pt, 'contract_sha256': digest(amd_rule2), 'valid': True,
                    'file': 'vref.dat', 'sha256': ev_s, 'idealizations': [],
                    'value': 11395 if cid == '2' else 11420,
                }
                for cid, pt in amd_rule2['conditions'].items()
            }
            doc2 = {
                'frozen_commit': frozen2, 'candidate_commit': 'b' * 40,
                'plan_sha256': digest(amd_full_plan_v2), 'oracle_tree_sha256': new_oracle,
                'node': 'W_bgr', 'schema': 'prism.review-measurements/v1',
                'closures': [{
                    'frozen_commit': frozen2, 'candidate_commit': 'b' * 40,
                    'plan_sha256': digest(amd_full_plan_v2), 'oracle_tree_sha256': new_oracle,
                    'check': 'vref_min', 'obligation_id': amd_item2['obligation_id'],
                    'obligation_sha256': digest(amd_item2), 'evidence': 'vref.dat',
                    'sha256': ev_s, 'result': 'Pass',
                }],
                'requirements': {'R_VREF': rows2},
            }
            doc2_b = canonical(doc2)
            doc2_s = sha256(doc2_b).hexdigest()
            arch2 = {
                'schema': ARTIFACT_MANIFEST_SCHEMA, 'frozen_commit': frozen2, 'candidate_commit': 'b' * 40,
                'plan_sha256': digest(amd_full_plan), 'oracle_tree_sha256': new_oracle,
                'nodes': {'W_bgr': {'files': {
                    'vref.dat': {'sha256': ev_s, 'bytes': len(ev_b), 'relpath': 'W_bgr/vref.dat'},
                    'prism_review.json': {'sha256': doc2_s, 'bytes': len(doc2_b), 'relpath': 'W_bgr/prism_review.json'},
                }}},
            }
            rep2 = {
                'frozen_commit': frozen2, 'candidate_commit': 'b' * 40,
                'plan_sha256': digest(amd_full_plan), 'effective_plan_sha256': digest(amd_full_plan_v2),
                'oracle_tree_sha256': new_oracle, 'applied_amendments': [amd_rec2],
                'artifact_manifest_sha256': digest(arch2),
                'work_results': {'W_bgr': {
                    'passed': True,
                    'measurement': {
                        'schema': 'prism.work-measurement/v1', 'work_id': 'W_bgr', 'commit_sha': 'b' * 40,
                        'corners': ['tt', 'ss'], 'metrics': {'vref_uv': 11395},
                        'checks': {'vref_min': 'Pass', 'closure:' + digest(amd_item2): 'Pass'},
                        'artifacts': {'vref.dat': ev_s, 'prism_review.json': doc2_s},
                    },
                }},
                'integration_results': {},
            }
            arch2_dir = root / 'arch2_amd'
            _write_archive(arch2_dir, 'W_bgr', 'vref.dat', ev_b, doc2_b, arch2)
            dag2_p, hg1_2_p = root / 'dag2.json', root / 'hg1_2.json'
            dag2_p.write_bytes(canonical(rep2))
            hg1_2_p.write_bytes(canonical({
                'schema': 'prism.hg1-manifest/v1', 'project': 'amd2', 'epoch': 1,
                'commit_sha': frozen2, 'plan_sha256': digest(amd_full_plan),
                'hg2_closure_items': [amd_item2],
            }))
            with self.assertRaisesRegex(ValueError, 'amended plan requires'):
                hg2_chip.build_layer0_from_dag(
                    chip2, dag2_p, hg1_2_p, artifacts_dir=arch2_dir,
                    amendments_folder=amd_dir2, expected_signer_fingerprint=fp2,
                )
            l0_amd = hg2_chip.build_layer0_from_dag(
                chip2, dag2_p, hg1_2_p, artifacts_dir=arch2_dir,
                amendments_folder=amd_dir2, expected_signer_fingerprint=fp2,
                amended_oracle_revision=amd_rev2,
            )
            attach_layer0_reacquisition(
                l0_amd, root=chip2, dag_report_path=dag2_p, hg1_manifest_path=hg1_2_p,
                artifacts_dir=arch2_dir, amendments_folder=amd_dir2,
                expected_signer_fingerprint=fp2, amended_oracle_revision=amd_rev2,
                reacquire_out=amd_reacq_p,
            )
            self.assertEqual(l0_amd['obligation_reacquisition']['applied_amendment_count'], 1)
            self.assertEqual(l0_amd['obligation_reacquisition']['results'][amd_item2['obligation_id']], 'failed')

    def test_hg2_layer0_cli_reacquire_and_umask_0077(self) -> None:
        from tests.test_adversarial_p0_budget import _make_chip_repo, _minimal_gds
        from tests.test_rev51_contract import _controls, make_plan, measured_g1

        with TemporaryDirectory(dir='/tmp') as td:
            base = Path(td)
            root = base / 'chip'
            root.mkdir()
            _make_chip_repo(root)
            target = root / 'governance/plan.json'
            plan = json.loads(target.read_bytes())
            c = make_plan()['design_contract']
            c['inspection'] = {
                'node': 'I_top', 'schematic': 'candidate.sch', 'gds': 'final_gds.gds',
                'dependencies': ['block.sch', 'block.sym'],
            }
            req = c['requirements']['R1']
            req.update(node='I_top', check='top_pex_sim', evidence='sweep.csv')
            items = [
                {
                    'id': f'Q{i}', 'node': 'I_top', 'check': 'top_pex_sim', 'summary': f'case {i}',
                    'owner': 'test', 'source': 'design', 'evidence': 'sweep.csv', 'criterion': 'below limit', 'scope': 'tt',
                }
                for i in range(2)
            ]
            c['obligations'] = items
            frozen_items = [{**o, 'obligation_id': 'contract:' + o['id']} for o in items]
            plan['design_contract'] = c
            target.write_bytes(canonical(plan))
            program = root / 'verify/run_integration.py'
            insert = """
extra = {}
if art_dir:
    out = Path(art_dir)
    arts['final_gds.gds'] = gds_sha
    def save(name, payload):
        (out/name).write_bytes(payload)
        arts[name] = hashlib.sha256(payload).hexdigest()
    save('candidate.sch', b'v {xschem version=3.4.5 file_version=1.2}\\nC {block.sym} 0 0 0 0 {name=x1}')
    save('block.sym', b'v {xschem version=3.4.5 file_version=1.2}\\nK {type=subcircuit}\\nL 4 0 0 10 10 {}')
    save('block.sch', b'v {xschem version=3.4.5 file_version=1.2}\\nN 0 0 10 0 {}')
    save('sweep.csv', b'59000,59001,59002,59003')
    bindings = dict(plan_sha256=os.environ['PRISM_EFFECTIVE_PLAN_SHA256'],
                    oracle_tree_sha256=os.environ['PRISM_ORACLE_TREE_SHA256'])
    closures = []
    for key, sha in obligations:
        closures.append(dict(bindings, obligation_id=key, obligation_sha256=sha, check='top_pex_sim',
                             evidence='sweep.csv', sha256=arts['sweep.csv'], result='Pass'))
        extra['closure:'+sha] = 'Pass'
    rows = {i: dict(valid=True, point=p, value=59000+int(i), file='sweep.csv', sha256=arts['sweep.csv'],
                    contract_sha256=rule_sha, idealizations=[]) for i,p in conditions.items()}
    doc = dict(bindings, node='I_top', schema='prism.review-measurements/v1', closures=closures,
               candidate_commit=os.environ['PRISM_CANDIDATE_COMMIT'], frozen_commit=os.environ['PRISM_FROZEN_COMMIT'],
               requirements={'R1': rows})
    save('prism_review.json', json.dumps(doc, sort_keys=True).encode())
"""
            config = (
                'conditions = ' + repr(req['conditions'])
                + '\nrule_sha = ' + repr(digest(req))
                + '\nobligations = ' + repr([(it['obligation_id'], digest(it)) for it in frozen_items])
            )
            program.write_text(program.read_text().replace(
                'b"TOP-GDS-" + rtl.encode("utf-8")', repr(_minimal_gds('top', subcells=('block',))),
            ))
            program.write_text(
                program.read_text()
                .replace('print(json.dumps(', config + insert + '\nprint(json.dumps(')
                .replace('"checks": {', '"checks": {**extra, ')
            )
            (root / 'verify/run_l1.py').write_text('print(' + repr(json.dumps(measured_g1())) + ')')
            _controls(root, plan)
            _git(root, 'add', '.')
            _git(root, 'commit', '-am', 'test: prepare pr4 cli fixture')
            head = _git(root, 'rev-parse', 'HEAD')
            report = run_chip_dag(root, head, head, allow_unfrozen_dry_run=True, artifacts_out=base / 'art')
            observed = run_l1_oracle(root, head)
            manifest = {
                'schema': 'prism.hg1-manifest/v1', 'project': 'adversarial-demo', 'epoch': 1,
                'commit_sha': head, 'plan_sha256': digest(plan), 'hg2_closure_items': frozen_items,
                'design_contract': c, 'design_contract_sha256': digest(c),
                'g1_measurement': observed['measurement'],
            }
            dag_p = base / 'dag.json'
            hg1_p = base / 'hg1.json'
            prior_p = base / 'prior.json'
            reacq_p = base / 'reacq.json'
            dag_p.write_bytes(canonical(report))
            hg1_p.write_bytes(canonical(manifest))
            prior_p.write_bytes(canonical({
                'prior_statuses': {'contract:Q0': 'hold', 'contract:Q1': 'hold'},
                'new_finding_ids': [],
            }))

            base_out = hg2_chip.build_layer0_from_dag(root, dag_p, hg1_p, artifacts_dir=base / 'art')
            # Test under permissive umask(0o022) AND overwriting a pre-existing 0o644 file (P2-5).
            old_umask = os.umask(0o022)
            try:
                buf = StringIO()
                with redirect_stdout(buf):
                    rc = cli_main([
                        'hg2-layer0',
                        '--root', str(root),
                        '--dag-report', str(dag_p),
                        '--hg1-manifest', str(hg1_p),
                        '--artifacts-dir', str(base / 'art'),
                        '--prior-holds', str(prior_p),
                        '--reacquire-out', str(reacq_p),
                        '--json',
                    ])
                self.assertEqual(rc, 1)
                self.assertEqual(stat.S_IMODE(reacq_p.stat().st_mode), 0o600)
                reacq_p.chmod(0o644)
                self.assertEqual(stat.S_IMODE(reacq_p.stat().st_mode), 0o644)
                with redirect_stdout(StringIO()):
                    rc2 = cli_main([
                        'hg2-layer0',
                        '--root', str(root),
                        '--dag-report', str(dag_p),
                        '--hg1-manifest', str(hg1_p),
                        '--artifacts-dir', str(base / 'art'),
                        '--prior-holds', str(prior_p),
                        '--reacquire-out', str(reacq_p),
                        '--json',
                    ])
                self.assertEqual(rc2, 1)
                self.assertEqual(stat.S_IMODE(reacq_p.stat().st_mode), 0o600)
            finally:
                os.umask(old_umask)
            payload = json.loads(buf.getvalue())
            # layer0 itself must be byte-identical with or without --reacquire-out.
            self.assertEqual(canonical(payload['layer0']), canonical(base_out['layer0']))
            self.assertEqual(payload['layer0_sha256'], base_out['layer0_sha256'])
            self.assertEqual(sorted(payload['released_hold_ids']), ['contract:Q0', 'contract:Q1'])
            self.assertEqual(payload['verification_boundary']['schema'], VERIFICATION_BOUNDARY_SCHEMA)
            reacq_disk = json.loads(reacq_p.read_text(encoding='utf-8'))
            self.assertEqual(reacq_disk['schema'], OBLIGATION_REACQUISITION_SCHEMA)
            self.assertTrue(reacq_disk['all_next_closed'])

            # Negative runtime guards via attach_layer0_reacquisition (including P1-3 key-set mismatch).
            with self.assertRaisesRegex(ValueError, 'requires --artifacts-dir'):
                attach_layer0_reacquisition(
                    deepcopy(base_out), root=root, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    reacquire_out=base / 'bad.json',
                )
            with self.assertRaisesRegex(ValueError, 'allow-reused-receipts'):
                attach_layer0_reacquisition(
                    deepcopy(base_out), root=root, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    artifacts_dir=base / 'art', allow_reused_receipts=True, reacquire_out=base / 'bad.json',
                )
            with self.assertRaisesRegex(ValueError, 'external'):
                attach_layer0_reacquisition(
                    deepcopy(base_out), root=root, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    artifacts_dir=base / 'art', reacquire_out=root / 'inside_reacq.json',
                )
            link_p = base / 'link_reacq.json'
            link_p.symlink_to(reacq_p)
            with self.assertRaisesRegex(ValueError, 'external artifact|symlink'):
                attach_layer0_reacquisition(
                    deepcopy(base_out), root=root, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    artifacts_dir=base / 'art', reacquire_out=link_p,
                )
            with self.assertRaisesRegex(ValueError, 'external artifact|symlink'):
                attach_layer0_reacquisition(
                    deepcopy(base_out), root=root, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    artifacts_dir=base / 'art', prior_holds_path=link_p,
                )
            tampered_l0 = deepcopy(base_out)
            tampered_l0['layer0']['review_evidence']['obligation_results']['contract:EXTRA'] = 'closed'
            with self.assertRaisesRegex(ValueError, 'key set disagrees'):
                attach_layer0_reacquisition(
                    tampered_l0, root=root, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    artifacts_dir=base / 'art', reacquire_out=base / 'bad2.json',
                )


class VerificationBoundaryTests(unittest.TestCase):
    def test_boundary_summary_reviewer_facts_and_human_sheets(self) -> None:
        plan = _make_full_v2_plan()
        validate_contract(plan)
        dc = plan['design_contract']
        rule = dc['requirements']['R_VREF']
        obs_win = canonical_observation_window(rule['observation_window'])
        ev_sha = sha256(b'vref-data').hexdigest()
        doc = {
            'schema': 'prism.review-measurements/v1',
            'node': 'W_bgr',
            'frozen_commit': 'a' * 40,
            'candidate_commit': 'b' * 40,
            'plan_sha256': digest(plan),
            'oracle_tree_sha256': 'd' * 64,
            'closures': [],
            'requirements': {
                'R_VREF': {
                    cid: {
                        'point': pt,
                        'contract_sha256': digest(rule),
                        'valid': True,
                        'file': 'vref.dat',
                        'sha256': ev_sha,
                        'idealizations': ['ideal_supply_rail'],
                        'observed_window': obs_win,
                        'value': 11412 if cid == '3' else 11450,
                    }
                    for cid, pt in rule['conditions'].items()
                }
            },
        }
        layer0 = {
            'parent_hg1': {'manifest_sha256': '', 'plan_sha256': digest(plan)},
            'worktree_ref': 'b' * 40,
            'oracle_amendments': [],
            'review_evidence': {
                'design_contract': dc,
                'documents': {'W_bgr': doc},
                'obligation_results': {'contract:OBL_VREF': 'closed', 'contract:OBL_LVS': 'closed'},
            },
        }
        vb = summarize_verification_boundary(plan, layer0=layer0)
        self.assertEqual(vb['schema'], VERIFICATION_BOUNDARY_SCHEMA)
        self.assertFalse(_has_float(vb))
        self.assertEqual(vb['counts']['mechanically_verified_total'], 1)
        self.assertEqual(vb['counts']['mechanically_closed'], 1)
        self.assertEqual(vb['counts']['structural_only_obligations'], 1)
        self.assertEqual(vb['counts']['excluded_boundaries'], 1)
        self.assertEqual(vb['counts']['endpoint_only_justified_axes'], 1)
        self.assertEqual(vb['counts']['active_idealizations'], 1)
        self.assertEqual(vb['counts']['per_corner_interior_gaps'], 1)
        self.assertEqual(vb['counts']['unlinked_obligations'], 0)
        mech = vb['mechanically_verified_obligations'][0]
        self.assertEqual(mech['requirement_id'], 'R_VREF')
        self.assertEqual(mech['valid_measured_condition_count'], 4)
        self.assertEqual(mech['worst_condition'], '3')
        self.assertEqual(mech['worst_margin_scaled'], 12)
        self.assertEqual(type(mech['worst_margin_scaled']), int)
        self.assertEqual(vb['unassessed_or_excluded']['per_corner_interior_gaps'][0]['slice'], {'corner': 'ss'})

        # Empty dict for non-contract plans.
        self.assertEqual(summarize_verification_boundary({'epoch': 1}), {})

        # P1-4: Stale/unverified obligations never report valid measured counts or margins.
        stale_vb = summarize_verification_boundary(
            plan,
            layer0=layer0,
            obligation_results={'contract:OBL_VREF': 'stale', 'contract:OBL_LVS': 'closed'},
        )
        self.assertEqual(stale_vb['mechanically_verified_obligations'][0]['valid_measured_condition_count'], 0)
        self.assertNotIn('worst_margin_scaled', stale_vb['mechanically_verified_obligations'][0])

        # P2-2: Malformed float values in exclusions never crash summarize_verification_boundary.
        float_vb = summarize_verification_boundary({
            'design_contract': {'requirements': {'R1': {'exclusions': [{'point': {'temp': 85.0}}]}}},
        })
        self.assertEqual(float_vb['counts']['excluded_boundaries'], 1)

        # P2-3: Conflicting linkage (both requirement_id and non_numeric_kind) never appears in mechanically_verified.
        conflict_plan = deepcopy(plan)
        conflict_plan['design_contract']['obligations'][0]['non_numeric_kind'] = 'structural_lvs'
        conflict_plan['design_contract']['obligations'][0]['non_numeric_reason'] = 'dup'
        conflict_vb = summarize_verification_boundary(conflict_plan, layer0=layer0)
        self.assertEqual(conflict_vb['counts']['mechanically_verified_total'], 0)
        self.assertEqual(conflict_vb['counts']['unlinked_obligations'], 1)

        # chip_audit._facts attaches hash-bound verification_boundary; compact_facts rejects tampering & orphan hash (P2-4).
        manifest = {'schema': 'prism.hg1-manifest/v1', 'commit_sha': 'a' * 40, 'plan_sha256': digest(plan), 'hg2_closure_items': []}
        layer0['parent_hg1']['manifest_sha256'] = digest(manifest)
        files = {
            'governance/plan.json': canonical(plan),
            'governance/contract.json': canonical({'schema': 'prism.contract/v1'}),
            'verify/run_work.py': b'print("ok")\n',
        }
        facts = chip_audit._facts(layer0, files, files, manifest)
        self.assertEqual(facts['verification_boundary'], vb)
        self.assertEqual(facts['verification_boundary_sha256'], digest(vb))
        compacted = chip_audit.compact_facts(facts)
        self.assertEqual(compacted['original_verification_boundary_sha256'], digest(vb))
        self.assertEqual(compacted['verification_boundary_sha256'], digest(compacted['verification_boundary']))
        self.assertNotIn(
            'message',
            compacted['verification_boundary']['unassessed_or_excluded']['per_corner_interior_gaps'][0],
        )
        tampered = deepcopy(facts)
        tampered['verification_boundary']['counts']['excluded_boundaries'] = 99
        with self.assertRaisesRegex(ValueError, 'unbound verification_boundary'):
            chip_audit.compact_facts(tampered)
        orphan = deepcopy(facts)
        orphan.pop('verification_boundary')
        with self.assertRaisesRegex(ValueError, 'unbound verification_boundary'):
            chip_audit.compact_facts(orphan)

        models = {
            'prism-architect': 'google-ai-ultra/gemini-3.1-pro:high',
            'prism-builder': 'google-ai-ultra/gemini-3.1-pro:medium',
            'prism-reviewer': 'anthropic/claude-opus-4-6:high',
        }
        req = chip_audit.audit_request(facts, files, ['verify/run_work.py'], models, 'e' * 40, 'c' * 40)
        self.assertIn('verification_boundary.unassessed_or_excluded', req['instruction'])
        self.assertEqual(req['facts']['original_verification_boundary_sha256'], digest(vb))

        # Rebuild parity via _rebuild_verified_request.
        rebuilt_req = chip_audit._rebuild_verified_request(facts, files, req['facts'], layer0, models, 'e' * 40, 'c' * 40)
        self.assertEqual(canonical(rebuilt_req), canonical(req))

        # Human HG1 & HG2 review sheets render the verification boundary section in both ja and en.
        for lang in ('ja', 'en'):
            with display_language(lang):
                for is_hg1 in (True, False):
                    rendered = '\n'.join(_contract_tables(layer0['review_evidence'], is_hg1, layer0, {}))
                    self.assertIn('R_VREF', rendered)
                    self.assertIn('R_PM', rendered)
                    self.assertIn('OBL_LVS', rendered)
                    self.assertIn('inapplicable', rendered)
                    self.assertIn('analytic_bound', rendered)
                    self.assertIn('ideal_supply_rail', rendered)

        # compare_review invariance: no extra fields injected into layer0['review_evidence']!
        left_ev = deepcopy(layer0)
        left_ev['review_evidence']['design_contract']['requirements'].pop('R_PM', None)
        left_ev['review_evidence']['design_contract']['qualification'].pop('R_PM', None)
        left_ev['review_evidence']['design_contract_sha256'] = digest(left_ev['review_evidence']['design_contract'])
        l_doc_raw = canonical(left_ev['review_evidence']['documents']['W_bgr'])
        left_ev['review_evidence']['archive'] = {
            'schema': ARTIFACT_MANIFEST_SCHEMA,
            'frozen_commit': 'a' * 40,
            'candidate_commit': 'b' * 40,
            'plan_sha256': digest(plan),
            'oracle_tree_sha256': 'd' * 64,
            'nodes': {'W_bgr': {
                'total_bytes': 9 + len(l_doc_raw),
                'files': {
                    'vref.dat': {'sha256': ev_sha, 'bytes': 9, 'relpath': 'W_bgr/vref.dat'},
                    'prism_review.json': {'sha256': sha256(l_doc_raw).hexdigest(), 'bytes': len(l_doc_raw), 'relpath': 'W_bgr/prism_review.json'},
                },
            }},
        }
        left_ev['artifact_manifest_sha256'] = digest(left_ev['review_evidence']['archive'])
        right_ev = deepcopy(left_ev)
        right_ev['review_evidence']['documents']['W_bgr']['requirements']['R_VREF']['3']['value'] = 11415
        r_doc_raw = canonical(right_ev['review_evidence']['documents']['W_bgr'])
        right_ev['review_evidence']['archive']['nodes']['W_bgr']['files']['prism_review.json'] = {
            'sha256': sha256(r_doc_raw).hexdigest(), 'bytes': len(r_doc_raw), 'relpath': 'W_bgr/prism_review.json',
        }
        right_ev['review_evidence']['archive']['nodes']['W_bgr']['total_bytes'] = 9 + len(r_doc_raw)
        right_ev['artifact_manifest_sha256'] = digest(right_ev['review_evidence']['archive'])
        compare_review(left_ev, right_ev, {'W_bgr.vref_uv': 5})
        self.assertNotIn('verification_boundary', left_ev['review_evidence'])
