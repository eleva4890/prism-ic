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
    parse_prior_hold_context,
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

        # Previous reacquisition output chains next_results (preferred) or results with provenance (PR23-5).
        reacq_base = {
            'schema': OBLIGATION_REACQUISITION_SCHEMA,
            'frozen_commit': 'a' * 40,
            'candidate_commit': 'b' * 40,
            'plan_sha256': 'c' * 64,
            'archive_manifest_sha256': 'd' * 64,
        }
        p3, f3 = parse_prior_hold_input({
            **reacq_base,
            'results': {'contract:OBL_VREF': 'closed'},
            'next_results': {'contract:OBL_VREF': 'hold'},
            'unresolved_finding_ids': ['contract:OBL_VREF'],
        }, expected_frozen_commit='a' * 40, expected_plan_sha256='c' * 64)
        self.assertEqual(p3, {'contract:OBL_VREF': 'hold'})
        self.assertEqual(f3, {'contract:OBL_VREF'})
        p4, _ = parse_prior_hold_input({
            **reacq_base,
            'results': {'contract:OBL_VREF': 'failed'},
        }, expected_frozen_commit='a' * 40, expected_plan_sha256='c' * 64)
        self.assertEqual(p4, {'contract:OBL_VREF': 'failed'})

        # Envelope with matching schema passes; wrong schema fails closed (P2-1).
        p2s, f2s = parse_prior_hold_input({
            'schema': PRIOR_HOLDS_ENVELOPE_SCHEMA,
            'prior_statuses': {'contract:OBL_VREF': 'hold'},
            'new_finding_ids': [],
            'resolved_finding_ids': ['contract:OBL_VREF'],
        })
        self.assertEqual(p2s, {'contract:OBL_VREF': 'hold'})
        self.assertEqual(f2s, set())

        # Fail-closed rejections (including PR23-5 provenance and key-set mismatches).
        for bad in (
            ['contract:OBL_VREF'],
            {'contract:OBL_VREF': 'pending'},
            {'prior_statuses': {'contract:OBL_VREF': 'hold'}, 'new_finding_ids': 'contract:OBL_VREF'},
            {'prior_statuses': {'contract:OBL_VREF': 'hold'}, 'new_finding_ids': ['a', 'a']},
            {'prior_statuses': {'contract:OBL_VREF': 'hold'}, 'new_finding_ids': ['a'], 'resolved_finding_ids': ['a']},
            {'new_finding_ids': ['contract:OBL_VREF']},
            {'prior_statuses': {}, 'extra': 1},
            {'schema': 'wrong/v99', 'prior_statuses': {'contract:OBL_VREF': 'hold'}},
            {'schema': OBLIGATION_REACQUISITION_SCHEMA},
            {
                **reacq_base,
                'results': {'contract:OBL_VREF': 'closed'},
                'prior_statuses': {'contract:OBL_VREF': 'hold'},
                'new_finding_ids': ['contract:OBL_VREF'],
            },
            {
                **reacq_base,
                'results': {'contract:OBL_VREF': 'closed', 'contract:OBL_2': 'closed'},
                'next_results': {'contract:OBL_VREF': 'hold'},
            },
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_prior_hold_input(bad)
        with self.assertRaisesRegex(ValueError, 'frozen_commit disagrees'):
            parse_prior_hold_input(
                {**reacq_base, 'results': {'contract:OBL_VREF': 'hold'}},
                expected_frozen_commit='e' * 40,
                expected_plan_sha256='c' * 64,
            )
        with self.assertRaisesRegex(ValueError, 'plan_sha256 disagrees'):
            parse_prior_hold_input(
                {**reacq_base, 'results': {'contract:OBL_VREF': 'hold'}},
                expected_frozen_commit='a' * 40,
                expected_plan_sha256='f' * 64,
            )

    def test_hold_release_violation_degradation_and_unknown_ids(self) -> None:
        plan = _make_contract_plan()
        with TemporaryDirectory() as td:
            root = Path(td)
            chip = root / 'chip'
            frozen_sha = _init_git_repo(chip, {'governance/plan.json': canonical(plan)})

            # 1) Passing evidence with unfrozen report (freeze_verified=False) must NOT release holds (PR23-6).
            pass_dir = root / 'arch_pass'
            item, report, _, archive, _, ev_bytes, doc_bytes = _build_bundle(
                plan, values={'0': 11420, '1': 11410, '2': 11400, '3': 11405}, frozen_commit=frozen_sha,
            )
            _write_archive(pass_dir, 'W_bgr', 'vref.dat', ev_bytes, doc_bytes, archive)
            oid = item['obligation_id']
            unfrozen_hold = reacquire_and_evaluate_obligations(
                pass_dir,
                report=report,
                chip_root=chip,
                prior_statuses={oid: 'hold'},
                new_finding_ids=[],
            )
            self.assertFalse(unfrozen_hold['freeze_verified'])
            self.assertEqual(unfrozen_hold['results'][oid], 'closed')
            self.assertEqual(unfrozen_hold['next_results'][oid], 'hold')
            self.assertEqual(unfrozen_hold['released_hold_ids'], [])
            self.assertTrue(unfrozen_hold['hold_release_blocked_unfrozen'])
            self.assertFalse(unfrozen_hold['all_next_closed'])

            # 2) New Reviewer finding keeps a closed obligation on hold and records unresolved_finding_ids (PR23-1).
            reheld = reacquire_and_evaluate_obligations(
                pass_dir,
                report=report,
                chip_root=chip,
                prior_statuses={oid: 'closed'},
                new_finding_ids=[oid],
            )
            self.assertEqual(reheld['next_results'][oid], 'hold')
            self.assertEqual(reheld['unresolved_finding_ids'], [oid])
            self.assertEqual(reheld['released_hold_ids'], [])
            self.assertEqual(reheld['remaining_open_ids'], [oid])
            self.assertFalse(reheld['all_next_closed'])

            # 3) Chain reheld output back into the SAME archive: hold MUST stay held (PR23-1).
            ctx = parse_prior_hold_context(
                reheld,
                expected_frozen_commit=report['frozen_commit'],
                expected_plan_sha256=report['plan_sha256'],
            )
            self.assertEqual(ctx['prior_statuses'], {oid: 'hold'})
            self.assertEqual(ctx['prior_unresolved_finding_ids'], {oid})
            re_same = reacquire_and_evaluate_obligations(
                pass_dir,
                report=report,
                chip_root=chip,
                prior_statuses=ctx['prior_statuses'],
                new_finding_ids=ctx['new_finding_ids'],
                prior_unresolved_finding_ids=ctx['prior_unresolved_finding_ids'],
                prior_archive_manifest_sha256=ctx['prior_archive_manifest_sha256'],
            )
            self.assertEqual(re_same['next_results'][oid], 'hold')
            self.assertEqual(re_same['unresolved_finding_ids'], [oid])
            self.assertEqual(re_same['released_hold_ids'], [])
            self.assertFalse(re_same['all_next_closed'])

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
            with self.assertRaisesRegex(ValueError, 'oracle revision tree differs'):
                reacquire_and_evaluate_obligations(
                    amd_arch_dir,
                    report=a_rep,
                    chip_root=chip,
                    amendments_folder=amd_dir,
                    expected_signer_fingerprint=signer_fp,
                    amended_oracle_revision=frozen_sha,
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
            # PR23-6: Unfrozen dry-run never releases holds.
            self.assertEqual(payload['released_hold_ids'], [])
            self.assertEqual(payload['verification_boundary']['schema'], VERIFICATION_BOUNDARY_SCHEMA)
            reacq_disk = json.loads(reacq_p.read_text(encoding='utf-8'))
            self.assertEqual(reacq_disk['schema'], OBLIGATION_REACQUISITION_SCHEMA)
            self.assertFalse(reacq_disk['freeze_verified'])
            self.assertFalse(reacq_disk['all_next_closed'])
            self.assertTrue(reacq_disk['hold_release_blocked_unfrozen'])

            # PR23-3: Reject overwriting inputs, archive files, and hardlink aliases.
            orig_hg1_bytes = hg1_p.read_bytes()
            orig_dag_bytes = dag_p.read_bytes()
            orig_prior_bytes = prior_p.read_bytes()
            orig_sweep_bytes = (base / 'art' / 'I_top' / 'sweep.csv').read_bytes()
            for bad_out in (hg1_p, dag_p, prior_p, base / 'art' / 'I_top' / 'sweep.csv'):
                with self.assertRaisesRegex(ValueError, 'overwrite|protected directory|aliases'):
                    attach_layer0_reacquisition(
                        deepcopy(base_out), root=root, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                        artifacts_dir=base / 'art', prior_holds_path=prior_p, reacquire_out=bad_out,
                    )
            hardlink_p = base / 'hardlink_reacq.json'
            os.link(hg1_p, hardlink_p)
            with self.assertRaisesRegex(ValueError, 'aliases|hardlink|external artifact'):
                attach_layer0_reacquisition(
                    deepcopy(base_out), root=root, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    artifacts_dir=base / 'art', reacquire_out=hardlink_p,
                )
            hardlink_p.unlink()
            self.assertEqual(hg1_p.read_bytes(), orig_hg1_bytes)
            self.assertEqual(dag_p.read_bytes(), orig_dag_bytes)
            self.assertEqual(prior_p.read_bytes(), orig_prior_bytes)
            self.assertEqual((base / 'art' / 'I_top' / 'sweep.csv').read_bytes(), orig_sweep_bytes)

            # PR23-4: Passing a FIFO to --prior-holds fails immediately without blocking.
            fifo_p = base / 'fifo_prior.json'
            os.mkfifo(fifo_p)
            with self.assertRaisesRegex(ValueError, 'regular file'):
                attach_layer0_reacquisition(
                    deepcopy(base_out), root=root, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    artifacts_dir=base / 'art', prior_holds_path=fifo_p, reacquire_out=base / 'fifo_out.json',
                )

            # Negative runtime guards via attach_layer0_reacquisition (including P1-3 key-set mismatch & PR23-8).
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
            # PR23-8(1): Single obligation status disagreement AND archive blocker fail closed.
            tampered_val = deepcopy(base_out)
            tampered_val['layer0']['review_evidence']['obligation_results']['contract:Q0'] = 'unverified'
            with self.assertRaisesRegex(ValueError, 'disagrees with Layer-0'):
                attach_layer0_reacquisition(
                    tampered_val, root=root, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    artifacts_dir=base / 'art', reacquire_out=base / 'bad3.json',
                )
            for arch_blk in ('unverified_archived_artifacts: missing', 'unverified_inspection: bad'):
                tampered_blk = deepcopy(base_out)
                tampered_blk['layer0']['hard_blockers'] = [arch_blk]
                with self.assertRaisesRegex(ValueError, 'archive verification failed'):
                    attach_layer0_reacquisition(
                        tampered_blk, root=root, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                        artifacts_dir=base / 'art', reacquire_out=base / 'bad4.json',
                    )

    def test_pr23_signed_release_amendment_regressions_and_mutations(self) -> None:
        from prism_core.oracle_amendment import AMENDMENT_SCHEMA
        from prism_runtime import verification_release as vr

        # PR23-2(a): build_layer0_from_dag with amendments_folder + amended_oracle_revision + budget_ledger
        # (non-verification_release path) must NOT raise UnboundLocalError.
        from tests.test_adversarial_p0_budget import _make_chip_repo
        with TemporaryDirectory(dir='/tmp') as td:
            root = Path(td)
            chip = root / 'chip'
            chip.mkdir()
            amd_dir = root / 'amd'
            ledger = root / 'ledger.json'
            _make_chip_repo(chip, emit_artifacts=False)
            frozen_sha = _git(chip, 'rev-parse', 'HEAD')
            plan = json.loads((chip / 'governance/plan.json').read_bytes())
            v1_oracle_map = {
                p.relative_to(chip).as_posix(): p.read_bytes()
                for p in (chip / 'verify').rglob('*')
                if p.is_file()
            }
            v2_py = b'print("v2")\n'
            new_plan = deepcopy(plan)
            new_plan['atomic_gates']['W_digital']['oracle_cmd'] = 'verify/run_work_v2.py'
            (chip / 'verify/run_work_v2.py').write_bytes(v2_py)
            (chip / 'governance/plan.json').write_bytes(canonical(new_plan))
            _git(chip, 'add', 'verify/run_work_v2.py', 'governance/plan.json')
            _git(chip, 'commit', '-qm', 'amend verify and oracle_cmd')
            amd_rev = _git(chip, 'rev-parse', 'HEAD')
            new_oracle_map = {**v1_oracle_map, 'verify/run_work_v2.py': v2_py}
            proposal = {
                'schema': AMENDMENT_SCHEMA,
                'epoch': 1,
                'amendment_id': 'a1',
                'frozen_commit': frozen_sha,
                'changed_files': ['governance/plan.json', 'verify/run_work_v2.py'],
                'affected_works': ['W_digital'],
                'base_oracle_tree_sha256': oracle_tree_digest(v1_oracle_map),
                'new_oracle_tree_sha256': oracle_tree_digest(new_oracle_map),
                'estimated_reverify_cpu_minutes': 1,
                'direction': 'bugfix',
                'reason': 'regression test',
            }
            fp = amendment_signer_fingerprint(amd_dir)
            approved = approve_oracle_amendment(
                amd_dir, proposal, base_plan=plan, new_plan=new_plan,
            )
            plan_sha = digest(plan)
            dag_rep = {
                'schema': 'prism.dag-report/v1',
                'frozen_commit': frozen_sha,
                'candidate_commit': frozen_sha,
                'plan_sha256': plan_sha,
                'effective_plan_sha256': digest(new_plan),
                'oracle_tree_sha256': oracle_tree_digest(new_oracle_map),
                'applied_amendments': [approved],
                'freeze_verified': False,
                'executed_works': ['W_digital'],
                'work_results': {'W_digital': {'measurement': {'checks': {'func_tb': 'Pass'}, 'budget_usage': {'area_um2': 10}, 'artifacts': {}}}},
                'integration_results': {},
                'compute_budget_status': {'attempts_used': 1, 'max_attempts': 3, 'hard_stop': False, 'usage_verified': True},
            }
            hg1_m = {
                'schema': 'prism.hg1-manifest/v1', 'project': 'demo', 'epoch': 1,
                'commit_sha': frozen_sha, 'plan_sha256': plan_sha, 'hg2_closure_items': [],
            }
            from prism_core.compute_budget import build_accounting_document
            ledger.write_bytes(canonical(build_accounting_document(
                epoch=1, attempts_used=1, attempts_by_work={'W_digital': 1},
            )))
            dag_p, hg1_p = root / 'dag.json', root / 'hg1.json'
            dag_p.write_bytes(canonical(dag_rep))
            hg1_p.write_bytes(canonical(hg1_m))
            # PR23-2(b): Non-contract amended plan succeeds even without amended_oracle_revision.
            out_no_rev = hg2_chip.build_layer0_from_dag(
                chip, dag_p, hg1_p, budget_ledger=ledger,
                amendments_folder=amd_dir, expected_signer_fingerprint=fp,
            )
            self.assertEqual(len(out_no_rev['layer0']['oracle_amendments']), 1)
            # PR23-2(a): With amended_oracle_revision AND budget_ledger, no UnboundLocalError.
            out_with_rev = hg2_chip.build_layer0_from_dag(
                chip, dag_p, hg1_p, budget_ledger=ledger,
                amendments_folder=amd_dir, expected_signer_fingerprint=fp,
                amended_oracle_revision=amd_rev,
            )
            self.assertEqual(len(out_with_rev['layer0']['oracle_amendments']), 1)
            # PR23-8(3): Wrong oracle tree in amended_oracle_revision is rejected by build_layer0_from_dag.
            with self.assertRaisesRegex(ValueError, 'oracle revision tree differs'):
                hg2_chip.build_layer0_from_dag(
                    chip, dag_p, hg1_p, budget_ledger=ledger,
                    amendments_folder=amd_dir, expected_signer_fingerprint=fp,
                    amended_oracle_revision=frozen_sha,
                )

        # PR23-8(2) & PR23-1/6: Real signed verification_release end-to-end hold release + single-fault mutations.
        with TemporaryDirectory(dir='/tmp') as td:
            root = Path(td)
            chip = root / 'chip'
            amd_dir = root / 'owner'
            ledger = root / 'epoch.json'
            fp = amendment_signer_fingerprint(amd_dir)
            dist_plan = _make_contract_plan()
            dist_plan['design_contract']['distribution'] = {
                'repository_id': 77,
                'signer_sha256': fp,
                'ledger_path_sha256': sha256(os.fsencode(ledger.resolve())).hexdigest(),
            }
            ctrl_in = b'{"ok":true}\n'
            ctrl_cmd = b'print("ok")\n'
            frozen_sha = _init_git_repo(chip, {
                'governance/plan.json': canonical(dist_plan),
                'verify/run_work.py': ctrl_cmd,
                'verify/fixtures/in.json': ctrl_in,
            })
            g1_meas = {
                'schema': 'prism.l1-measurement/v1',
                'blockers': [],
                'observed_controls': [{
                    'id': 'c1',
                    'toolchain_sha256': '1' * 64,
                    'command': 'verify/run_work.py',
                    'command_sha256': sha256(ctrl_cmd).hexdigest(),
                    'input': 'verify/fixtures/in.json',
                    'input_sha256': sha256(ctrl_in).hexdigest(),
                }],
            }
            item, rep_base, _, arch_base, _, ev_b, doc_b = _build_bundle(
                dist_plan, values={'0': 11420, '1': 11410, '2': 11400, '3': 11405}, frozen_commit=frozen_sha,
            )
            hg1_manifest = {
                'schema': 'prism.hg1-manifest/v1', 'project': 'demo', 'epoch': 1,
                'commit_sha': frozen_sha, 'plan_sha256': digest(dist_plan),
                'design_contract': dist_plan['design_contract'],
                'design_contract_sha256': digest(dist_plan['design_contract']),
                'hg2_closure_items': contract_items(dist_plan['design_contract']),
                'g1_measurement': g1_meas,
            }
            rel_out = root / 'release'
            with patch('prism_runtime.approval.verify_oracle_freeze', return_value={'hg1_manifest_sha256': digest(hg1_manifest)}), \
                    patch('prism_core.design_contract.verified_calibration', return_value=digest(g1_meas)), \
                    patch('prism_runtime.release_qualification.initialize', return_value=None), \
                    patch.object(vr, 'check_toolchain', return_value=None):
                vr.export(
                    chip, frozen_sha, frozen_sha, amd_dir, rel_out,
                    g1_meas, hg1_manifest=hg1_manifest,
                )
            with patch.dict(os.environ, {'GIT_INDEX_FILE': str(root / 'rel-index')}):
                _git(chip, f'--work-tree={rel_out}', 'add', '--all', '--', '.')
                rel_tree = _git(chip, 'write-tree')
                rel_tip = _git(chip, 'commit-tree', rel_tree, '-m', 'signed release 0')
            ctrl_oracle_sha = oracle_tree_digest({'verify/run_work.py': ctrl_cmd, 'verify/fixtures/in.json': ctrl_in})

            def _rebind_oracle(rep_d: dict, arch_d: dict, raw_doc: bytes) -> tuple[dict, dict, bytes]:
                d_obj = json.loads(raw_doc.decode())
                d_obj['oracle_tree_sha256'] = ctrl_oracle_sha
                d_obj['closures'][0]['oracle_tree_sha256'] = ctrl_oracle_sha
                new_doc_b = canonical(d_obj)
                new_doc_sha = sha256(new_doc_b).hexdigest()
                arch_out = deepcopy(arch_d)
                arch_out['oracle_tree_sha256'] = ctrl_oracle_sha
                arch_out['nodes']['W_bgr']['files']['prism_review.json']['sha256'] = new_doc_sha
                arch_out['nodes']['W_bgr']['files']['prism_review.json']['bytes'] = len(new_doc_b)
                rep_out = deepcopy(rep_d)
                rep_out['oracle_tree_sha256'] = ctrl_oracle_sha
                rep_out['work_results']['W_bgr']['measurement']['artifacts']['prism_review.json'] = new_doc_sha
                rep_out['artifact_manifest_sha256'] = digest(arch_out)
                return rep_out, arch_out, new_doc_b

            rep_base, arch_base, doc_b = _rebind_oracle(rep_base, arch_base, doc_b)
            pass_dir = root / 'arch_rel'
            _write_archive(pass_dir, 'W_bgr', 'vref.dat', ev_b, doc_b, arch_base)
            rep_rel = {**rep_base, 'freeze_verified': True, 'verification_release': rel_tip, 'repository_id': 77}
            oid = item['obligation_id']
            with patch.dict(os.environ, {'PRISM_AMENDMENTS_FOLDER': str(amd_dir)}), \
                    patch.object(vr, 'remote_head', return_value=rel_tip), \
                    patch.object(vr, 'check_toolchain', return_value=None):
                released = reacquire_and_evaluate_obligations(
                    pass_dir, report=rep_rel, chip_root=chip,
                    hg1_manifest=hg1_manifest,
                    amendments_folder=amd_dir,
                    expected_signer_fingerprint=fp,
                    prior_statuses={oid: 'hold'},
                    new_finding_ids=[],
                )
                self.assertTrue(released['freeze_verified'])
                self.assertEqual(released['released_hold_ids'], [oid])
                self.assertTrue(released['all_next_closed'])

                # New archive releases a prior finding-backed hold deterministically (PR23-1).
                new_dir = root / 'arch_rel_new'
                _, rep_new_b, _, arch_new, _, ev_new, doc_new = _build_bundle(
                    dist_plan, values={'0': 11430, '1': 11420, '2': 11410, '3': 11415}, frozen_commit=frozen_sha,
                )
                rep_new_b, arch_new, doc_new = _rebind_oracle(rep_new_b, arch_new, doc_new)
                _write_archive(new_dir, 'W_bgr', 'vref.dat', ev_new, doc_new, arch_new)
                rep_new = {**rep_new_b, 'freeze_verified': True, 'verification_release': rel_tip, 'repository_id': 77}
                rel_new = reacquire_and_evaluate_obligations(
                    new_dir, report=rep_new, chip_root=chip,
                    hg1_manifest=hg1_manifest,
                    amendments_folder=amd_dir,
                    expected_signer_fingerprint=fp,
                    prior_statuses={oid: 'hold'},
                    prior_unresolved_finding_ids=[oid],
                    prior_archive_manifest_sha256=released['archive_manifest_sha256'],
                )
                self.assertEqual(rel_new['released_hold_ids'], [oid])
                self.assertEqual(rel_new['unresolved_finding_ids'], [])

                # Single-fault mutation 1: verification_release head mismatch.
                with self.assertRaisesRegex(ValueError, 'verification_release disagrees'):
                    reacquire_and_evaluate_obligations(
                        pass_dir, report={**rep_rel, 'verification_release': '0' * 40}, chip_root=chip,
                        hg1_manifest=hg1_manifest, amendments_folder=amd_dir, expected_signer_fingerprint=fp,
                    )
                # Single-fault mutation 2: hg1_manifest g1_measurement mismatch.
                with self.assertRaisesRegex(ValueError, 'initial qualification differs'):
                    reacquire_and_evaluate_obligations(
                        pass_dir, report=rep_rel, chip_root=chip,
                        hg1_manifest={**hg1_manifest, 'g1_measurement': {**g1_meas, 'observed_controls': []}},
                        amendments_folder=amd_dir, expected_signer_fingerprint=fp,
                    )
                # Single-fault mutation 3: missing freeze_verified on distributed design_contract.
                rep_no_fv = {k: v for k, v in rep_rel.items() if k != 'freeze_verified'}
                with self.assertRaisesRegex(ValueError, 'requires freeze_verified=True'):
                    reacquire_and_evaluate_obligations(
                        pass_dir, report=rep_no_fv, chip_root=chip,
                        hg1_manifest=hg1_manifest, amendments_folder=amd_dir, expected_signer_fingerprint=fp,
                    )
                rep_no_fv_rel = {k: v for k, v in rep_rel.items() if k not in ('freeze_verified', 'verification_release')}
                with self.assertRaisesRegex(ValueError, 'explicit freeze_verified'):
                    reacquire_and_evaluate_obligations(
                        pass_dir, report=rep_no_fv_rel, chip_root=chip,
                        hg1_manifest=hg1_manifest, amendments_folder=amd_dir, expected_signer_fingerprint=fp,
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
        doc_raw = canonical(doc)
        arch_ok = {
            'schema': ARTIFACT_MANIFEST_SCHEMA,
            'frozen_commit': 'a' * 40,
            'candidate_commit': 'b' * 40,
            'plan_sha256': digest(plan),
            'oracle_tree_sha256': 'd' * 64,
            'nodes': {'W_bgr': {
                'total_bytes': 9 + len(doc_raw),
                'files': {
                    'vref.dat': {'sha256': ev_sha, 'bytes': 9, 'relpath': 'W_bgr/vref.dat'},
                    'prism_review.json': {'sha256': sha256(doc_raw).hexdigest(), 'bytes': len(doc_raw), 'relpath': 'W_bgr/prism_review.json'},
                },
            }},
        }
        layer0 = {
            'parent_hg1': {'manifest_sha256': '', 'plan_sha256': digest(plan)},
            'worktree_ref': 'b' * 40,
            'oracle_amendments': [],
            'artifact_manifest_sha256': digest(arch_ok),
            'review_evidence': {
                'frozen_commit': 'a' * 40,
                'design_contract': dc,
                'documents': {'W_bgr': doc},
                'archive': arch_ok,
                'obligation_results': {'contract:OBL_VREF': 'closed', 'contract:OBL_LVS': 'closed'},
            },
        }
        vb = summarize_verification_boundary(plan, layer0=layer0)
        self.assertEqual(vb['schema'], VERIFICATION_BOUNDARY_SCHEMA)
        self.assertFalse(_has_float(vb))
        self.assertEqual(vb['counts']['contract_bound_numeric_total'], 1)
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
        self.assertEqual(mech['margin_kind'], 'scaled_physical')
        self.assertEqual(mech['worst_margin_scaled'], 12)
        self.assertEqual(type(mech['worst_margin_scaled']), int)
        self.assertEqual(vb['unassessed_or_excluded']['per_corner_interior_gaps'][0]['slice'], {'corner': 'ss'})

        # Empty dict for non-contract plans.
        self.assertEqual(summarize_verification_boundary({'epoch': 1}), {})

        # PR23-7 & PR23-9: Pending/stale/foreign-header obligations never enter mechanically_verified_obligations
        # or report valid measured counts/margins.
        stale_vb = summarize_verification_boundary(
            plan,
            layer0=layer0,
            obligation_results={'contract:OBL_VREF': 'stale', 'contract:OBL_LVS': 'closed'},
        )
        self.assertEqual(stale_vb['counts']['mechanically_verified_total'], 0)
        self.assertEqual(stale_vb['counts']['mechanically_open_or_pending'], 1)
        pending_entry = stale_vb['unassessed_or_excluded']['pending_or_unverified_numeric_obligations'][0]
        self.assertEqual(pending_entry['valid_measured_condition_count'], 0)
        self.assertNotIn('worst_margin_scaled', pending_entry)

        foreign_l0 = deepcopy(layer0)
        foreign_l0['review_evidence']['documents']['W_bgr']['candidate_commit'] = 'f' * 40
        foreign_vb = summarize_verification_boundary(
            plan, layer0=foreign_l0, obligation_results={'contract:OBL_VREF': 'pending', 'contract:OBL_LVS': 'closed'},
        )
        self.assertEqual(foreign_vb['counts']['mechanically_verified_total'], 0)
        self.assertEqual(
            foreign_vb['unassessed_or_excluded']['pending_or_unverified_numeric_obligations'][0]['valid_measured_condition_count'],
            0,
        )

        # PR23-8(4): Archive sha mismatch and wrong observed_window yield 0 valid measured conditions.
        bad_arch_l0 = deepcopy(layer0)
        bad_arch_l0['review_evidence']['archive']['nodes']['W_bgr']['files']['vref.dat']['sha256'] = '0' * 64
        bad_arch_l0['artifact_manifest_sha256'] = digest(bad_arch_l0['review_evidence']['archive'])
        self.assertEqual(
            summarize_verification_boundary(plan, layer0=bad_arch_l0)['mechanically_verified_obligations'][0]['valid_measured_condition_count'],
            0,
        )
        bad_win_l0 = deepcopy(layer0)
        bad_win_l0['review_evidence']['documents']['W_bgr']['requirements']['R_VREF']['0']['observed_window'] = {
            'window_kind': 'interval', 'start_scaled': 0, 'end_scaled': 1, 'scale': 1000, 'unit': 'us',
        }
        self.assertEqual(
            summarize_verification_boundary(plan, layer0=bad_win_l0)['mechanically_verified_obligations'][0]['valid_measured_condition_count'],
            3,
        )
        # PR23-8(4): condition-values/v1 vector_sha mismatch yields 0 valid measured conditions.
        cv_plan = deepcopy(plan)
        cv_rule = cv_plan['design_contract']['requirements']['R_VREF']
        cv_rule['evidence'] = 'vref.values.json'
        cv_rule['evidence_format'] = 'condition-values/v1'
        cv_doc = deepcopy(doc)
        for cid in cv_rule['conditions']:
            cv_doc['requirements']['R_VREF'][cid]['file'] = 'vref.values.json'
            cv_doc['requirements']['R_VREF'][cid]['contract_sha256'] = digest(cv_rule)
        cv_doc['plan_sha256'] = digest(cv_plan)
        cv_doc_raw = canonical(cv_doc)
        cv_arch = deepcopy(arch_ok)
        cv_arch['plan_sha256'] = digest(cv_plan)
        cv_arch['nodes']['W_bgr']['files'] = {
            'vref.values.json': {'sha256': ev_sha, 'bytes': 9, 'relpath': 'W_bgr/vref.values.json'},
            'prism_review.json': {'sha256': sha256(cv_doc_raw).hexdigest(), 'bytes': len(cv_doc_raw), 'relpath': 'W_bgr/prism_review.json'},
        }
        cv_l0 = {
            'parent_hg1': {'manifest_sha256': '', 'plan_sha256': digest(cv_plan)},
            'worktree_ref': 'b' * 40,
            'oracle_amendments': [],
            'artifact_manifest_sha256': digest(cv_arch),
            'review_evidence': {
                'frozen_commit': 'a' * 40,
                'design_contract': cv_plan['design_contract'],
                'documents': {'W_bgr': cv_doc},
                'archive': cv_arch,
                'obligation_results': {'contract:OBL_VREF': 'closed', 'contract:OBL_LVS': 'closed'},
            },
        }
        self.assertEqual(
            summarize_verification_boundary(cv_plan, layer0=cv_l0)['mechanically_verified_obligations'][0]['valid_measured_condition_count'],
            0,
        )

        # PR23-11: MC requirement reports worst_violation_margin + margin_kind='mc_violation_count'.
        mc_plan = deepcopy(plan)
        mc_rule = mc_plan['design_contract']['requirements']['R_VREF']
        mc_rule['mode'] = 'mc'
        mc_rule['mc'] = {
            'model': 'm1', 'variation': 'mismatch', 'outliers': 'keep',
            'statistic': 'violations', 'invalid': 'reject',
            'first_seed': 1, 'samples': 2, 'max_violations': 1,
        }
        mc_doc = deepcopy(doc)
        for cid in mc_rule['conditions']:
            r_mc = mc_doc['requirements']['R_VREF'][cid]
            r_mc.pop('value', None)
            r_mc['contract_sha256'] = digest(mc_rule)
            r_mc['samples'] = [{'seed': 1, 'valid': True, 'value': 11450}, {'seed': 2, 'valid': True, 'value': 11390 if cid == '3' else 11450}]
        mc_doc_raw = canonical(mc_doc)
        mc_arch = deepcopy(arch_ok)
        mc_arch['plan_sha256'] = digest(mc_plan)
        mc_arch['nodes']['W_bgr']['files']['prism_review.json'] = {
            'sha256': sha256(mc_doc_raw).hexdigest(), 'bytes': len(mc_doc_raw), 'relpath': 'W_bgr/prism_review.json',
        }
        mc_arch['nodes']['W_bgr']['total_bytes'] = 9 + len(mc_doc_raw)
        mc_doc['plan_sha256'] = digest(mc_plan)
        mc_doc_raw = canonical(mc_doc)
        mc_arch['nodes']['W_bgr']['files']['prism_review.json'] = {
            'sha256': sha256(mc_doc_raw).hexdigest(), 'bytes': len(mc_doc_raw), 'relpath': 'W_bgr/prism_review.json',
        }
        mc_arch['nodes']['W_bgr']['total_bytes'] = 9 + len(mc_doc_raw)
        mc_l0 = {
            'parent_hg1': {'manifest_sha256': '', 'plan_sha256': digest(mc_plan)},
            'worktree_ref': 'b' * 40,
            'oracle_amendments': [],
            'artifact_manifest_sha256': digest(mc_arch),
            'review_evidence': {
                'frozen_commit': 'a' * 40,
                'design_contract': mc_plan['design_contract'],
                'documents': {'W_bgr': mc_doc},
                'archive': mc_arch,
                'obligation_results': {'contract:OBL_VREF': 'closed', 'contract:OBL_LVS': 'closed'},
            },
        }
        mc_entry = summarize_verification_boundary(mc_plan, layer0=mc_l0)['mechanically_verified_obligations'][0]
        self.assertEqual(mc_entry['margin_kind'], 'mc_violation_count')
        self.assertEqual(mc_entry['worst_violation_margin'], 0)
        self.assertNotIn('worst_margin_scaled', mc_entry)

        # P2-2 & PR23-12: Malformed float values AND non-list exclusions never crash summarize_verification_boundary.
        float_vb = summarize_verification_boundary({
            'design_contract': {'requirements': {
                'R1': {'exclusions': [{'point': {'temp': 85.0}}]},
                'R2': {'exclusions': 123},
            }},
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

        # Human HG1 & HG2 review sheets render the verification boundary section in both ja and en
        # (PR23-10: HG2 explicitly labels obligation status badges).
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
                    if not is_hg1:
                        self.assertIn('OBL_VREF (CLOSED)', rendered)
                fail_ev = deepcopy(layer0['review_evidence'])
                fail_ev['obligation_results']['contract:OBL_VREF'] = 'failed'
                rendered_fail = '\n'.join(_contract_tables(fail_ev, False, {**layer0, 'review_evidence': fail_ev}, {}))
                self.assertIn('OBL_VREF (FAILED)', rendered_fail)

        # PR23-13: 42-requirement contract verification_boundary compaction stays well under 6,000 bytes.
        big_plan = deepcopy(plan)
        base_r = deepcopy(big_plan['design_contract']['requirements']['R_VREF'])
        base_q = deepcopy(big_plan['design_contract']['qualification']['R_VREF'])
        big_plan['design_contract']['requirements'] = {}
        big_plan['design_contract']['qualification'] = {}
        big_plan['design_contract']['obligations'] = []
        big_obl_res: dict[str, str] = {}
        for i in range(42):
            rid_i = f'R_{i:02d}'
            oid_i = f'OBL_{i:02d}'
            r_copy = deepcopy(base_r)
            r_copy['evidence'] = f'ev_{i:02d}.dat'
            big_plan['design_contract']['requirements'][rid_i] = r_copy
            big_plan['design_contract']['qualification'][rid_i] = deepcopy(base_q)
            big_plan['design_contract']['obligations'].append({
                'id': oid_i, 'node': 'W_bgr', 'check': 'vref_min', 'requirement_id': rid_i,
                'summary': f'obligation {i}', 'source': 'spec', 'owner': 'o', 'evidence': f'ev_{i:02d}.dat',
                'criterion': 'min', 'scope': 'all',
            })
            big_obl_res[f'contract:{oid_i}'] = 'closed'
        big_l0 = {
            'parent_hg1': {'manifest_sha256': '', 'plan_sha256': digest(big_plan)},
            'worktree_ref': 'b' * 40,
            'oracle_amendments': [],
            'review_evidence': {
                'design_contract': big_plan['design_contract'],
                'documents': {},
                'obligation_results': big_obl_res,
            },
        }
        big_manifest = {'schema': 'prism.hg1-manifest/v1', 'commit_sha': 'a' * 40, 'plan_sha256': digest(big_plan), 'hg2_closure_items': []}
        big_l0['parent_hg1']['manifest_sha256'] = digest(big_manifest)
        big_files = {
            'governance/plan.json': canonical(big_plan),
            'governance/contract.json': canonical({'schema': 'prism.contract/v1'}),
            'verify/run_work.py': b'print("ok")\n',
        }
        big_facts = chip_audit._facts(big_l0, big_files, big_files, big_manifest)
        big_compacted = chip_audit.compact_facts(big_facts)
        self.assertEqual(big_compacted['verification_boundary']['counts']['mechanically_verified_total'], 42)
        vb_bytes = len(canonical(big_compacted['verification_boundary']))
        self.assertLess(vb_bytes, 6000, f'expected compacted 42-req verification_boundary < 6000 B, got {vb_bytes}')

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
