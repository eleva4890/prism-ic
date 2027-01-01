"""Comprehensive generic-chip Epoch 1 -> 2 transition suite covering E2-01 through E2-30."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from prism_core import hg1
from prism_core.canonical import canonical, digest
from prism_core.chip_epoch import (
    EPOCH_HANDOFF_SCHEMA,
    EPOCH_LINEAGE_SCHEMA,
    chip_epoch_transition_admissible,
    chip_epoch_work_admissible,
    extract_chip_pivot_witnesses,
    summarize_cross_epoch_contract_diff,
    validate_epoch_lineage,
)
from prism_core.hg2_dossier import APPROVAL_AUTHORITY, MANIFEST_SCHEMA, evaluate_human_decision
from prism_core.plan import chip_epoch_hold, require_chip_release_epoch
from prism_runtime import approval, epoch_transition, personal, verification_release
from prism_runtime.documents import load_json
from prism_runtime.hg2_chip import CHIP_HG2_BALLOT_SCHEMA, CHIP_HG2_RECORD_SCHEMA, _sign_trustful_hg2
from prism_runtime.oracle_amendment_runner import _pub_fingerprint, _sign_bytes
from prism_runtime.oracle_receipts import load_receipt_bundle, write_receipt_bundle
from prism_runtime.pre_hg1_cache_keys import _compute_work_control_cache_key
from prism_runtime.pre_hg1_controls import _cached_control, _write_work_cache


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ['git', '-C', str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            'GIT_AUTHOR_NAME': 'Test',
            'GIT_AUTHOR_EMAIL': 'test@example.invalid',
            'GIT_COMMITTER_NAME': 'Test',
            'GIT_COMMITTER_EMAIL': 'test@example.invalid',
        },
    )
    return proc.stdout.strip()


def _commit_files(repo: Path, files: dict[str, bytes], msg: str) -> str:
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    _git(repo, 'add', '-A')
    _git(repo, 'commit', '-m', msg)
    return _git(repo, 'rev-parse', 'HEAD')


def _make_manifest(
    *,
    all_can_tapeout: bool = False,
    hg1_freeze_intact: bool = True,
    must_checks: list[dict] | None = None,
    hard_blockers: list[str] | None = None,
    nodes: list[dict] | None = None,
    review_evidence: dict | None = None,
    artifact_manifest_sha256: str | None = None,
    escalation_state: str = 'BLOCKED_LAYER0',
) -> dict:
    l0 = {
        'all_can_tapeout': all_can_tapeout,
        'hg1_freeze_intact': hg1_freeze_intact,
        'official_ci_run_id': 'run-1',
        'hard_blockers': list(hard_blockers or []),
        'nodes': list(nodes or [{
            'id': 'W_core', 'node_type': 'work',
            'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'FAIL',
            'can_tapeout': all_can_tapeout,
        }]),
        'must_checks': list(must_checks or []),
        'budget_accounting': {'attempts_used': 1, 'max_attempts': 4, 'usage_verified': True},
        'visuals': [],
    }
    if review_evidence is not None:
        l0['review_evidence'] = review_evidence
    if artifact_manifest_sha256 is not None:
        l0['artifact_manifest_sha256'] = artifact_manifest_sha256
    return {
        'schema': MANIFEST_SCHEMA,
        'gate': 'HG2',
        'approval_authority': APPROVAL_AUTHORITY,
        'layer0_ci': l0,
        'layer1_reviewer': {'verdict': 'BLOCK', 'p0_ids': [], 'unwaived_p1_ids': []},
        'required_waiver_ids': [],
        'escalation_state': escalation_state,
    }


def _base_plan(epoch: int = 1, *, signer_sha: str | None = None, obligations: list[dict] | None = None, lineage: dict | None = None) -> dict:
    dc: dict = {
        'schema': 'prism.design-contract/v1',
        'requirements': {
            'R_freq': {
                'requirement_id': 'R_freq', 'node': 'W_core', 'check': 'freq_ok', 'metric': 'freq_mhz',
                'owner': 'lead', 'stimulus': 'clk', 'window': 'steady', 'calculation': 'fft',
                'rounding': 'floor', 'invalid_policy': 'fail', 'evidence': 'cond.json',
                'direction': 'min', 'limit_scaled': 500, 'scale': 1, 'unit': 'MHz',
                'mode': 'deterministic',
                'domain': {'temp': [27]},
                'conditions': {'tt': {'temp': 27}},
                'idealizations': [],
            },
        },
        'qualification': {},
        'qualification_cmd': 'verify/run_l1.py',
        'inspection': {'node': 'W_core', 'schematic': 'top.sch', 'gds': 'top.gds'},
        'obligations': list(obligations or []),
        'model_interpretations': [],
        'probes': [],
        'distribution': {
            'repository_id': 777,
            'signer_sha256': signer_sha or ('a' * 64),
            'ledger_path_sha256': 'b' * 64,
        },
    }
    plan: dict = {
        'schema': 'prism.development-plan/v1',
        'epoch': epoch,
        'dag': {'work_nodes': ['W_core'], 'integration_nodes': []},
        'atomic_gates': {
            'W_core': {
                'oracle_cmd': 'verify/run_work.py',
                'recipe': 'generic',
                'testbench': 'tb.spice',
                'corners': ['tt'],
                'required_checks': ['freq_ok'],
                'budget_axes': ['area_um2'],
            },
        },
        'subagent_tasks': {
            'W_core': {
                'write_scope': ['workspace/cells/W_core/core.spice'],
                'architect': 'm-arch', 'builder': 'm-bld', 'reviewer': 'm-rev', 'escalation': 'human',
                'max_attempts': 4,
            },
        },
        'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
        'design_contract': dc,
    }
    if lineage is not None:
        plan['epoch_lineage'] = lineage
    return plan


def _make_handoff(
    *,
    prior_frozen_commit: str,
    prior_plan: dict,
    prior_contract: dict,
    ballot_sha: str,
    manifest_sha: str,
    formal_obligations: list[dict] | None = None,
    accepted_waivers: list[str] | None = None,
    major_objections: list[dict] | None = None,
    ai_advisories: list[dict] | None = None,
) -> dict:
    return {
        'schema': EPOCH_HANDOFF_SCHEMA,
        'repository_id': 777,
        'from_epoch': 1,
        'to_epoch': 2,
        'transition_decision': 'ECO_ROLLBACK_TO_HG1',
        'source_ballot_sha256': ballot_sha,
        'source_manifest_sha256': manifest_sha,
        'prior_frozen_commit': prior_frozen_commit,
        'prior_plan_sha256': digest(prior_plan),
        'prior_contract_sha256': digest(prior_contract),
        'prior_requirements_digest': digest(prior_plan['design_contract']['requirements']),
        'prior_pdk': prior_contract.get('pdk'),
        'formal_obligations': list(formal_obligations or []),
        'accepted_waivers': list(accepted_waivers or []),
        'major_objections': list(major_objections or []),
        'prior_owner_assumptions': [],
        'ai_advisories': list(ai_advisories or []),
        'prior_measurements_reference_only': True,
        'can_release': False,
        'can_tapeout': False,
    }


def _gen_ed25519(folder: Path, name: str) -> tuple[Path, str]:
    key = folder / name
    subprocess.run(
        ['/usr/bin/ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(key)],
        check=True,
        capture_output=True,
    )
    pub = ' '.join(key.with_suffix('.pub').read_text(encoding='ascii').split()[:2])
    return key, pub


class ChipEpoch2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix='prism-e2-test-')
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / 'home'
        self.home.mkdir(mode=0o700)
        self.repo = self.tmp / 'chip'
        self.repo.mkdir()
        _git(self.repo, 'init', '-b', 'main')
        self.repo_id = 777
        _git(self.repo, 'remote', 'add', 'origin', 'local/test-chip')

        # Isolated trustful signer store under fake HOME
        self._env_patch = patch.dict(os.environ, {'HOME': str(self.home), 'PRISM_CACHE_HMAC_KEY': 'k' * 40})
        self._env_patch.start()
        self.owner_dir = self.home / '.local/state/prism/personal-v1' / str(self.repo_id)
        self.owner_dir.mkdir(parents=True, mode=0o700)
        _key, pub = _gen_ed25519(self.owner_dir, 'signer')
        self.owner = {
            'schema': personal.TRUSTFUL,
            'repo': 'local/test-chip',
            'repo_id': self.repo_id,
            'approver': 'alice',
            'public_key': pub,
            'fingerprint': personal._fingerprint(pub),
        }
        personal.store(self.owner_dir / 'owner.json', self.owner)

        # Distribution signer key in external amendments folder
        self.amd_dir = self.tmp / 'amendments'
        self.amd_dir.mkdir(mode=0o700)
        self.dist_key, self.dist_pub = _gen_ed25519(self.amd_dir, 'oracle-amendment-signer')
        self.dist_fp = _pub_fingerprint(self.dist_pub)

        self.prior_contract = {'schema': 'prism.contract/v1', 'pdk': {'id': 'generic-a', 'rev': '1'}}
        self.prior_plan = _base_plan(
            1,
            signer_sha=self.dist_fp,
            obligations=[{'id': 'OB_PLL', 'node': 'W_core', 'check': 'freq_ok', 'summary': 'check high-temp lock'}],
        )
        self.e1_files = {
            'governance/contract.json': canonical(self.prior_contract),
            'governance/plan.json': canonical(self.prior_plan),
            'governance/toolchain.json': canonical({'pdk': {'id': 'generic-a'}}),
            'verify/run_l1.py': b'print("l1")\n',
            'verify/run_work.py': b'print("work")\n',
            'workspace/cells/W_core/core.spice': b'* epoch1 netlist\n',
        }
        self.e1_commit = _commit_files(self.repo, self.e1_files, 'epoch 1 frozen baseline')

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._tmp.cleanup()

    def _seed_epoch1_approval_freeze_and_hg2(self, *, decision_name: str = 'ECO_ROLLBACK_TO_HG1', effect: str = 'NextEpoch') -> dict:
        """Seed authentic signed Epoch 1 Approve, Freeze, exported attestation, and signed HG2 ballot."""
        now = int(time.time())
        hg1_manifest = {
            'schema': 'prism.hg1-manifest/v1',
            'epoch': 1,
            'commit_sha': self.e1_commit,
            'hg2_closure_items': [{'obligation_id': 'contract:OB_PLL', 'node': 'W_core', 'check': 'freq_ok', 'summary': 'check high-temp lock'}],
            'review_dissent': [{'id': 'D-1', 'state': 'unresolved', 'summary': 'Check thermal drift'}],
            'unconfirmed_items': [{'summary': 'Optional AI note: consider guard ring'}],
            'owner_assumptions': [],
        }
        subject = {
            'schema': 'prism.personal-hg1-subject/v1',
            'domain': 'undine',
            'ci': {
                'schema': 'prism.ci-subject/v1', 'domain': 'undine',
                'repository': self.owner['repo'], 'repository_id': self.repo_id,
                'pr': 1, 'base_sha': self.e1_commit, 'head_sha': self.e1_commit, 'merge_sha': self.e1_commit,
                'engine_sha': self.e1_commit, 'ci_sha': self.e1_commit,
                'run_id': 1, 'attempt': 1, 'gate': 'prism.v1-hg1/v1', 'node': 'hg1_skeleton',
                'result_sha256': '1' * 64,
            },
            'hg1': {
                'gate_type': 'hg1_skeleton', 'epoch': 1,
                'contract_sha256': digest(self.prior_contract),
                'plan_sha256': digest(self.prior_plan),
                'ralplan_sha256': '2' * 64,
                'hg1_manifest_sha256': digest(hg1_manifest),
            },
            'fingerprint': self.owner['fingerprint'],
            'pi_run_id': '00000000-0000-0000-0000-000000000001',
            'approver': self.owner['approver'],
            'verdict': 'PASS',
            'work': ['W_core'],
            'watchlist': [],
        }
        vote = {
            'schema': 'prism.personal-hg1/v1',
            'issued_at': now,
            'approver': self.owner['approver'],
            'subject': subject,
            'subject_sha256': digest(subject),
            'sequence': 1,
            'previous': None,
            'decision': 'Approve',
            'checkpoint_run_id': '00000000-0000-0000-0000-000000000002',
        }
        proof = {'journal_sha256': digest(hg1_manifest), 'vote': vote}
        binding = {
            'schema': hg1.BINDINGS[personal.TRUSTFUL],
            'owner_sha256': digest(self.owner),
            'nonce': '3' * 64,
            'checkpoint_sha256': digest(proof),
            'brief_sha256': digest(hg1_manifest),
            'display_sha256': '4' * 64,
        }
        from prism_core.attestation import signature_challenge
        chal = signature_challenge(self.owner, vote, binding)
        sig = subprocess.run(
            ['/usr/bin/ssh-keygen', '-q', '-Y', 'sign', '-f', 'signer', '-n', personal.TRUSTFUL_NAMESPACE],
            cwd=self.owner_dir, env=personal.KEY_ENV, input=chal, capture_output=True, check=True,
        ).stdout.decode('ascii')
        event_row = {'response': {'signed': vote, 'binding': binding, 'signature': sig}, 'recorded_at': now, 'checkpoint': proof}
        personal.store(self.owner_dir / 'event-00000001.json', event_row)

        freeze_anchor = {
            'schema': 'prism.personal-freeze/v1', 'epoch': 1, 'repository_id': self.repo_id,
            'subject_sha256': digest(subject), 'decision_sha256': digest(event_row),
            'merged_sha': self.e1_commit, 'contract_sha256': digest(self.prior_contract),
            'work': ['W_core'], 'watchlist': [],
            'ralplan_sha256': '2' * 64, 'hg1_manifest_sha256': digest(hg1_manifest),
        }
        personal.store(self.owner_dir / 'freeze-00000001.json', freeze_anchor)

        layer0 = {
            'all_can_tapeout': False,
            'hard_blockers': [],
            'review_evidence': {'obligation_results': {'contract:OB_PLL': 'closed'}},
            'stage_waiver_ids': ['WAIVER-E1-STAGE'],
        }
        audit = {
            'findings': [
                {'id': 'F-1', 'severity': 'P1', 'node': 'W_core', 'category': 'margin', 'summary': 'Tight freq margin', 'evidence_ref': 'e1'},
                {'id': 'F-2', 'severity': 'P2', 'node': 'W_core', 'category': 'style', 'summary': 'AI optional cleanup', 'evidence_ref': 'e2'},
            ],
        }
        hg2_subj = {
            'repository_id': self.repo_id,
            'hg1_merged_sha': self.e1_commit,
            'hg1_freeze_sha256': digest(freeze_anchor),
            'hg2_manifest_sha256': '5' * 64,
            'layer0_sha256': digest(layer0),
            'audit_sha256': digest(audit),
        }
        ballot = {
            'schema': CHIP_HG2_BALLOT_SCHEMA,
            'sequence': 1,
            'previous': None,
            'issued_at': now,
            'decision': decision_name,
            'lean_choice': 'EarlyPivot' if decision_name == 'ECO_ROLLBACK_TO_HG1' else 'NextEpoch',
            'effect': effect,
            'accepted_waiver_ids': ['WAIVER-E1-OLD'],
            'override_recorded': False,
            'override_sha256': None,
            'subject_sha256': digest(hg2_subj),
            'subject': hg2_subj,
        }
        from prism_core.hg2_dossier import chip_hg2_challenge_sha256
        hg2_chal = chip_hg2_challenge_sha256(self.owner, ballot).encode('ascii')
        hg2_proof = _sign_trustful_hg2(self.repo, self.owner, hg2_chal)
        hg2_rec = {
            'schema': CHIP_HG2_RECORD_SCHEMA,
            'auth_mode': 'trustful',
            'recorded_at': now,
            'ballot': ballot,
            'proof': hg2_proof,
        }
        personal.store(self.owner_dir / 'hg2-decision-00000001.json', hg2_rec)

        ext = self.tmp / 'ext'
        ext.mkdir(exist_ok=True)
        for name, obj in (('hg1_manifest.json', hg1_manifest), ('layer0.json', layer0), ('audit.json', audit)):
            (ext / name).write_bytes(canonical(obj))
        return {
            'ext': ext,
            'hg1_manifest': hg1_manifest,
            'layer0': layer0,
            'audit': audit,
            'ballot': ballot,
            'freeze_anchor': freeze_anchor,
            'event_row': event_row,
        }

    def _create_protected_release_branch(self, branch_name: str, epoch: int, frozen_commit: str, plan: dict) -> str:
        rel_dir = self.tmp / f'rel-{epoch}'
        if rel_dir.exists():
            import shutil
            shutil.rmtree(rel_dir)
        rel_dir.mkdir()
        v_files = {
            'governance/plan.json': canonical(plan),
            'verify/run_l1.py': b'print("l1")\n',
            'verify/run_work.py': b'print("work")\n',
        }
        from prism_runtime.oracle_tree import oracle_tree_digest
        row = {
            'qualified': True,
            'toolchain_sha256': '9' * 64,
            'schema': 'prism.verification-release/v1',
            'repository_id': self.repo_id,
            'epoch': epoch,
            'frozen_commit': frozen_commit,
            'generation': 0,
            'previous': None,
            'plan_sha256': digest(plan),
            'hg1_manifest_sha256': '8' * 64,
            'oracle_tree_sha256': oracle_tree_digest(v_files),
            'qualification_sha256': '7' * 64,
            'amendments': [],
        }
        sig = _sign_bytes(self.dist_key, canonical(row))
        _git(self.repo, 'checkout', '--orphan', branch_name)
        _git(self.repo, 'rm', '-rf', '.')
        for k, v in v_files.items():
            p = self.repo / k
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(v)
        (self.repo / 'verification.json').write_bytes(canonical({'record': row, 'public_key': self.dist_pub, 'signature': sig}))
        _git(self.repo, 'add', '-A')
        _git(self.repo, 'commit', '-m', f'verification release epoch {epoch}')
        tip = _git(self.repo, 'rev-parse', 'HEAD')
        _git(self.repo, 'checkout', 'main')
        return tip

    # E2-01: Changing only plan.json epoch to 2 without lineage must fail formal freeze.
    def test_e2_01_epoch_number_only_rejected(self) -> None:
        hold = chip_epoch_hold(2, _base_plan(2))
        self.assertIsNotNone(hold)
        self.assertEqual(hold['code'], 'PND-MACRO-EPOCH')
        with self.assertRaisesRegex(ValueError, 'PND-MACRO-EPOCH'):
            require_chip_release_epoch(2, _base_plan(2))

    # E2-02: Missing parent HG2 decision blocks transition and handoff check.
    def test_e2_02_missing_parent_hg2_denied(self) -> None:
        ext = self.tmp / 'ext_empty'
        ext.mkdir()
        for n in ('hg1_manifest.json', 'layer0.json', 'audit.json'):
            (ext / n).write_bytes(canonical({}))
        with self.assertRaisesRegex(ValueError, 'no signed Epoch 1 HG2 decision'):
            epoch_transition.run_epoch_transition(
                self.repo, self.repo_id,
                hg1_manifest_path=ext / 'hg1_manifest.json',
                layer0_path=ext / 'layer0.json',
                audit_path=ext / 'audit.json',
            )
        plan2 = _base_plan(2, lineage={
            'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'parent_hg2_ballot_sha256': '1' * 64, 'parent_hg2_manifest_sha256': '2' * 64,
            'prior_frozen_commit': self.e1_commit, 'prior_plan_sha256': digest(self.prior_plan),
            'prior_contract_sha256': digest(self.prior_contract), 'obligation_dispositions': [],
        })
        res = validate_epoch_lineage(plan2, handoff=None)
        self.assertFalse(res['ok'])
        self.assertEqual(res['pending_checks'][0]['code'], 'PND-EPOCH-HANDOFF')

    # E2-03: Old Epoch 1 HG1 approval/Freeze cannot authorize Epoch 2 Work after transition.
    def test_e2_03_old_hg1_signature_reused_rejected(self) -> None:
        seeded = self._seed_epoch1_approval_freeze_and_hg2()
        res = epoch_transition.run_epoch_transition(
            self.repo, self.repo_id,
            hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
            layer0_path=seeded['ext'] / 'layer0.json',
            audit_path=seeded['ext'] / 'audit.json',
            handoff_out=seeded['ext'] / 'handoff.json',
        )
        self.assertEqual(res['ledger_phase'], 'clear')
        with self.assertRaisesRegex(ValueError, 'no active Personal HG1 approval'):
            approval.verify_oracle_freeze(self.repo, self.repo_id, self.e1_commit, work_id='W_core')
        # Original Epoch 1 Freeze record is preserved untouched.
        self.assertTrue((self.owner_dir / 'freeze-00000001.json').is_file())

    # E2-04: Old HG2 decision cannot be reused as Epoch 2 approval (bound strictly to Epoch 1 freeze).
    def test_e2_04_old_hg2_cannot_approve_epoch2(self) -> None:
        seeded = self._seed_epoch1_approval_freeze_and_hg2()
        self.assertNotEqual(seeded['ballot']['subject']['hg1_merged_sha'], 'f' * 40)
        self.assertFalse(chip_epoch_work_admissible(2, 1, 2, True, True, True, True))

    # E2-05: Old Epoch 1 Work receipt bundle is ignored/rejected when running Epoch 2.
    def test_e2_05_old_work_receipt_rejected(self) -> None:
        bundle_path = self.tmp / 'receipts.json'
        bound1 = (self.e1_commit, self.repo_id, 1, digest(self.prior_contract), digest(self.prior_plan))
        write_receipt_bundle(
            self.repo, bundle_path, epoch=1, oracle_tree_sha256='a' * 64,
            active_receipts={'W_core': {'receipt': {'epoch': 1}, 'receipt_sha256': 'b' * 64}},
            active_integration_receipts={}, work_results={}, integration_results={}, bound=bound1,
        )
        bound2 = (self.e1_commit, self.repo_id, 2, digest(self.prior_contract), digest(self.prior_plan))
        rec, irec, _ = load_receipt_bundle(self.repo, bundle_path, bound=bound2, expected_epoch=2)
        self.assertEqual(rec, {})
        self.assertEqual(irec, {})

    # E2-06: Old waivers are never auto-inherited.
    def test_e2_06_old_waivers_not_inherited(self) -> None:
        seeded = self._seed_epoch1_approval_freeze_and_hg2()
        epoch_transition.run_epoch_transition(
            self.repo, self.repo_id,
            hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
            layer0_path=seeded['ext'] / 'layer0.json',
            audit_path=seeded['ext'] / 'audit.json',
            handoff_out=seeded['ext'] / 'handoff.json',
        )
        handoff = load_json(seeded['ext'] / 'handoff.json')
        self.assertIn('WAIVER-E1-OLD', handoff['accepted_waivers'])
        self.assertFalse(handoff['can_release'])
        lineage = {
            'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'parent_hg2_ballot_sha256': handoff['source_ballot_sha256'],
            'parent_hg2_manifest_sha256': handoff['source_manifest_sha256'],
            'prior_frozen_commit': self.e1_commit,
            'prior_plan_sha256': digest(self.prior_plan),
            'prior_contract_sha256': digest(self.prior_contract),
            'obligation_dispositions': [
                {'obligation_id': 'contract:OB_PLL', 'disposition': 'not_applicable', 'prior_status': 'closed', 'rationale': 'external clock'},
            ],
        }
        res = validate_epoch_lineage(_base_plan(2, lineage=lineage), handoff=handoff)
        self.assertEqual(res['prior_waivers_not_inherited'], ['WAIVER-E1-OLD', 'WAIVER-E1-STAGE'])
        self.assertTrue(any(a['code'] == 'ADV-EPOCH-WAIVERS-RESET' for a in res['advisories']))

    # E2-07: Dropping a formal Epoch 1 obligation silently is detected and held.
    def test_e2_07_dropped_formal_obligation_detected(self) -> None:
        handoff = _make_handoff(
            prior_frozen_commit=self.e1_commit, prior_plan=self.prior_plan, prior_contract=self.prior_contract,
            ballot_sha='1' * 64, manifest_sha='2' * 64,
            formal_obligations=[{'obligation_id': 'contract:OB_PLL', 'node': 'W_core', 'check': 'freq_ok', 'prior_status': 'unclosed'}],
        )
        plan2 = _base_plan(2, lineage={
            'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'parent_hg2_ballot_sha256': '1' * 64, 'parent_hg2_manifest_sha256': '2' * 64,
            'prior_frozen_commit': self.e1_commit, 'prior_plan_sha256': digest(self.prior_plan),
            'prior_contract_sha256': digest(self.prior_contract),
            'obligation_dispositions': [],
        })
        res = validate_epoch_lineage(plan2, handoff=handoff)
        self.assertFalse(res['ok'])
        self.assertTrue(any(p['code'] == 'PND-EPOCH-OBLIGATION' for p in res['pending_checks']))

    # E2-08: Relaxing a required specification across Epochs is surfaced clearly.
    def test_e2_08_relaxed_spec_surfaced(self) -> None:
        p2 = _base_plan(2, signer_sha=self.dist_fp)
        p2['design_contract']['requirements']['R_freq']['limit_scaled'] = 450
        cur_files = {**self.e1_files, 'governance/plan.json': canonical(p2)}
        diff = summarize_cross_epoch_contract_diff(self.e1_files, cur_files)
        self.assertTrue(diff['has_relaxations'])
        self.assertTrue(any('limit_scaled' in r['path'] and r['kind'] == 'relaxed' for r in diff['relaxations']))

    # E2-09: Referencing wrong/old Epoch verifier branch is rejected.
    def test_e2_09_old_verifier_branch_rejected(self) -> None:
        self.assertFalse(chip_epoch_work_admissible(2, 2, 1, True, True, True, True))
        self.assertEqual(verification_release.branch_for_epoch(2), 'prism/verification/epoch-2')
        self.assertNotEqual(verification_release.branch_for_epoch(1), verification_release.branch_for_epoch(2))

    # E2-10: Reusing old CI result across Epochs is rejected.
    def test_e2_10_old_ci_result_rejected(self) -> None:
        self.assertFalse(chip_epoch_work_admissible(2, 1, 1, True, True, True, True))

    # E2-11: Duplicate transition from a different or progressed HG2 ballot is refused.
    def test_e2_11_duplicate_transition_refused(self) -> None:
        seeded = self._seed_epoch1_approval_freeze_and_hg2()
        epoch_transition.run_epoch_transition(
            self.repo, self.repo_id,
            hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
            layer0_path=seeded['ext'] / 'layer0.json',
            audit_path=seeded['ext'] / 'audit.json',
        )
        # Simulate a second conflicting HG2 ballot while transition record already exists
        second_ballot = {**seeded['ballot'], 'sequence': 2, 'previous': digest(seeded['ballot']), 'issued_at': seeded['ballot']['issued_at'] + 1}
        from prism_core.hg2_dossier import chip_hg2_challenge_sha256
        proof2 = _sign_trustful_hg2(self.repo, self.owner, chip_hg2_challenge_sha256(self.owner, second_ballot).encode('ascii'))
        personal.store(self.owner_dir / 'hg2-decision-00000002.json', {
            'schema': CHIP_HG2_RECORD_SCHEMA, 'auth_mode': 'trustful',
            'recorded_at': second_ballot['issued_at'], 'ballot': second_ballot, 'proof': proof2,
        })
        with self.assertRaisesRegex(ValueError, 'duplicate or conflicting'):
            epoch_transition.run_epoch_transition(
                self.repo, self.repo_id,
                hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
                layer0_path=seeded['ext'] / 'layer0.json',
                audit_path=seeded['ext'] / 'audit.json',
            )
        self.assertFalse(chip_epoch_transition_admissible(1, 2, True, True, True, True))

    # E2-12 & E2-25 & E2-30: Crash immediately after transition record commit resumes without reviving Epoch 1, and repeated calls are idempotent.
    def test_e2_12_e2_25_e2_30_crash_resume_and_idempotency(self) -> None:
        seeded = self._seed_epoch1_approval_freeze_and_hg2()
        with patch.object(approval, 'invalidate_freeze_attestations', side_effect=RuntimeError('simulated crash')):
            with self.assertRaisesRegex(RuntimeError, 'simulated crash'):
                epoch_transition.run_epoch_transition(
                    self.repo, self.repo_id,
                    hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
                    layer0_path=seeded['ext'] / 'layer0.json',
                    audit_path=seeded['ext'] / 'audit.json',
                )
        # Epoch 1 is already retired despite crash before revocation-list step.
        self.assertEqual(personal.history(self.owner_dir, self.owner)[2], 'clear')
        with self.assertRaisesRegex(ValueError, 'no active Personal HG1 approval'):
            approval.verify_oracle_freeze(self.repo, self.repo_id, self.e1_commit)
        # Safe resume completes remaining steps cleanly.
        resumed = epoch_transition.run_epoch_transition(
            self.repo, self.repo_id,
            hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
            layer0_path=seeded['ext'] / 'layer0.json',
            audit_path=seeded['ext'] / 'audit.json',
            handoff_out=seeded['ext'] / 'handoff.json',
        )
        self.assertEqual(resumed['status'], 'epoch_transition_resumed')
        self.assertEqual(resumed['ledger_phase'], 'clear')
        # Re-running again is idempotent (E2-30).
        again = epoch_transition.run_epoch_transition(
            self.repo, self.repo_id,
            hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
            layer0_path=seeded['ext'] / 'layer0.json',
            audit_path=seeded['ext'] / 'audit.json',
        )
        self.assertEqual(again['status'], 'epoch_transition_resumed')
        self.assertEqual(again['transition_event_sequence'], resumed['transition_event_sequence'])

    # E2-13: Exhausted attempt limit alone cannot auto-transition or qualify EarlyPivot.
    def test_e2_13_attempt_exhaustion_alone_not_eligible(self) -> None:
        m = _make_manifest(hard_blockers=['compute_budget_exceeded:budget_stopped (attempts=4/4)'])
        ev = extract_chip_pivot_witnesses(m)
        self.assertFalse(ev['eligible'])
        res = evaluate_human_decision(m, 'ECO_ROLLBACK_TO_HG1', pivot_counterexample=True, verified_hardware_signature=True)
        self.assertFalse(res['allowed'])

    # E2-14: EarlyPivot with no measured counterexample is rejected.
    def test_e2_14_early_pivot_without_counterexample_rejected(self) -> None:
        m = _make_manifest(must_checks=[])
        res = evaluate_human_decision(m, 'ECO_ROLLBACK_TO_HG1', pivot_counterexample=True, verified_hardware_signature=True)
        self.assertFalse(res['allowed'])

    # E2-15: EarlyPivot with a valid measured violation is allowed.
    def test_e2_15_early_pivot_with_valid_violation_allowed(self) -> None:
        m = _make_manifest(must_checks=[{
            'contract_id': 'W_core', 'metric': 'freq_ok', 'must_limit': 'Pass',
            'worst_measured': 'Fail', 'worst_corner': 'ss_125c', 'margin': 'FAIL', 'passed': False, 'ci_ref': 'run#1',
        }])
        res = evaluate_human_decision(m, 'ECO_ROLLBACK_TO_HG1', pivot_counterexample=True, verified_hardware_signature=True)
        self.assertTrue(res['allowed'])
        self.assertEqual(res['effect'], 'NextEpoch')
        self.assertEqual(len(res['pivot_witnesses']), 1)

    # E2-16: PDK change marks old measurements incomparable reference-only.
    def test_e2_16_pdk_change_incomparable(self) -> None:
        c2 = {'schema': 'prism.contract/v1', 'pdk': {'id': 'generic-b', 'rev': '2'}}
        cur_files = {**self.e1_files, 'governance/contract.json': canonical(c2)}
        diff = summarize_cross_epoch_contract_diff(self.e1_files, cur_files)
        self.assertTrue(diff['pdk_changed'])
        self.assertFalse(diff['comparable_metrics'])
        self.assertEqual(diff['prior_measurements_status'], 'reference_only_incomparable')

    # E2-17: Work execution before Epoch 2 HG1 approval & freeze is denied.
    def test_e2_17_epoch2_work_before_hg1_denied(self) -> None:
        self.assertFalse(chip_epoch_work_admissible(2, 2, 2, True, False, False, False))

    # E2-18 & E2-19: Full Epoch 2 transition -> admissible Epoch 2 Work & HG2 decision isolation.
    def test_e2_18_e2_19_epoch2_full_admissibility(self) -> None:
        seeded = self._seed_epoch1_approval_freeze_and_hg2()
        tr = epoch_transition.run_epoch_transition(
            self.repo, self.repo_id,
            hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
            layer0_path=seeded['ext'] / 'layer0.json',
            audit_path=seeded['ext'] / 'audit.json',
            amendments_folder=self.amd_dir,
            handoff_out=seeded['ext'] / 'handoff.json',
            transition_cert_out=seeded['ext'] / 'epoch_transition.json',
        )
        self.assertTrue(tr['transition_cert_exported'])
        handoff = load_json(seeded['ext'] / 'handoff.json')
        p2 = _base_plan(
            2,
            signer_sha=self.dist_fp,
            obligations=[{'id': 'OB_PLL_V2', 'node': 'W_core', 'check': 'freq_ok', 'summary': 're-verify new topology'}],
            lineage={
                'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
                'parent_hg2_ballot_sha256': handoff['source_ballot_sha256'],
                'parent_hg2_manifest_sha256': handoff['source_manifest_sha256'],
                'prior_frozen_commit': self.e1_commit,
                'prior_plan_sha256': digest(self.prior_plan),
                'prior_contract_sha256': digest(self.prior_contract),
                'obligation_dispositions': [{
                    'obligation_id': 'contract:OB_PLL', 'disposition': 'redefined',
                    'prior_status': 'closed', 'target_obligation_id': 'OB_PLL_V2',
                }],
            },
        )
        cur_files = {**self.e1_files, 'governance/plan.json': canonical(p2)}
        lin = validate_epoch_lineage(p2, handoff=handoff, current_files=cur_files, prior_files=self.e1_files)
        self.assertTrue(lin['ok'])
        self.assertIsNone(chip_epoch_hold(2, p2))
        self.assertTrue(chip_epoch_work_admissible(2, 2, 2, True, True, True, True))

        # Commit Epoch 2 candidate and confirm Freeze is denied before Epoch 2 HG1 (E2-17).
        e2_commit = _commit_files(self.repo, cur_files, 'epoch 2 baseline')
        with self.assertRaisesRegex(ValueError, 'no active Personal HG1 approval'):
            approval.verify_oracle_freeze(self.repo, self.repo_id, e2_commit, work_id='W_core')

        # Sign & record Epoch 2 HG1 Approve bound to parent_hg2_ballot_sha256, activate Freeze, and verify.
        prior_event = load_json(self.owner_dir / 'event-00000002.json')
        prior_vote = prior_event['response']['signed']
        now2 = max(int(time.time()), int(prior_vote['issued_at']))
        e2_subject = {
            'schema': 'prism.personal-hg1-subject/v1',
            'domain': 'undine',
            'ci': {
                'schema': 'prism.ci-subject/v1', 'domain': 'undine',
                'repository': self.owner['repo'], 'repository_id': self.repo_id,
                'pr': 2, 'base_sha': e2_commit, 'head_sha': e2_commit, 'merge_sha': e2_commit,
                'engine_sha': e2_commit, 'ci_sha': e2_commit,
                'run_id': 2, 'attempt': 1, 'gate': 'prism.v1-hg1/v1', 'node': 'hg1_skeleton',
                'result_sha256': 'c' * 64,
            },
            'hg1': {
                'gate_type': 'hg1_skeleton', 'epoch': 2,
                'parent_hg2_ballot_sha256': handoff['source_ballot_sha256'],
                'contract_sha256': digest(self.prior_contract),
                'plan_sha256': digest(p2),
                'ralplan_sha256': 'd' * 64,
                'hg1_manifest_sha256': 'e' * 64,
            },
            'fingerprint': self.owner['fingerprint'],
            'pi_run_id': '00000000-0000-0000-0000-000000000003',
            'approver': self.owner['approver'],
            'verdict': 'PASS',
            'work': ['W_core'],
            'watchlist': [],
        }
        e2_vote = {
            'schema': 'prism.personal-hg1/v1',
            'issued_at': now2,
            'approver': self.owner['approver'],
            'subject': e2_subject,
            'subject_sha256': digest(e2_subject),
            'sequence': int(prior_vote['sequence']) + 1,
            'previous': digest(prior_vote),
            'decision': 'Approve',
            'checkpoint_run_id': '00000000-0000-0000-0000-000000000004',
        }
        e2_proof = {'journal_sha256': 'e' * 64, 'vote': e2_vote}
        e2_binding = {
            'schema': hg1.BINDINGS[personal.TRUSTFUL],
            'owner_sha256': digest(self.owner),
            'nonce': 'f' * 64,
            'checkpoint_sha256': digest(e2_proof),
            'brief_sha256': 'e' * 64,
            'display_sha256': '1' * 64,
        }
        from prism_core.attestation import signature_challenge
        e2_chal = signature_challenge(self.owner, e2_vote, e2_binding)
        e2_sig = subprocess.run(
            ['/usr/bin/ssh-keygen', '-q', '-Y', 'sign', '-f', 'signer', '-n', personal.TRUSTFUL_NAMESPACE],
            cwd=self.owner_dir, env=personal.KEY_ENV, input=e2_chal, capture_output=True, check=True,
        ).stdout.decode('ascii')
        e2_row = {'response': {'signed': e2_vote, 'binding': e2_binding, 'signature': e2_sig}, 'recorded_at': now2, 'checkpoint': e2_proof}
        personal.store(self.owner_dir / 'event-00000003.json', e2_row)
        act = approval.activate_v1_freeze(self.repo, self.repo_id, e2_commit)
        self.assertTrue(act['g1_frozen'])
        anc = approval.verify_oracle_freeze(self.repo, self.repo_id, e2_commit, work_id='W_core')
        self.assertEqual(anc['epoch'], 2)

        # Epoch 2 HG2 evaluates purely on Epoch 2 evidence
        m2 = _make_manifest(all_can_tapeout=True, nodes=[{
            'id': 'W_core', 'node_type': 'work',
            'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS',
            'can_tapeout': True,
        }], escalation_state='READY_FOR_HUMAN')
        ship = evaluate_human_decision(m2, 'APPROVE_TAPEOUT', verified_hardware_signature=True)
        self.assertTrue(ship['allowed'])
        self.assertEqual(ship['effect'], 'Ship')

    # E2-20: Epoch 2 -> 3 stays held.
    def test_e2_20_epoch3_stays_held(self) -> None:
        self.assertFalse(chip_epoch_transition_admissible(2, 3, True, True, True, False))
        with self.assertRaisesRegex(ValueError, 'PND-MACRO-EPOCH'):
            require_chip_release_epoch(3, _base_plan(3))

    # E2-21: Tool crash / timeout / non-convergence cannot qualify EarlyPivot.
    def test_e2_21_tool_crash_and_nonconvergence_rejected(self) -> None:
        for bad_val in ('Error', 'Timeout', 'Crash', 'NonConverged'):
            m = _make_manifest(must_checks=[{
                'contract_id': 'W_core', 'metric': 'pex_ok', 'must_limit': 'Pass',
                'worst_measured': bad_val, 'worst_corner': 'tt', 'margin': 'ERR', 'passed': False, 'ci_ref': 'run#1',
            }])
            ev = extract_chip_pivot_witnesses(m)
            self.assertFalse(ev['eligible'], f'unexpectedly eligible for {bad_val}')
        # Non-converged simulation condition row (valid=False) inside review_evidence must also be disqualified.
        rule = self.prior_plan['design_contract']['requirements']['R_freq']
        arch = {
            'schema': 'prism.artifact-manifest/v1',
            'frozen_commit': self.e1_commit,
            'candidate_commit': self.e1_commit,
            'plan_sha256': digest(self.prior_plan),
            'oracle_tree_sha256': 'a' * 64,
            'nodes': {'W_core': {'files': {'cond.json': {'relpath': 'W_core/cond.json', 'sha256': 'b' * 64, 'bytes': 16}}}},
        }
        re_ev = {
            'frozen_commit': self.e1_commit,
            'design_contract': self.prior_plan['design_contract'],
            'archive': arch,
            'documents': {
                'W_core': {
                    'schema': 'prism.review-measurements/v1',
                    'node': 'W_core',
                    'frozen_commit': self.e1_commit,
                    'candidate_commit': self.e1_commit,
                    'oracle_tree_sha256': 'a' * 64,
                    'plan_sha256': digest(self.prior_plan),
                    'requirements': {
                        'R_freq': {
                            'tt': {
                                'valid': False,
                                'value': 100,
                                'point': {'temp': 27},
                                'contract_sha256': digest(rule),
                                'idealizations': [],
                                'file': 'cond.json',
                                'sha256': 'b' * 64,
                            },
                        },
                    },
                },
            },
        }
        m_nc = _make_manifest(review_evidence=re_ev, artifact_manifest_sha256=digest(arch))
        ev_nc = extract_chip_pivot_witnesses(m_nc)
        self.assertFalse(ev_nc['eligible'])
        self.assertIn('requirement:R_freq.tt:invalid', ev_nc['unassessed_checks'])

    # E2-22: Unmeasured / pending / unverified assumptions alone cannot qualify EarlyPivot.
    def test_e2_22_unmeasured_only_rejected(self) -> None:
        m = _make_manifest(
            must_checks=[{
                'contract_id': 'W_core', 'metric': 'freq_ok', 'must_limit': 'Pass',
                'worst_measured': 'Missing', 'worst_corner': 'tt', 'margin': 'MISSING', 'passed': False, 'ci_ref': 'run#1',
            }],
            hard_blockers=['assumption_unverified:W_core:ASM1 (W_core.vdd not measured as integer)'],
        )
        ev = extract_chip_pivot_witnesses(m)
        self.assertFalse(ev['eligible'])
        self.assertTrue(ev['unassessed_checks'])

    # E2-23: Unadopted AI suggestions from Epoch 1 are NEVER auto-promoted to mandatory obligations.
    def test_e2_23_ai_advisories_not_promoted(self) -> None:
        handoff = _make_handoff(
            prior_frozen_commit=self.e1_commit, prior_plan=self.prior_plan, prior_contract=self.prior_contract,
            ballot_sha='1' * 64, manifest_sha='2' * 64,
            formal_obligations=[],
            ai_advisories=[{'source': 'epoch1_hg2_P2', 'summary': 'Maybe add extra shield'}],
        )
        plan2 = _base_plan(2, lineage={
            'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'parent_hg2_ballot_sha256': '1' * 64, 'parent_hg2_manifest_sha256': '2' * 64,
            'prior_frozen_commit': self.e1_commit, 'prior_plan_sha256': digest(self.prior_plan),
            'prior_contract_sha256': digest(self.prior_contract), 'obligation_dispositions': [],
        })
        res = validate_epoch_lineage(plan2, handoff=handoff)
        self.assertTrue(res['ok'])
        self.assertEqual(len(res['ai_advisories_not_promoted']), 1)

    # E2-24: Closed Epoch 1 obligation whose target circuit changed cannot claim verified_unchanged.
    def test_e2_24_closed_obligation_changed_circuit_requires_reverify(self) -> None:
        handoff = _make_handoff(
            prior_frozen_commit=self.e1_commit, prior_plan=self.prior_plan, prior_contract=self.prior_contract,
            ballot_sha='1' * 64, manifest_sha='2' * 64,
            formal_obligations=[{'obligation_id': 'contract:OB_PLL', 'node': 'W_core', 'check': 'freq_ok', 'prior_status': 'closed'}],
        )
        plan2 = _base_plan(2, lineage={
            'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'parent_hg2_ballot_sha256': '1' * 64, 'parent_hg2_manifest_sha256': '2' * 64,
            'prior_frozen_commit': self.e1_commit, 'prior_plan_sha256': digest(self.prior_plan),
            'prior_contract_sha256': digest(self.prior_contract),
            'obligation_dispositions': [{'obligation_id': 'contract:OB_PLL', 'disposition': 'verified_unchanged', 'prior_status': 'closed'}],
        })
        cur_files = {
            **self.e1_files,
            'governance/plan.json': canonical(plan2),
            'workspace/cells/W_core/core.spice': b'* modified epoch2 netlist\n',
        }
        res = validate_epoch_lineage(plan2, handoff=handoff, current_files=cur_files, prior_files=self.e1_files)
        self.assertFalse(res['ok'])
        self.assertTrue(any(p['code'] == 'PND-EPOCH-OBLIGATION-STALE' for p in res['pending_checks']))

    # E2-26: Old Work started before transition finishing afterwards cannot be accepted in Epoch 2.
    def test_e2_26_inflight_old_work_rejected_after_transition(self) -> None:
        self.assertFalse(chip_epoch_work_admissible(2, 1, 2, True, True, True, True))
        self.assertFalse(chip_epoch_work_admissible(2, 2, 2, False, True, True, True))

    # E2-27 & E2-28: Signed transition PR succeeds with epoch-1 branch still present; spoofed Work PR rejected.
    def test_e2_27_e2_28_ci_transition_pr_and_spoof_rejection(self) -> None:
        seeded = self._seed_epoch1_approval_freeze_and_hg2()
        epoch_transition.run_epoch_transition(
            self.repo, self.repo_id,
            hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
            layer0_path=seeded['ext'] / 'layer0.json',
            audit_path=seeded['ext'] / 'audit.json',
            amendments_folder=self.amd_dir,
            handoff_out=seeded['ext'] / 'handoff.json',
            transition_cert_out=seeded['ext'] / 'epoch_transition.json',
        )
        tip1 = self._create_protected_release_branch('prism/verification/epoch-1', 1, self.e1_commit, self.prior_plan)
        cert_bytes = (seeded['ext'] / 'epoch_transition.json').read_bytes()
        handoff = load_json(seeded['ext'] / 'handoff.json')
        p2 = _base_plan(2, signer_sha=self.dist_fp, lineage={
            'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'parent_hg2_ballot_sha256': handoff['source_ballot_sha256'],
            'parent_hg2_manifest_sha256': handoff['source_manifest_sha256'],
            'prior_frozen_commit': self.e1_commit, 'prior_plan_sha256': digest(self.prior_plan),
            'prior_contract_sha256': digest(self.prior_contract),
            'obligation_dispositions': [{'obligation_id': 'contract:OB_PLL', 'disposition': 'not_applicable', 'prior_status': 'closed', 'rationale': 'ext clk'}],
        })
        pr_commit = _commit_files(self.repo, {
            'governance/plan.json': canonical(p2),
            'governance/epoch_transition.json': cert_bytes,
        }, 'epoch 2 transition pr')

        def lookup(ep: int):
            if ep == 1:
                return {'protected': True, 'name': 'prism/verification/epoch-1', 'commit': {'sha': tip1}}
            return None

        # E2-27: Legitimate signed Epoch transition PR passes even while epoch-1 branch remains.
        verdict = verification_release.classify_ci_pr(
            self.repo, base_sha=self.e1_commit, head_sha=pr_commit, merge_sha=pr_commit,
            repo_id=self.repo_id, prism_frozen=False, branch_lookup=lookup,
        )
        self.assertEqual(verdict['pr_kind'], 'epoch_transition_pr')
        self.assertEqual(verdict['epoch'], 2)

        # E2-28: Spoofed transition PR signed by attacker key is rejected.
        _git(self.repo, 'checkout', '-B', 'spoof', self.e1_commit)
        evil_key, evil_pub = _gen_ed25519(self.tmp, 'evil')
        cert_doc = json.loads(cert_bytes.decode('utf-8'))
        evil_sig = _sign_bytes(evil_key, canonical(cert_doc['record']))
        spoof_commit = _commit_files(self.repo, {
            'governance/plan.json': canonical(p2),
            'governance/epoch_transition.json': canonical({'record': cert_doc['record'], 'public_key': evil_pub, 'signature': evil_sig}),
        }, 'spoof transition pr')
        with self.assertRaisesRegex(ValueError, 'signer differs from protected base pin'):
            verification_release.classify_ci_pr(
                self.repo, base_sha=self.e1_commit, head_sha=spoof_commit, merge_sha=spoof_commit,
                repo_id=self.repo_id, prism_frozen=False, branch_lookup=lookup,
            )

    # E2-29: Authenticated Pre-HG1 control cache from Epoch 1 is never reusable in Epoch 2.
    def test_e2_29_cross_epoch_cache_isolated(self) -> None:
        cache_dir = self.tmp / 'cache'
        p1 = _base_plan(1, signer_sha=self.dist_fp)
        p2 = _base_plan(2, signer_sha=self.dist_fp)
        compiled = {'works': {'W_core': {'bind_upstream_works': []}}}
        k1 = _compute_work_control_cache_key('W_core', self.e1_files, p1, compiled, check_mode='full')
        k2 = _compute_work_control_cache_key('W_core', self.e1_files, p2, compiled, check_mode='full')
        self.assertNotEqual(k1, k2)
        _write_work_cache(cache_dir, 'W_core', k1, {
            'epoch': 1, 'input_digest': 'inp', 'control_passed': True, 'control_result': {'ok': True},
        })
        self.assertIsNotNone(_cached_control(cache_dir, 'W_core', k1, 'inp', expected_epoch=1))
        self.assertIsNone(_cached_control(cache_dir, 'W_core', k1, 'inp', expected_epoch=2))

    # Phase 4.5 regressions: F-03, F-04, F-05, F-06 (epoch_transition_pr lineage & work_changes), F-07, F-08.
    def test_phase45_f03_f04_f05_f06_f07_regressions(self) -> None:
        # F-03: has_active_epoch_transition_vote remains True after a subsequent Epoch 2 HG1 Reject.
        seeded = self._seed_epoch1_approval_freeze_and_hg2()
        tr_res = epoch_transition.run_epoch_transition(
            self.repo, self.repo_id,
            hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
            layer0_path=seeded['ext'] / 'layer0.json',
            audit_path=seeded['ext'] / 'audit.json',
            handoff_out=seeded['ext'] / 'handoff.json',
            transition_cert_out=seeded['ext'] / 'epoch_transition.json',
            amendments_folder=self.amd_dir,
        )
        self.assertTrue(personal.has_active_epoch_transition_vote(
            self.owner_dir, self.owner, hg2_ballot_sha256=tr_res['hg2_ballot_sha256'],
        ))
        # Append a signed Reject for an Epoch 2 HG1 candidate.
        last_ev, _, _ = personal.history(self.owner_dir, self.owner)
        rej_prev = last_ev['response']['signed']
        rej_now = max(int(time.time()), int(rej_prev['issued_at']))
        rej_subj = {
            **seeded['event_row']['response']['signed']['subject'],
            'ci': {
                **seeded['event_row']['response']['signed']['subject']['ci'],
                'base_sha': 'c' * 40,
            },
            'hg1': {
                **seeded['event_row']['response']['signed']['subject']['hg1'],
                'epoch': 2,
                'parent_hg2_ballot_sha256': tr_res['hg2_ballot_sha256'],
            },
        }
        rej_vote = {
            'schema': 'prism.personal-hg1/v1',
            'issued_at': rej_now,
            'approver': self.owner['approver'],
            'subject': rej_subj,
            'subject_sha256': digest(rej_subj),
            'sequence': int(rej_prev['sequence']) + 1,
            'previous': digest(rej_prev),
            'decision': 'Reject',
            'checkpoint_run_id': '00000000-0000-0000-0000-000000000099',
            'Reject理由': 'revise margin',
            '追加制約': 'keep pdk',
            '方針ヒント': 'resize',
        }
        rej_proof = {'journal_sha256': '6' * 64, 'vote': personal.original_vote(rej_vote)}
        rej_binding = {
            'schema': hg1.BINDINGS[personal.TRUSTFUL],
            'owner_sha256': digest(self.owner),
            'nonce': '7' * 64,
            'checkpoint_sha256': digest(rej_proof),
            'brief_sha256': '8' * 64,
            'display_sha256': '9' * 64,
        }
        from prism_core.attestation import signature_challenge
        rej_chal = signature_challenge(self.owner, rej_vote, rej_binding)
        rej_sig = subprocess.run(
            ['/usr/bin/ssh-keygen', '-q', '-Y', 'sign', '-f', 'signer', '-n', personal.TRUSTFUL_NAMESPACE],
            cwd=self.owner_dir, env=personal.KEY_ENV, input=rej_chal, capture_output=True, check=True,
        ).stdout.decode('ascii')
        personal.append(
            self.owner_dir, self.owner,
            {'signed': rej_vote, 'signature': rej_sig, 'binding': rej_binding},
            rej_now, rej_proof,
        )
        # Even after Reject, the EpochTransition remains active for a revised Epoch 2 HG1 approval.
        self.assertTrue(personal.has_active_epoch_transition_vote(
            self.owner_dir, self.owner, hg2_ballot_sha256=tr_res['hg2_ballot_sha256'],
        ))

        # F-07: _verify_epoch_transition_bundle rejects mismatched repository_id / hg2_sequence / freeze SHA.
        tr_event = load_json(self.owner_dir / 'event-00000002.json')
        bad_bundle = json.loads(canonical(tr_event['response']).decode('utf-8'))
        bad_bundle['signed']['hg2_sequence'] = 99
        with self.assertRaisesRegex(ValueError, 'EpochTransition does not match signed HG2 NextEpoch ballot'):
            personal._verify_epoch_transition_bundle(self.owner, bad_bundle)

        # F-04: "fail (timeout)" and "FAIL: non-converged" MUST be disqualified as tool errors.
        for bad_stage in ('fail (timeout)', 'FAIL: non-converged', 'Fail (crash)'):
            manifest_bad = {
                'layer0_ci': {
                    'hg1_freeze_intact': True,
                    'all_can_tapeout': False,
                    'hard_blockers': [],
                    'nodes': [{'id': 'W_core', 'formal': 'PASS', 'pre_sim': bad_stage, 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS'}],
                    'must_checks': [{'contract_id': 'W_core', 'metric': 'freq_ok', 'must_limit': 'Pass', 'worst_measured': 'Fail', 'passed': False}],
                },
            }
            ev = extract_chip_pivot_witnesses(manifest_bad)
            self.assertFalse(ev['eligible'], f'expected {bad_stage!r} to be disqualified')
            self.assertTrue(any('tool_error' in d for d in ev['disqualifiers']))

        # F-05: empty node, measurement_tolerances change, and shared verify/ helper change block verified_unchanged.
        handoff = load_json(seeded['ext'] / 'handoff.json')
        cur_tol_plan = json.loads(canonical(self.prior_plan).decode('utf-8'))
        cur_tol_plan['measurement_tolerances'] = {'W_core.freq_ok': 10}
        plan_empty_node = _base_plan(2, signer_sha=self.dist_fp, lineage={
            'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'parent_hg2_ballot_sha256': handoff['source_ballot_sha256'],
            'parent_hg2_manifest_sha256': handoff['source_manifest_sha256'],
            'prior_frozen_commit': self.e1_commit, 'prior_plan_sha256': digest(self.prior_plan),
            'prior_contract_sha256': digest(self.prior_contract),
            'obligation_dispositions': [{'obligation_id': 'contract:OB_PLL', 'disposition': 'verified_unchanged', 'prior_status': 'closed', 'rationale': 'same'}],
        })
        handoff_empty_node = json.loads(canonical(handoff).decode('utf-8'))
        handoff_empty_node['formal_obligations'][0]['node'] = ''
        self.assertFalse(validate_epoch_lineage(
            plan_empty_node, handoff=handoff_empty_node, current_files=self.e1_files, prior_files=self.e1_files,
        )['ok'])
        files_tol = {**self.e1_files, 'governance/plan.json': canonical(cur_tol_plan)}
        self.assertFalse(validate_epoch_lineage(
            plan_empty_node, handoff=handoff, current_files=files_tol, prior_files=self.e1_files,
        )['ok'])
        files_helper = {**self.e1_files, 'verify/shared_helper.py': b'x = 2\n'}
        self.assertFalse(validate_epoch_lineage(
            plan_empty_node, handoff=handoff, current_files=files_helper, prior_files=self.e1_files,
        )['ok'])

        # F-06: epoch_transition_pr rejects workspace/cells/ edits and mismatched prior_plan_sha256.
        tip1 = self._create_protected_release_branch('prism/verification/epoch-1', 1, self.e1_commit, self.prior_plan)
        cert_bytes = (seeded['ext'] / 'epoch_transition.json').read_bytes()
        p2 = _base_plan(2, signer_sha=self.dist_fp, lineage={
            'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'parent_hg2_ballot_sha256': handoff['source_ballot_sha256'],
            'parent_hg2_manifest_sha256': handoff['source_manifest_sha256'],
            'prior_frozen_commit': self.e1_commit, 'prior_plan_sha256': digest(self.prior_plan),
            'prior_contract_sha256': digest(self.prior_contract),
            'obligation_dispositions': [{'obligation_id': 'contract:OB_PLL', 'disposition': 'not_applicable', 'prior_status': 'closed', 'rationale': 'ext clk'}],
        })
        def lookup(ep: int):
            return {'protected': True, 'name': 'prism/verification/epoch-1', 'commit': {'sha': tip1}} if ep == 1 else None

        _git(self.repo, 'checkout', '-B', 'tr-ws', self.e1_commit)
        ws_commit = _commit_files(self.repo, {
            'governance/plan.json': canonical(p2),
            'governance/epoch_transition.json': cert_bytes,
            'workspace/cells/W_core/design.json': b'{"hacked": 1}\n',
        }, 'transition with workspace edit')
        with self.assertRaisesRegex(ValueError, 'cannot modify workspace/cells'):
            verification_release.classify_ci_pr(
                self.repo, base_sha=self.e1_commit, head_sha=ws_commit, merge_sha=ws_commit,
                repo_id=self.repo_id, prism_frozen=False, branch_lookup=lookup,
            )

        _git(self.repo, 'checkout', '-B', 'tr-lin', self.e1_commit)
        p2_bad_lin = json.loads(canonical(p2).decode('utf-8'))
        p2_bad_lin['epoch_lineage']['prior_plan_sha256'] = 'f' * 64
        lin_commit = _commit_files(self.repo, {
            'governance/plan.json': canonical(p2_bad_lin),
            'governance/epoch_transition.json': cert_bytes,
        }, 'transition with bad lineage')
        with self.assertRaisesRegex(ValueError, 'lineage disagrees with signed transition certificate'):
            verification_release.classify_ci_pr(
                self.repo, base_sha=self.e1_commit, head_sha=lin_commit, merge_sha=lin_commit,
                repo_id=self.repo_id, prism_frozen=False, branch_lookup=lookup,
            )

    # === Codex Axis 1 1-to-1 BF-2 Regression Suite (P0-02, P1-10..P1-20, P2-05) ===

    def test_p0_02_transition_incomplete_blocks_epoch2_approval_until_all_revocations_verified(self) -> None:
        seeded = self._seed_epoch1_approval_freeze_and_hg2()
        # Simulate crash right before durable completion marker `.completed.json`.
        real_store = personal.store

        def fail_on_completed(path: Path, data: dict) -> None:
            if path.name == personal.EPOCH_TRANSITION_COMPLETED_FILENAME:
                raise RuntimeError('simulated crash before completed marker')
            real_store(path, data)

        with patch.object(personal, 'store', side_effect=fail_on_completed):
            with self.assertRaisesRegex(RuntimeError, 'before completed marker'):
                epoch_transition.run_epoch_transition(
                    self.repo, self.repo_id,
                    hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
                    layer0_path=seeded['ext'] / 'layer0.json',
                    audit_path=seeded['ext'] / 'audit.json',
                )
        self.assertFalse((self.owner_dir / personal.EPOCH_TRANSITION_COMPLETED_FILENAME).exists())
        # Incomplete transition MUST block Epoch 2 approval checks.
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            personal.load_active_epoch_transition(self.owner_dir, to_epoch=2, require_completed=True)
        # Resume with the same signed ballot completes durably and unlocks Epoch 2 approval.
        resumed = epoch_transition.run_epoch_transition(
            self.repo, self.repo_id,
            hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
            layer0_path=seeded['ext'] / 'layer0.json',
            audit_path=seeded['ext'] / 'audit.json',
        )
        self.assertEqual(resumed['status'], 'epoch_transition_resumed')
        self.assertTrue((self.owner_dir / personal.EPOCH_TRANSITION_COMPLETED_FILENAME).exists())
        self.assertIsNotNone(personal.load_active_epoch_transition(self.owner_dir, to_epoch=2, require_completed=True))

        # RR-01: Corrupt freeze-attestations.json (`paths: {}` or non-string entries) MUST fail closed!
        tracker = self.owner_dir / 'freeze-attestations.json'
        orig_tracker = tracker.read_bytes() if tracker.exists() else None
        try:
            for bad_doc in (
                {'schema': 'prism.freeze-attestation-index/v1', 'paths': {}},
                {'schema': 'prism.freeze-attestation-index/v1', 'paths': [123]},
            ):
                tracker.write_bytes(canonical(bad_doc))
                with self.assertRaisesRegex(ValueError, 'corrupt freeze-attestations'):
                    approval.verify_prior_attestations_revoked(self.owner_dir, prior_max_epoch=1)
        finally:
            if orig_tracker is not None:
                tracker.write_bytes(orig_tracker)
            elif tracker.exists():
                tracker.unlink()

        # RR-01: Completion marker with revocations_verified=False or bad repo_id MUST be rejected.
        comp_path = self.owner_dir / personal.EPOCH_TRANSITION_COMPLETED_FILENAME
        orig_comp = load_json(comp_path)
        for key, bad_val in (('revocations_verified', False), ('repository_id', 999999), ('transition_event_sequence', 0)):
            bad_comp = {**orig_comp, key: bad_val}
            comp_path.write_bytes(canonical(bad_comp))
            with self.assertRaisesRegex(ValueError, 'corrupted or mismatched'):
                personal.load_active_epoch_transition(self.owner_dir, to_epoch=2, require_completed=True)
        comp_path.write_bytes(canonical(orig_comp))

    def test_rr01_export_tracks_and_initializes_revocation_before_publishing_attestation(self) -> None:
        # Clean repo with full valid Epoch 1 plan/dag/budget for real export_freeze_attestation_locked test.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tpath = Path(tmp.name)
        repo = tpath / 'repo'
        repo.mkdir()
        home = tpath / 'home'
        home.mkdir(mode=0o700)
        ext = tpath / 'ext'
        ext.mkdir()
        _git(repo, 'init', '-b', 'main')
        _git(repo, 'remote', 'add', 'origin', 'local/rr01-chip')
        dag_b = (
            b'schema: prism.dag/v1\n'
            b'nodes:\n'
            b'  - {id: C_if, kind: Contract, ports: [spec]}\n'
            b'  - {id: C_budget, kind: Contract, ports: [W_core, total]}\n'
            b'  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
            b'  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
            b'  - {id: W_core, kind: Work, level: L3, ports: [budget], write_scope: [workspace/cells/W_core/d.txt]}\n'
            b'  - {id: A_budget_check, kind: Check, ports: []}\n'
            b'edges:\n'
            b'  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
            b'  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: W_core, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
            b'  - {kind: bind, from: W_core, port: budget, to: A_budget_check}\n'
        )
        budget_b = b'schema: prism.budget/v1\naxes: [power]\nchip_budget: {power: 100}\nallocations: {W_core: {power: 100}}\n'
        contract = {'schema': 'prism.contract/v1', 'pdk': {'id': 'g', 'rev': '1'}}
        plan = {
            'schema': 'prism.plan/v1', 'epoch': 1,
            'atomic_gates': {'W_core': {'recipe': 'r1', 'required_checks': ['c1'], 'budget_axes': ['power'], 'corners': ['tt'], 'oracle_cmd': 'verify/w.py'}},
            'integration_gate': {'node': 'G1_walking_skeleton', 'recipe': 'r1', 'required_checks': ['c1'], 'budget_axes': ['power'], 'corners': ['tt'], 'oracle_cmd': 'verify/w.py'},
            'subagent_tasks': {'W_core': {'write_scope': ['workspace/cells/W_core/d.txt'], 'max_attempts': 2}},
            'dag': {'integration_nodes': ['G1_walking_skeleton']},
            'budget_split': {'W_core': {'power': 100}},
        }
        e1_sha = _commit_files(repo, {
            'governance/dag.yaml': dag_b,
            'governance/budget.yaml': budget_b,
            'governance/contract.json': canonical(contract),
            'governance/plan.json': canonical(plan),
            'verify/w.py': b'print("ok")\n',
            'workspace/cells/W_core/d.txt': b'v1\n',
        }, 'e1')
        repo_id = 91001
        with patch.dict(os.environ, {'HOME': str(home)}):
            odir = home / '.local/state/prism/personal-v1' / str(repo_id)
            odir.mkdir(parents=True, mode=0o700)
            _, pub = _gen_ed25519(odir, 'signer')
            owner = {
                'schema': personal.TRUSTFUL, 'repo': 'local/rr01-chip', 'repo_id': repo_id,
                'approver': 'alice', 'public_key': pub, 'fingerprint': personal._fingerprint(pub),
            }
            personal.store(odir / 'owner.json', owner)
            now = int(time.time())
            subj = {
                'schema': 'prism.personal-hg1-subject/v1', 'domain': 'undine',
                'ci': {'schema': 'prism.ci-subject/v1', 'domain': 'undine', 'repository': owner['repo'],
                       'repository_id': repo_id, 'pr': 1, 'base_sha': e1_sha, 'head_sha': e1_sha, 'merge_sha': e1_sha,
                       'engine_sha': e1_sha, 'ci_sha': e1_sha, 'run_id': 1, 'attempt': 1, 'gate': 'prism.v1-hg1/v1',
                       'node': 'hg1_skeleton', 'result_sha256': '1' * 64},
                'hg1': {'gate_type': 'hg1_skeleton', 'epoch': 1, 'contract_sha256': digest(contract),
                        'plan_sha256': digest(plan), 'ralplan_sha256': '2' * 64, 'hg1_manifest_sha256': '3' * 64},
                'fingerprint': owner['fingerprint'], 'pi_run_id': '00000000-0000-0000-0000-000000000001',
                'approver': 'alice', 'verdict': 'PASS', 'work': ['W_core'], 'watchlist': [],
            }
            vote = {'schema': 'prism.personal-hg1/v1', 'issued_at': now, 'approver': 'alice', 'subject': subj,
                    'subject_sha256': digest(subj), 'sequence': 1, 'previous': None, 'decision': 'Approve',
                    'checkpoint_run_id': '00000000-0000-0000-0000-000000000002'}
            proof = {'journal_sha256': '3' * 64, 'vote': vote}
            binding = {'schema': hg1.BINDINGS[personal.TRUSTFUL], 'owner_sha256': digest(owner),
                       'nonce': '4' * 64, 'checkpoint_sha256': digest(proof)}
            personal.store(odir / 'event-00000001.json', {'recorded_at': now, 'checkpoint': proof, 'response': {'signed': vote, 'binding': binding}})
            anc = approval._anchor(repo_id, {'response': {'signed': vote}}, e1_sha)
            personal.store(odir / 'freeze-00000001.json', anc)
            order: list[str] = []
            orig_track = approval._track_attestation_path
            orig_merge = approval._merge_revocation_list
            orig_write = approval._write_public_attestation
            with patch.object(approval, 'verify_oracle_freeze_locked', return_value=anc), \
                 patch.object(personal, 'history', return_value=({'response': {'signed': vote}}, [], 'frozen')), \
                 patch.object(approval, 'validate_plan', return_value=digest(plan)), \
                 patch.object(approval, '_track_attestation_path', side_effect=lambda *a, **kw: (order.append('track'), orig_track(*a, **kw))[1]), \
                 patch.object(approval, '_merge_revocation_list', side_effect=lambda *a, **kw: (order.append('merge_rev'), orig_merge(*a, **kw))[1]), \
                 patch.object(approval, '_write_public_attestation', side_effect=lambda *a, **kw: (order.append('write_pub'), orig_write(*a, **kw))[1]):
                out_att = ext / 'worker-att.json'
                approval.export_freeze_attestation_locked(odir, owner, repo, e1_sha, out_att, issued_at=now)
            self.assertLess(order.index('track'), order.index('write_pub'))
            self.assertLess(order.index('merge_rev'), order.index('write_pub'))
            # Simulated crash right after tracking MUST still fail revocation check until sibling list is populated.
            _, entries = approval._load_tracked_attestations(odir)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]['epoch'], 1)
            # Partial sibling revocation (delete sibling list) MUST fail verify_prior_attestations_revoked.
            (ext / approval.FREEZE_REVOCATION_FILENAME).unlink()
            with self.assertRaises(ValueError):
                approval.verify_prior_attestations_revoked(
                    odir, retired_decision_sha256=anc['decision_sha256'], retired_subject_sha256=anc['subject_sha256'], prior_max_epoch=1,
                )

    def test_p1_10_early_pivot_witness_requires_bound_frozen_contract_evidence(self) -> None:
        rule = {
            'node': 'W_core', 'check': 'freq_ok', 'metric': 'delay_ps',
            'direction': 'max', 'limit_scaled': 1200, 'scale': 1, 'unit': 'ps',
            'evidence': 'delay.csv', 'conditions': {'tt': {'corner': 'TT'}},
            'idealizations': [],
        }
        rule_sha = digest(rule)
        dc = {'schema': 'prism.design-contract/v1', 'requirements': {'R1': rule}, 'obligations': []}
        plan_sha = 'd' * 64
        oracle_sha = 'c' * 64
        cand_sha = 'a' * 40
        froz_sha = 'b' * 40
        good_files = {
            'delay.csv': {'relpath': 'W_core/delay.csv', 'sha256': '1' * 64, 'bytes': 12},
            'other.bin': {'relpath': 'W_core/other.bin', 'sha256': '2' * 64, 'bytes': 12},
        }
        archive = {
            'schema': 'prism.artifact-manifest/v1',
            'frozen_commit': froz_sha, 'candidate_commit': cand_sha,
            'plan_sha256': plan_sha, 'oracle_tree_sha256': oracle_sha,
            'nodes': {'W_core': {'files': good_files, 'total_bytes': 24}},
        }
        arch_sha = digest(archive)

        def make_m(row_file: str, row_sha: str, val: int = 1500):
            doc = {
                'schema': 'prism.review-measurements/v1', 'node': 'W_core',
                'frozen_commit': froz_sha, 'candidate_commit': cand_sha,
                'plan_sha256': plan_sha, 'oracle_tree_sha256': oracle_sha,
                'artifact_manifest_sha256': arch_sha,
                'requirements': {'R1': {'tt': {
                    'point': {'corner': 'TT'}, 'contract_sha256': rule_sha,
                    'idealizations': [], 'valid': True, 'file': row_file,
                    'sha256': row_sha, 'value': val,
                }}},
            }
            return _make_manifest(
                artifact_manifest_sha256=arch_sha,
                review_evidence={
                    'design_contract': dc, 'design_contract_sha256': digest(dc),
                    'archive': archive, 'documents': {'W_core': doc},
                    'frozen_commit': froz_sha, 'candidate_commit': cand_sha,
                    'plan_sha256': plan_sha, 'oracle_tree_sha256': oracle_sha,
                },
            )

        # RR-05: Independent measurement anomaly (`null`, bool, string) MUST NOT raise UnboundLocalError!
        ind_rule = {
            **rule,
            'independent_method': 'alt_solver',
            'independent_cmd': 'verify/ind.py',
            'independent_input': 'in.txt',
        }
        ind_rule_sha = digest(ind_rule)
        ind_dc = {'schema': 'prism.design-contract/v1', 'requirements': {'R1': ind_rule}, 'obligations': []}
        ind_files = {
            'delay.csv': {'relpath': 'W_core/delay.csv', 'sha256': '1' * 64, 'bytes': 12},
            'in.txt': {'relpath': 'W_core/in.txt', 'sha256': '3' * 64, 'bytes': 12},
            'ind.csv': {'relpath': 'W_core/ind.csv', 'sha256': '4' * 64, 'bytes': 12},
        }
        ind_arch = {
            'schema': 'prism.artifact-manifest/v1',
            'frozen_commit': froz_sha, 'candidate_commit': cand_sha,
            'plan_sha256': plan_sha, 'oracle_tree_sha256': oracle_sha,
            'nodes': {'W_core': {'files': ind_files, 'total_bytes': 36}},
        }
        ind_arch_sha = digest(ind_arch)

        def make_ind(sec_val, tol=None):
            doc = {
                'schema': 'prism.review-measurements/v1', 'node': 'W_core',
                'frozen_commit': froz_sha, 'candidate_commit': cand_sha,
                'plan_sha256': plan_sha, 'oracle_tree_sha256': oracle_sha,
                'artifact_manifest_sha256': ind_arch_sha,
                'requirements': {'R1': {'tt': {
                    'point': {'corner': 'TT'}, 'contract_sha256': ind_rule_sha,
                    'idealizations': [], 'valid': True, 'file': 'delay.csv',
                    'sha256': '1' * 64, 'value': 1500,
                    'independent': {
                        'valid': True, 'method': 'alt_solver', 'command': 'verify/ind.py',
                        'contract_sha256': ind_rule_sha, 'point': {'corner': 'TT'},
                        'idealizations': [], 'input_sha256': '3' * 64,
                        'file': 'ind.csv', 'sha256': '4' * 64, 'value': sec_val,
                    },
                }}},
            }
            ev = {
                'design_contract': ind_dc, 'design_contract_sha256': digest(ind_dc),
                'archive': ind_arch, 'documents': {'W_core': doc},
                'frozen_commit': froz_sha, 'candidate_commit': cand_sha,
                'plan_sha256': plan_sha, 'oracle_tree_sha256': oracle_sha,
            }
            if tol is not None:
                ev['measurement_tolerances'] = {'W_core.delay_ps': tol}
            return _make_manifest(artifact_manifest_sha256=ind_arch_sha, review_evidence=ev)

        for bad_val in (None, True, '1500'):
            with self.subTest(bad_ind=bad_val):
                bad_res = extract_chip_pivot_witnesses(make_ind(bad_val))
                self.assertFalse(bad_res['eligible'])
                self.assertTrue(any('invalid_independent_counterexample' in d for d in bad_res['disqualifiers']))
        self.assertFalse(extract_chip_pivot_witnesses(make_ind(1501, tol=0))['eligible'])
        self.assertTrue(extract_chip_pivot_witnesses(make_ind(1501, tol=5))['eligible'])
        # Valid bound counterexample is eligible.
        ok = extract_chip_pivot_witnesses(make_m('delay.csv', '1' * 64, 1500))
        self.assertTrue(ok['eligible'], ok)
        # Wrong file (other.bin instead of rule.evidence delay.csv) is rejected.
        bad_file = extract_chip_pivot_witnesses(make_m('other.bin', '2' * 64, 1500))
        self.assertFalse(bad_file['eligible'])
        self.assertTrue(any('wrong_evidence_file' in d for d in bad_file['disqualifiers']))

    def test_p1_11_structured_execution_outcomes_separate_infra_faults_from_design_fails(self) -> None:
        from prism_core.hg2_dossier import build_chip_layer0_signoff
        from prism_core.work_contract import evaluate_work_gate

        def run_case(check_name: str, check_val: str, *, corners=None, recipe='r1', extra_reasons=None) -> tuple[dict, dict]:
            plan = {
                'epoch': 1,
                'atomic_gates': {'W_core': {'recipe': 'r1', 'required_checks': [check_name], 'budget_axes': ['area'], 'corners': ['tt']}},
                'subagent_tasks': {'W_core': {'write_scope': ['x'], 'max_attempts': 2}},
                'dag': {'integration_nodes': []},
            }
            budget = {'allocations': {'W_core': {'area': 10}}}
            meas = {
                'schema': 'prism.work-measurement/v1', 'work': 'W_core', 'recipe': recipe,
                'corners': list(corners if corners is not None else ['tt']),
                'checks': {check_name: check_val}, 'metrics': {}, 'budget_usage': {'area': 1}, 'artifacts': {},
            }
            gate = evaluate_work_gate(plan, budget, meas)
            reasons = list(gate['reasons']) + list(extra_reasons or [])
            dag_rep = {
                'frozen_commit': 'b' * 40, 'candidate_commit': 'a' * 40, 'plan_sha256': 'd' * 64,
                'freeze_verified': True, 'executed_works': ['W_core'],
                'dag_status': {'nodes': {'W_core': {'status': 'Invalid'}}},
                'work_results': {'W_core': {'measurement': meas}},
                'failed_works': {'W_core': {'reasons': reasons}},
            }
            hg1_man = {'schema': 'prism.hg1-manifest/v1', 'project': 'p1-11', 'commit_sha': 'b' * 40, 'hg2_closure_items': []}
            l0 = build_chip_layer0_signoff(
                dag_report=dag_rep, hg1_manifest=hg1_man, plan=plan,
                budget=budget, candidate_id='cand', official_ci_run_id='run-1', attempts_used=1,
            )
            return l0, extract_chip_pivot_witnesses({'layer0_ci': l0})

        # RR-04: Legitimate check name containing `oom` (`room_temp`) MUST be a design fail, NOT infra_error!
        l0_room, res_room = run_case('room_temp', 'Fail')
        self.assertEqual(l0_room['nodes'][0]['execution_outcomes']['oracle_status'], 'completed')
        self.assertTrue(res_room['eligible'], res_room)

        # Normal design failure named `gain_error` produces valid witness.
        l0_gain, res_gain = run_case('gain_error', 'Fail')
        self.assertEqual(l0_gain['nodes'][0]['execution_outcomes']['oracle_status'], 'completed')
        self.assertTrue(res_gain['eligible'], res_gain)

        # RR-04: Missing corner alongside check fail is incomplete measurement (NOT eligible counterexample!).
        l0_miss, res_miss = run_case('freq_ok', 'Fail', corners=['ss'])
        self.assertEqual(l0_miss['nodes'][0]['execution_outcomes']['oracle_status'], 'incomplete_measurement')
        self.assertFalse(res_miss['eligible'], res_miss)

        # RR-04: Recipe mismatch is infra_error (NOT eligible).
        l0_rec, res_rec = run_case('freq_ok', 'Fail', recipe='wrong_recipe')
        self.assertEqual(l0_rec['nodes'][0]['execution_outcomes']['oracle_status'], 'infra_error')
        self.assertFalse(res_rec['eligible'], res_rec)

        # RR-04: Solver non-convergence / timeout are infra_error (NOT eligible).
        for err_txt in ('solver did not converge', 'timeout'):
            with self.subTest(infra=err_txt):
                l0_err, res_err = run_case('freq_ok', 'Fail', extra_reasons=[err_txt])
                self.assertEqual(l0_err['nodes'][0]['execution_outcomes']['oracle_status'], 'infra_error')
                self.assertFalse(res_err['eligible'], res_err)

    def test_p1_12_strict_freeze_attestation_prep_accepts_valid_epoch2_plan(self) -> None:
        # RR-21: Actually invoke approval.prepare_strict_freeze_attestation with a Strict owner & Epoch 2 commit!
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tpath = Path(tmp.name)
        repo = tpath / 'repo'
        repo.mkdir()
        home = tpath / 'home'
        home.mkdir(mode=0o700)
        ext = tpath / 'ext'
        ext.mkdir()
        _git(repo, 'init', '-b', 'main')
        _git(repo, 'remote', 'add', 'origin', 'local/strict-e2')
        dag_b = (
            b'schema: prism.dag/v1\n'
            b'nodes:\n'
            b'  - {id: C_if, kind: Contract, ports: [spec]}\n'
            b'  - {id: C_budget, kind: Contract, ports: [W_core, total]}\n'
            b'  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
            b'  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
            b'  - {id: W_core, kind: Work, level: L3, ports: [budget], write_scope: [workspace/cells/W_core/d.txt]}\n'
            b'  - {id: A_budget_check, kind: Check, ports: []}\n'
            b'edges:\n'
            b'  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
            b'  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: W_core, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
            b'  - {kind: bind, from: W_core, port: budget, to: A_budget_check}\n'
        )
        budget_b = b'schema: prism.budget/v1\naxes: [power]\nchip_budget: {power: 100}\nallocations: {W_core: {power: 100}}\n'
        contract = {'schema': 'prism.contract/v1', 'pdk': {'id': 'g', 'rev': '1'}}
        p2 = {
            'schema': 'prism.plan/v1', 'epoch': 2,
            'atomic_gates': {'W_core': {'recipe': 'r1', 'required_checks': ['c1'], 'budget_axes': ['power'], 'corners': ['tt'], 'oracle_cmd': 'verify/w.py'}},
            'integration_gate': {'node': 'G1_walking_skeleton', 'recipe': 'r1', 'required_checks': ['c1'], 'budget_axes': ['power'], 'corners': ['tt'], 'oracle_cmd': 'verify/w.py'},
            'subagent_tasks': {'W_core': {'write_scope': ['workspace/cells/W_core/d.txt'], 'max_attempts': 2}},
            'dag': {'integration_nodes': ['G1_walking_skeleton']},
            'budget_split': {'W_core': {'power': 100}},
            'epoch_lineage': {
                'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
                'parent_hg2_ballot_sha256': '1' * 64, 'parent_hg2_manifest_sha256': '2' * 64,
                'prior_frozen_commit': self.e1_commit, 'prior_plan_sha256': digest(self.prior_plan),
                'prior_contract_sha256': digest(self.prior_contract),
                'obligation_dispositions': [],
            },
        }
        e2_sha = _commit_files(repo, {
            'governance/dag.yaml': dag_b, 'governance/budget.yaml': budget_b,
            'governance/contract.json': canonical(contract), 'governance/plan.json': canonical(p2),
            'verify/w.py': b'print("ok")\n', 'workspace/cells/W_core/d.txt': b'v2\n',
        }, 'e2')
        repo_id = 92002
        with patch.dict(os.environ, {'HOME': str(home)}):
            odir = home / '.local/state/prism/personal-v1' / str(repo_id)
            odir.mkdir(parents=True, mode=0o700)
            identity = {'rp': personal.RP, 'credential': 'aa' * 16, 'user_id': '11' * 32}
            strict_owner = {
                'schema': personal.YUBIKEY, 'repo': 'local/strict-e2', 'repo_id': repo_id,
                'approver': 'alice', 'fingerprint': digest(identity), **identity,
            }
            personal.store(odir / 'owner.json', strict_owner)
            anc = {
                'epoch': 2, 'merged_sha': e2_sha, 'contract_sha256': digest(contract),
                'subject_sha256': '5' * 64, 'decision_sha256': '6' * 64,
                'hg1_manifest_sha256': '7' * 64, 'ralplan_sha256': '8' * 64, 'work': ['W_core'],
            }
            fake_last = {'response': {'signed': {'sequence': 3, 'decision': 'Approve'}}}
            personal.store(odir / personal.EPOCH_TRANSITION_FILENAME, {
                'schema': personal.EPOCH_TRANSITION_RECORD_SCHEMA, 'repository_id': repo_id,
                'from_epoch': 1, 'to_epoch': 2, 'hg2_ballot_sha256': '1' * 64, 'retired_freeze_sha256': '9' * 64,
            })
            personal.store(odir / personal.EPOCH_TRANSITION_COMPLETED_FILENAME, {
                'schema': personal.EPOCH_TRANSITION_COMPLETED_SCHEMA, 'repository_id': repo_id,
                'from_epoch': 1, 'to_epoch': 2, 'hg2_ballot_sha256': '1' * 64, 'retired_freeze_sha256': '9' * 64,
                'transition_event_sequence': 2, 'revocations_verified': True, 'completed_at': int(time.time()),
            })
            with patch.object(approval, 'verify_oracle_freeze_locked', return_value=anc), \
                 patch.object(personal, 'history', return_value=(fake_last, [], 'frozen')), \
                 patch.object(approval, 'validate_plan', return_value=digest(p2)), \
                 patch.object(approval, 'verify_prior_attestations_revoked', return_value=True), \
                 patch.object(approval, 'require_chip_release_epoch', wraps=require_chip_release_epoch) as spy_req:
                res = approval.prepare_strict_freeze_attestation(repo, repo_id, e2_sha, ext / 'strict-att.json')
            self.assertEqual(res['status'], 'freeze_attestation_prepared')
            self.assertEqual(spy_req.call_args.args, (2, p2))
        with self.assertRaisesRegex(ValueError, 'PND-MACRO-EPOCH'):
            require_chip_release_epoch(2)
        with self.assertRaisesRegex(ValueError, 'PND-MACRO-EPOCH'):
            require_chip_release_epoch(3, p2)

    def test_p1_13_post_transition_denies_epoch1_reapproval_even_after_epoch2_reject(self) -> None:
        seeded = self._seed_epoch1_approval_freeze_and_hg2()
        epoch_transition.run_epoch_transition(
            self.repo, self.repo_id,
            hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
            layer0_path=seeded['ext'] / 'layer0.json',
            audit_path=seeded['ext'] / 'audit.json',
        )
        # minimum_permitted_epoch ratcheted to 2 immediately after transition.
        self.assertGreaterEqual(personal.minimum_permitted_epoch(self.owner_dir), 2)
        # Synthesize an Epoch 1 Approve row after EpochTransition and verify hg1.replay denies it.
        existing = [load_json(p) for p in sorted(self.owner_dir.glob('event-*.json'))]
        last = existing[-1]
        now = int(last['recorded_at']) + 10
        e1_subj = {
            'fingerprint': self.owner['fingerprint'], 'approver': self.owner['approver'],
            'ci': {'gate': 'prism.v1-hg1/v1', 'repository_id': self.repo_id, 'repository': self.owner['repo'], 'base_sha': '9' * 40},
            'hg1': {'epoch': 1}, 'work': ['W_core'],
        }
        e1_vote = {
            'decision': 'Approve', 'issued_at': now,
            'sequence': len(existing) + 1, 'previous': digest(last['response']['signed']),
            'subject': e1_subj, 'subject_sha256': digest(e1_subj),
        }
        e1_proof = {'journal_sha256': 'a' * 64, 'vote': personal.original_vote(e1_vote)}
        e1_row = {
            'recorded_at': now, 'checkpoint': e1_proof,
            'response': {'signed': e1_vote, 'binding': {
                'schema': hg1.BINDINGS[personal.TRUSTFUL], 'owner_sha256': digest(self.owner),
                'nonce': 'b' * 64, 'checkpoint_sha256': digest(e1_proof),
            }},
        }
        with self.assertRaisesRegex(ValueError, 'PND-MACRO-EPOCH|retired|Epoch 1'):
            hg1.replay(self.owner, [*existing, e1_row])

    def test_p1_14_obligation_closure_baseline_uses_closing_candidate_and_amended_verifier(self) -> None:
        handoff = {
            'schema': EPOCH_HANDOFF_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'source_ballot_sha256': '1' * 64,
            'source_manifest_sha256': '2' * 64,
            'prior_frozen_commit': self.e1_commit,
            'prior_plan_sha256': digest(self.prior_plan),
            'prior_contract_sha256': digest(self.prior_contract),
            'prior_closure_commit': 'c' * 40,
            'can_release': False,
            'can_tapeout': False,
            'formal_obligations': [{
                'obligation_id': 'contract:OB_1', 'node': 'W_core', 'prior_status': 'closed',
                'closing_candidate_commit': 'b' * 40, 'summary': 's',
            }],
            'accepted_waivers': [], 'major_objections': [], 'owner_assumptions': [],
            'design_assets': {}, 'prior_contract': {},
        }
        # Files identical to closing candidate stay valid; reverted file fails verified_unchanged.
        valid_dag = (
            b'schema: prism.dag/v1\n'
            b'nodes:\n'
            b'  - {id: C_if, kind: Contract, ports: [spec]}\n'
            b'  - {id: C_budget, kind: Contract, ports: [W_core, total]}\n'
            b'  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
            b'  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
            b'  - {id: W_core, kind: Work, level: L3, ports: [budget], write_scope: [workspace/cells/W_core/design.json]}\n'
            b'  - {id: A_budget_check, kind: Check, ports: []}\n'
            b'edges:\n'
            b'  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
            b'  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: W_core, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
            b'  - {kind: bind, from: W_core, port: budget, to: A_budget_check}\n'
        )
        closing_files = {
            **self.e1_files,
            'governance/dag.yaml': valid_dag,
            'workspace/cells/W_core/core.spice': b'* v2\n',
        }
        reverted_files = {
            **self.e1_files,
            'governance/dag.yaml': valid_dag,
            'workspace/cells/W_core/core.spice': b'* v1\n',
        }
        p2 = _base_plan(2, signer_sha=self.dist_fp, lineage={
            'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'parent_hg2_ballot_sha256': '1' * 64, 'parent_hg2_manifest_sha256': '2' * 64,
            'prior_frozen_commit': self.e1_commit, 'prior_plan_sha256': digest(self.prior_plan),
            'prior_contract_sha256': digest(self.prior_contract),
            'obligation_dispositions': [{
                'obligation_id': 'contract:OB_1', 'disposition': 'verified_unchanged',
                'prior_status': 'closed', 'rationale': 'unchanged',
            }],
        })
        self.assertTrue(validate_epoch_lineage(p2, handoff=handoff, current_files=closing_files, prior_files=closing_files)['ok'])
        self.assertFalse(validate_epoch_lineage(p2, handoff=handoff, current_files=reverted_files, prior_files=closing_files)['ok'])

        # RR-08: resolve_prior_closure_files MUST return None when prior_closure_commit is missing (no fallback to frozen!).
        no_closure_handoff = {k: v for k, v in handoff.items() if k != 'prior_closure_commit'}
        self.assertIsNone(epoch_transition.resolve_prior_closure_files(self.repo, no_closure_handoff, self.e1_files))
        # Verifier digest mismatch also returns None.
        bad_ver_handoff = {
            **handoff,
            'prior_closure_commit': self.e1_commit,
            'prior_effective_oracle_tree_sha256': 'f' * 64,
        }
        self.assertIsNone(epoch_transition.resolve_prior_closure_files(self.repo, bad_ver_handoff, self.e1_files))

    def test_p1_15_appendix_c_multiline_dag_and_transitive_upstream_and_fixtures_tracked(self) -> None:
        # RR-06: Complete valid handoff with positive control FIRST, then single-file mutations including verify/controls/<other>.
        ml_dag = (
            'schema: prism.dag/v1\n'
            'nodes:\n'
            '  - {id: C_if, kind: Contract, ports: [spec]}\n'
            '  - {id: C_budget, kind: Contract, ports: [W_src, W_mid, W_dst, W_other, total]}\n'
            '  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
            '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
            '  - id: W_src\n'
            '    kind: Work\n'
            '    level: L3\n'
            '    ports: [budget, out]\n'
            '    write_scope: [workspace/cells/W_src/a.txt]\n'
            '  - id: W_mid\n'
            '    kind: Work\n'
            '    level: L3\n'
            '    ports: [budget, out]\n'
            '    write_scope: [workspace/cells/W_mid/a.txt]\n'
            '  - id: W_dst\n'
            '    kind: Work\n'
            '    level: L3\n'
            '    ports: [budget]\n'
            '    write_scope: [workspace/cells/W_dst/a.txt]\n'
            '  - id: W_other\n'
            '    kind: Work\n'
            '    level: L3\n'
            '    ports: [budget]\n'
            '    write_scope: [workspace/cells/W_other/a.txt]\n'
            '  - {id: A_budget_check, kind: Check, ports: []}\n'
            'edges:\n'
            '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
            '  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
            '  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
            '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_src}\n'
            '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_mid}\n'
            '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_dst}\n'
            '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_other}\n'
            '  - {kind: bind, from: C_budget, port: W_src, to: W_src}\n'
            '  - {kind: bind, from: C_budget, port: W_mid, to: W_mid}\n'
            '  - {kind: bind, from: C_budget, port: W_dst, to: W_dst}\n'
            '  - {kind: bind, from: C_budget, port: W_other, to: W_other}\n'
            '  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
            '  - {kind: bind, from: W_src, port: budget, to: A_budget_check}\n'
            '  - {kind: bind, from: W_mid, port: budget, to: A_budget_check}\n'
            '  - {kind: bind, from: W_dst, port: budget, to: A_budget_check}\n'
            '  - {kind: bind, from: W_other, port: budget, to: A_budget_check}\n'
            '  - kind: bind\n'
            '    from: W_src\n'
            '    port: out\n'
            '    to: W_mid\n'
            '  - kind: bind\n'
            '    from: W_mid\n'
            '    port: out\n'
            '    to: W_dst\n'
        ).encode('utf-8')
        p_plan = _base_plan(1, signer_sha=self.dist_fp)
        p_plan['atomic_gates'] = {
            k: {'required_checks': ['c1'], 'oracle_cmd': 'verify/run_work.py'}
            for k in ('W_src', 'W_mid', 'W_dst', 'W_other')
        }
        p_plan['subagent_tasks'] = {
            k: {'write_scope': [f'workspace/cells/{k}/a.txt']}
            for k in ('W_src', 'W_mid', 'W_dst', 'W_other')
        }
        base_files = {
            **self.e1_files,
            'governance/plan.json': canonical(p_plan),
            'governance/dag.yaml': ml_dag,
            'workspace/cells/W_src/a.txt': b'v1\n',
            'workspace/cells/W_mid/a.txt': b'v1\n',
            'workspace/cells/W_dst/a.txt': b'v1\n',
            'workspace/cells/W_other/a.txt': b'v1\n',
            'verify/fixtures/reference.txt': b'ref-v1\n',
            'verify/controls/W_other/a.txt': b'ctrl-v1\n',
        }
        handoff = {
            'schema': EPOCH_HANDOFF_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'source_ballot_sha256': '1' * 64,
            'source_manifest_sha256': '2' * 64,
            'prior_frozen_commit': self.e1_commit,
            'prior_plan_sha256': digest(p_plan),
            'prior_contract_sha256': digest(self.prior_contract),
            'can_release': False,
            'can_tapeout': False,
            'formal_obligations': [{'obligation_id': 'contract:OB_DST', 'node': 'W_dst', 'prior_status': 'closed', 'summary': 's'}],
            'accepted_waivers': [], 'major_objections': [], 'prior_owner_assumptions': [],
            'ai_advisories': [],
        }
        p2 = _base_plan(2, signer_sha=self.dist_fp, lineage={
            'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'parent_hg2_ballot_sha256': '1' * 64, 'parent_hg2_manifest_sha256': '2' * 64,
            'prior_frozen_commit': self.e1_commit, 'prior_plan_sha256': digest(p_plan),
            'prior_contract_sha256': digest(self.prior_contract),
            'obligation_dispositions': [{
                'obligation_id': 'contract:OB_DST', 'disposition': 'verified_unchanged',
                'prior_status': 'closed', 'rationale': 'unchanged',
            }],
        })
        # Positive control: identical files MUST pass.
        pos = validate_epoch_lineage(p2, handoff=handoff, current_files=base_files, prior_files=base_files)
        self.assertTrue(pos['ok'], pos)
        # Single-file mutations MUST all fail with PND-EPOCH-OBLIGATION-STALE.
        for label, rel, val in (
            ('transitive_upstream', 'workspace/cells/W_src/a.txt', b'v2\n'),
            ('verify_fixture', 'verify/fixtures/reference.txt', b'ref-v2\n'),
            ('other_work_control', 'verify/controls/W_other/a.txt', b'ctrl-v2\n'),
        ):
            with self.subTest(mutated=label):
                ch = {**base_files, rel: val}
                bad = validate_epoch_lineage(p2, handoff=handoff, current_files=ch, prior_files=base_files)
                self.assertFalse(bad['ok'], label)
                self.assertTrue(any(p['code'] == 'PND-EPOCH-OBLIGATION-STALE' for p in bad['pending_checks']), bad)

    def test_p1_16_hg1_dissent_and_owner_assumptions_carried_verbatim_from_pdr_bundle(self) -> None:
        from prism_core.review_facts import manifest_review
        from prism_runtime import hg1_review_sheet
        dissent = [{'issue_id': 'D-1', 'role': 'critic', 'state': 'unresolved', 'summary': 'Open thermal risk'}]
        owners = [{'id': 'OA-1', 'scope': 'W_core', 'state': 'accepted', 'summary': 'Owner accepts corner restriction'}]
        gate = {
            'review_dissent': dissent, 'owner_assumptions': owners,
            'selected_iteration': 1, 'reconsideration': False, 'oracle_audit_requested': False,
        }
        hg1_man = {'schema': 'prism.hg1-manifest/v1', **manifest_review(gate)}
        eg = {'meta': {'review': {'review_dissent': dissent, 'owner_assumptions': owners}}}
        ballot = {'subject': {'hg2_manifest_sha256': '1' * 64}, 'accepted_waiver_ids': []}
        handoff = epoch_transition.build_epoch_handoff(
            repo_id=self.repo_id, prior_frozen_commit=self.e1_commit,
            prior_plan=self.prior_plan, prior_contract=self.prior_contract,
            hg1_manifest=hg1_man, layer0={'nodes': []}, audit={'findings': []},
            ballot=ballot, evidence_graph=eg,
        )
        self.assertTrue(any(o.get('id') == 'D-1' for o in handoff['major_objections']))
        self.assertTrue(any(a.get('id') == 'OA-1' for a in handoff['prior_owner_assumptions']))

        # RR-07: Real manifest_review with 0 owner_assumptions MUST reject non-empty supplied owner_assumptions!
        gate_zero = {**gate, 'owner_assumptions': []}
        hg1_zero = {'schema': 'prism.hg1-manifest/v1', **manifest_review(gate_zero)}
        with self.assertRaisesRegex(ValueError, '0 owner assumptions'):
            epoch_transition.build_epoch_handoff(
                repo_id=self.repo_id, prior_frozen_commit=self.e1_commit,
                prior_plan=self.prior_plan, prior_contract=self.prior_contract,
                hg1_manifest=hg1_zero, layer0={'nodes': []}, audit={'findings': []},
                ballot=ballot,
                evidence_graph={'meta': {'review': {'review_dissent': dissent, 'owner_assumptions': [{'id': 'OA-extra', 'summary': 'forged'}]}}},
            )

        # RR-07: prior_owner_assumptions MUST propagate through validate_epoch_lineage & rendered hg1_pdr_review_md!
        p2 = _base_plan(2, signer_sha=self.dist_fp, lineage={
            'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'parent_hg2_ballot_sha256': handoff['source_ballot_sha256'],
            'parent_hg2_manifest_sha256': handoff['source_manifest_sha256'],
            'prior_frozen_commit': self.e1_commit,
            'prior_plan_sha256': handoff['prior_plan_sha256'],
            'prior_contract_sha256': handoff['prior_contract_sha256'],
            'obligation_dispositions': [],
        })
        lin_res = validate_epoch_lineage(p2, handoff=handoff, current_files=self.e1_files, prior_files=self.e1_files)
        self.assertTrue(any(a.get('id') == 'OA-1' for a in lin_res['prior_owner_assumptions']))
        self.assertTrue(any(adv['code'] == 'ADV-EPOCH-PRIOR-ASSUMPTIONS' for adv in lin_res['advisories']))
        minimal_ssot = {
            'epoch': 2, 'project': 'rr07-demo', 'process_pdk': 'generic-a',
            'budget': {'axes': [], 'stagnation_limit': 3, 'physical_impossibility_pct': 30},
            'min_axis_reserve_permille': 200, 'required_min_reserve_permille': 150,
            'overall_status': 'READY_TO_FREEZE', 'headline_reason': 'ok',
            'freeze_allowed': True, 'hard_blockers': [], 'pending_checks': [], 'waivable_risks': [],
            'review_status': {'recommendation': 'pass'}, 'reviewer_model': 'mock',
            'interview_skipped': True,
            'allowed_actions': {
                'APPROVE_SPEC_FREEZE': {'reason': 'ok'},
                'REJECT_TO_RALPLAN': {'recommended': False},
                'REOPEN_INTERVIEW': {'recommended': False},
            },
            'epoch_lineage_result': lin_res,
            'project_summary': 'demo', 'tradeoff_hierarchy': {'non_negotiable': ['power']},
            'alternatives': [], 'target_specs': [], 'coverage': [], 'plot_plan': [],
            'pre_mortem': [], 'skeleton_checks': [], 'advisories': [],
        }
        rendered_md = hg1_review_sheet.hg1_pdr_review_md(minimal_ssot)
        self.assertIn('前世代の本人受容前提', rendered_md)
        self.assertIn('OA-1', rendered_md)

        # Missing evidence_graph with non-empty review_dissent_sha256 fails closed.
        with self.assertRaisesRegex(ValueError, 'review_dissent'):
            epoch_transition.build_epoch_handoff(
                repo_id=self.repo_id, prior_frozen_commit=self.e1_commit,
                prior_plan=self.prior_plan, prior_contract=self.prior_contract,
                hg1_manifest=hg1_man, layer0={'nodes': []}, audit={'findings': []},
                ballot=ballot, evidence_graph=None,
            )

    def test_p1_17_mid_run_epoch1_revocation_prevents_receipt_and_work_release(self) -> None:
        # RR-09: Actually execute run_work_oracle & run_chip_dag with hold_epoch_work_authority!
        from prism_runtime import oracle_runner
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tpath = Path(tmp.name)
        repo = tpath / 'repo'
        repo.mkdir()
        _git(repo, 'init', '-b', 'main')
        dag_b = (
            b'schema: prism.dag/v1\n'
            b'nodes:\n'
            b'  - {id: C_if, kind: Contract, ports: [spec]}\n'
            b'  - {id: C_budget, kind: Contract, ports: [W_core, total]}\n'
            b'  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
            b'  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
            b'  - {id: W_core, kind: Work, level: L3, ports: [budget], write_scope: [workspace/cells/W_core/d.txt]}\n'
            b'  - {id: A_budget_check, kind: Check, ports: []}\n'
            b'edges:\n'
            b'  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
            b'  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: W_core, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
            b'  - {kind: bind, from: W_core, port: budget, to: A_budget_check}\n'
        )
        budget_b = b'schema: prism.budget/v1\naxes: [power]\ntotal: {power: 100}\nallocations: {W_core: {power: 100}}\n'
        plan = {
            'schema': 'prism.development-plan/v1', 'epoch': 1,
            'atomic_gates': {'W_core': {'recipe': 'r1', 'testbench': 'tb.spice', 'required_checks': ['c1'], 'budget_axes': ['power'], 'corners': ['tt'], 'oracle_cmd': 'verify/w.py'}},
            'subagent_tasks': {'W_core': {'write_scope': ['workspace/cells/W_core/d.txt'], 'architect': 'm-a', 'builder': 'm-b', 'reviewer': 'm-r', 'escalation': 'human', 'max_attempts': 2}},
            'dag': {'work_nodes': ['W_core'], 'integration_nodes': []},
            'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
        }
        sha = _commit_files(repo, {
            'governance/dag.yaml': dag_b, 'governance/budget.yaml': budget_b,
            'governance/contract.json': canonical({'schema': 'prism.contract/v1', 'pdk': {'id': 'g', 'rev': '1'}}),
            'governance/plan.json': canonical(plan),
            'verify/w.py': b'import json; print(json.dumps({"schema":"prism.work-measurement/v1","work":"W_core","recipe":"r1","corners":["tt"],"checks":{"c1":"Pass"},"metrics":{},"budget_usage":{"power":1},"artifacts":{}}))\n',
            'workspace/cells/W_core/d.txt': b'v1\n',
        }, 'e1')
        meas_ok = {
            'schema': 'prism.work-measurement/v1', 'work': 'W_core', 'recipe': 'r1',
            'corners': ['tt'], 'checks': {'c1': 'Pass'}, 'metrics': {}, 'budget_usage': {'power': 1}, 'artifacts': {},
        }
        int_meas_ok = {
            'schema': 'prism.integration-measurement/v1', 'node': 'G1_walking_skeleton', 'recipe': 'r1',
            'corners': ['tt'], 'checks': {'c1': 'Pass'}, 'metrics': {}, 'budget_usage': {'power': 1}, 'artifacts': {},
            'covered_works': ['W_core'],
        }

        # Case 1: Authority revoked BEFORE final hold_epoch_work_authority -> zero receipt written, work_released=False!
        rec_dir_rev = tpath / 'receipts_rev'
        with patch.object(oracle_runner, '_verify_hg1_freeze', return_value=True), \
             patch.object(oracle_runner, '_exec_oracle', return_value=meas_ok), \
             patch('prism_runtime.oracle_sandbox._exec_oracle', return_value=meas_ok), \
             patch.object(oracle_runner, '_execute_integration_in_isolated_scratch', return_value=int_meas_ok), \
             patch.object(approval, '_check_epoch_work_authority_unlocked', side_effect=ValueError('revoked mid-run')), \
             patch.object(oracle_runner, 'write_receipt_bundle') as mock_write:
            out_rev = oracle_runner.run_chip_dag(
                repo, sha, sha, repo_id=self.repo_id, receipts_out=rec_dir_rev,
                artifacts_out=tpath / 'art_rev', max_workers=1,
            )
            self.assertFalse(out_rev['work_released'])
            self.assertTrue(out_rev.get('authority_revoked_during_run'))
            self.assertEqual(mock_write.call_count, 0)
            self.assertFalse(rec_dir_rev.exists())

            out_work_rev = oracle_runner.run_work_oracle(
                repo, sha, sha, 'W_core', repo_id=self.repo_id, artifacts_out=tpath / 'art_w_rev',
            )
            self.assertFalse(out_work_rev['work_released'])
            self.assertTrue(out_work_rev.get('authority_revoked_during_run'))

        # Case 2: Authority intact -> write_receipt_bundle IS called while lock is held!
        rec_dir_ok = tpath / 'receipts_ok'
        with patch.object(oracle_runner, '_verify_hg1_freeze', return_value=True), \
             patch.object(oracle_runner, '_exec_oracle', return_value=meas_ok), \
             patch('prism_runtime.oracle_sandbox._exec_oracle', return_value=meas_ok), \
             patch.object(oracle_runner, '_execute_integration_in_isolated_scratch', return_value=int_meas_ok), \
             patch.object(approval, '_check_epoch_work_authority_unlocked', return_value=True), \
             patch.object(oracle_runner, 'write_receipt_bundle') as mock_write:
            out_ok = oracle_runner.run_chip_dag(
                repo, sha, sha, repo_id=self.repo_id, receipts_out=rec_dir_ok,
                artifacts_out=tpath / 'art_ok', max_workers=1,
            )
            self.assertTrue(out_ok['work_released'])
            self.assertEqual(mock_write.call_count, 1)

    def test_p1_18_runtime_entrypoints_independently_enforce_each_lean_admissibility_premise(self) -> None:
        # Exhaustive negation check of every premise of chip_epoch_work_admissible.
        self.assertTrue(chip_epoch_work_admissible(2, 2, 2, True, True, True, True))
        negations = [
            ('prior_retired', dict(active_epoch=2, receipt_epoch=2, verifier_epoch=2, prior_retired=False, new_hg1_approved=True, new_freeze_active=True, verifier_synced=True)),
            ('new_hg1_approved', dict(active_epoch=2, receipt_epoch=2, verifier_epoch=2, prior_retired=True, new_hg1_approved=False, new_freeze_active=True, verifier_synced=True)),
            ('new_freeze_active', dict(active_epoch=2, receipt_epoch=2, verifier_epoch=2, prior_retired=True, new_hg1_approved=True, new_freeze_active=False, verifier_synced=True)),
            ('verifier_synced', dict(active_epoch=2, receipt_epoch=2, verifier_epoch=2, prior_retired=True, new_hg1_approved=True, new_freeze_active=True, verifier_synced=False)),
            ('verifier_epoch', dict(active_epoch=2, receipt_epoch=2, verifier_epoch=1, prior_retired=True, new_hg1_approved=True, new_freeze_active=True, verifier_synced=True)),
            ('receipt_epoch', dict(active_epoch=2, receipt_epoch=1, verifier_epoch=2, prior_retired=True, new_hg1_approved=True, new_freeze_active=True, verifier_synced=True)),
        ]
        for name, kw in negations:
            with self.subTest(negated=name):
                self.assertFalse(chip_epoch_work_admissible(**kw))

    def test_rr03_epoch2_worker_attestation_succeeds_while_epoch1_stays_revoked(self) -> None:
        # RR-03: verify_freeze_attestation MUST return sequence & prior_epoch_retired=True for Epoch 2
        # and verify_prior_attestations_revoked MUST NOT flag Epoch 2 attestations as unrevoked Epoch 1 files.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tpath = Path(tmp.name)
        repo = tpath / 'repo'
        repo.mkdir()
        home = tpath / 'home'
        home.mkdir(mode=0o700)
        ext = tpath / 'ext'
        ext.mkdir()
        _git(repo, 'init', '-b', 'main')
        _git(repo, 'remote', 'add', 'origin', 'local/rr03-chip')
        dag_b = (
            b'schema: prism.dag/v1\n'
            b'nodes:\n'
            b'  - {id: C_if, kind: Contract, ports: [spec]}\n'
            b'  - {id: C_budget, kind: Contract, ports: [W_core, total]}\n'
            b'  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
            b'  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
            b'  - {id: W_core, kind: Work, level: L3, ports: [budget], write_scope: [workspace/cells/W_core/d.txt]}\n'
            b'  - {id: A_budget_check, kind: Check, ports: []}\n'
            b'edges:\n'
            b'  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
            b'  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: W_core, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
            b'  - {kind: bind, from: W_core, port: budget, to: A_budget_check}\n'
        )
        budget_b = b'schema: prism.budget/v1\naxes: [power]\nchip_budget: {power: 100}\nallocations: {W_core: {power: 100}}\n'
        contract = {'schema': 'prism.contract/v1', 'pdk': {'id': 'g', 'rev': '1'}}
        p2 = {
            'schema': 'prism.plan/v1', 'epoch': 2,
            'atomic_gates': {'W_core': {'recipe': 'r1', 'required_checks': ['c1'], 'budget_axes': ['power'], 'corners': ['tt'], 'oracle_cmd': 'verify/w.py'}},
            'integration_gate': {'node': 'G1_walking_skeleton', 'recipe': 'r1', 'required_checks': ['c1'], 'budget_axes': ['power'], 'corners': ['tt'], 'oracle_cmd': 'verify/w.py'},
            'subagent_tasks': {'W_core': {'write_scope': ['workspace/cells/W_core/d.txt'], 'max_attempts': 2}},
            'dag': {'integration_nodes': ['G1_walking_skeleton']},
            'budget_split': {'W_core': {'power': 100}},
            'epoch_lineage': {
                'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
                'parent_hg2_ballot_sha256': '1' * 64, 'parent_hg2_manifest_sha256': '2' * 64,
                'prior_frozen_commit': self.e1_commit, 'prior_plan_sha256': digest(self.prior_plan),
                'prior_contract_sha256': digest(self.prior_contract),
                'obligation_dispositions': [],
            },
        }
        e2_files = {
            'governance/dag.yaml': dag_b, 'governance/budget.yaml': budget_b,
            'governance/contract.json': canonical(contract), 'governance/plan.json': canonical(p2),
            'verify/w.py': b'print("ok")\n', 'workspace/cells/W_core/d.txt': b'v2\n',
        }
        e2_sha = _commit_files(repo, e2_files, 'e2')
        repo_id = 93003
        ret_dec, ret_sub = 'a' * 64, 'b' * 64
        with patch.dict(os.environ, {'HOME': str(home)}):
            odir = home / '.local/state/prism/personal-v1' / str(repo_id)
            odir.mkdir(parents=True, mode=0o700)
            _, pub = _gen_ed25519(odir, 'signer')
            owner = {
                'schema': personal.TRUSTFUL, 'repo': 'local/rr03-chip', 'repo_id': repo_id,
                'approver': 'alice', 'public_key': pub, 'fingerprint': personal._fingerprint(pub),
            }
            personal.store(odir / 'owner.json', owner)
            now = int(time.time())
            personal.store(odir / personal.EPOCH_TRANSITION_FILENAME, {
                'schema': personal.EPOCH_TRANSITION_RECORD_SCHEMA, 'repository_id': repo_id,
                'from_epoch': 1, 'to_epoch': 2, 'hg2_ballot_sha256': '1' * 64, 'retired_freeze_sha256': '9' * 64,
                'retired_decision_sha256': ret_dec, 'retired_subject_sha256': ret_sub,
            })
            personal.store(odir / personal.EPOCH_TRANSITION_COMPLETED_FILENAME, {
                'schema': personal.EPOCH_TRANSITION_COMPLETED_SCHEMA, 'repository_id': repo_id,
                'from_epoch': 1, 'to_epoch': 2, 'hg2_ballot_sha256': '1' * 64, 'retired_freeze_sha256': '9' * 64,
                'transition_event_sequence': 2, 'revocations_verified': True, 'completed_at': now,
            })
            # Seed Gate-signed central revocation list containing retired Epoch 1 decision & subject.
            approval._merge_revocation_list(
                odir / 'revoked-attestations.json', mode=0o600, payloads=set(),
                decisions={ret_dec}, subjects={ret_sub}, signer_folder=odir, signer_owner=owner,
            )
            anc = {
                'epoch': 2, 'merged_sha': e2_sha, 'contract_sha256': digest(contract),
                'subject_sha256': '5' * 64, 'decision_sha256': '6' * 64,
                'hg1_manifest_sha256': '7' * 64, 'ralplan_sha256': '8' * 64, 'work': ['W_core'],
            }
            fake_last = {'response': {'signed': {
                'sequence': 3, 'decision': 'Approve',
                'subject': {'work': ['W_core'], 'hg1': {'epoch': 2}},
            }}}
            out_att = ext / 'e2-worker-att.json'
            with patch.object(approval, 'verify_oracle_freeze_locked', return_value=anc), \
                 patch.object(personal, 'history', return_value=(fake_last, [], 'frozen')), \
                 patch.object(approval, 'validate_plan', return_value=digest(p2)):
                approval.export_freeze_attestation_locked(odir, owner, repo, e2_sha, out_att, issued_at=now)
            # Worker branch MUST verify Epoch 2 attestation, receive sequence=3 & prior_epoch_retired=True, and admit Work!
            with patch.object(approval, 'validate_plan', return_value=digest(p2)):
                att_res = approval.verify_freeze_attestation(
                    repo, out_att, repo_id=repo_id, merged=e2_sha, work_id='W_core', frozen_files=e2_files, now=now,
                )
                self.assertEqual(att_res['sequence'], 3)
                self.assertTrue(att_res['prior_epoch_retired'])
                self.assertTrue(approval.verify_epoch_work_authority(
                    repo, repo_id=repo_id, freeze_attestation=out_att, allow_unfrozen_dry_run=False,
                    status_only=False, frozen_commit=e2_sha, work_ids=['W_core'], frozen_files=e2_files,
                ))
            # Even after Epoch 2 attestation is tracked, verify_prior_attestations_revoked(prior_max_epoch=1) MUST still pass!
            self.assertTrue(approval.verify_prior_attestations_revoked(
                odir, retired_decision_sha256=ret_dec, retired_subject_sha256=ret_sub, prior_max_epoch=1,
            ))

    def test_p1_19_synced_oracle_amendments_preserve_work_pr_and_dag_verification(self) -> None:
        # RR-10: Amended DAG (Gen-1) MUST pass original_frozen_files (NOT release['files']) to hold_epoch_work_authority!
        from prism_runtime import oracle_runner
        tip1 = self._create_protected_release_branch('prism/verification/epoch-1', 1, self.e1_commit, self.prior_plan)
        with patch.object(verification_release, 'remote_head', return_value=tip1), \
             patch.object(verification_release, 'check_toolchain', return_value=None):
            resolved = verification_release.resolve(self.repo, self.e1_files, self.e1_commit, ci=True)
        self.assertEqual(resolved['record']['generation'], 0)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tpath = Path(tmp.name)
        repo = tpath / 'repo'
        repo.mkdir()
        _git(repo, 'init', '-b', 'main')
        dag_b = (
            b'schema: prism.dag/v1\n'
            b'nodes:\n'
            b'  - {id: C_if, kind: Contract, ports: [spec]}\n'
            b'  - {id: C_budget, kind: Contract, ports: [W_core, total]}\n'
            b'  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
            b'  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
            b'  - {id: W_core, kind: Work, level: L3, ports: [budget], write_scope: [workspace/cells/W_core/d.txt]}\n'
            b'  - {id: A_budget_check, kind: Check, ports: []}\n'
            b'edges:\n'
            b'  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
            b'  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: W_core, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
            b'  - {kind: bind, from: W_core, port: budget, to: A_budget_check}\n'
        )
        budget_b = b'schema: prism.budget/v1\naxes: [power]\ntotal: {power: 100}\nallocations: {W_core: {power: 100}}\n'
        plan = {
            'schema': 'prism.development-plan/v1', 'epoch': 1,
            'design_contract': {
                'schema': 'prism.design-contract/v1',
                'requirements': {
                    'R1': {
                        'requirement_id': 'R1', 'node': 'W_core', 'check': 'c1', 'metric': 'm1',
                        'owner': 'lead', 'stimulus': 's', 'window': 'w', 'calculation': 'c',
                        'rounding': 'floor', 'invalid_policy': 'fail', 'evidence': 'cond.json',
                        'direction': 'min', 'limit_scaled': 1, 'scale': 1, 'unit': 'u',
                        'mode': 'deterministic', 'domain': {'temp': [27]},
                        'conditions': {'tt': {'temp': 27}}, 'idealizations': [],
                    },
                },
                'obligations': [],
                'qualification': {
                    'R1': {
                        'source': 'synthetic', 'kind': 'digital',
                        'cases': {
                            'good': {'input': 'verify/fixtures/good.txt', 'expected': {'v': 1}},
                            'bad': {'input': 'verify/fixtures/bad.txt', 'expected': {'v': 0}},
                        },
                    },
                },
                'qualification_cmd': 'verify/w.py',
                'inspection': {'node': 'W_core', 'schematic': 't.sch', 'gds': 't.gds'},
                'model_interpretations': [],
                'probes': {
                    'functional': {'input': 'verify/fixtures/good.txt', 'expected': {'v': 1}},
                    'environment': {'input': 'verify/fixtures/env.txt', 'expected': {'v': 1}},
                    'feasibility': {'input': 'verify/fixtures/feas.txt', 'expected': {'v': 1}},
                },
                'distribution': {'repository_id': self.repo_id, 'signer_sha256': self.dist_fp, 'ledger_path_sha256': 'b' * 64},
            },
            'atomic_gates': {'W_core': {'recipe': 'r1', 'testbench': 'tb.spice', 'required_checks': ['c1'], 'budget_axes': ['power'], 'corners': ['tt'], 'oracle_cmd': 'verify/w.py'}},
            'subagent_tasks': {'W_core': {'write_scope': ['workspace/cells/W_core/d.txt'], 'architect': 'm-a', 'builder': 'm-b', 'reviewer': 'm-r', 'escalation': 'human', 'max_attempts': 2}},
            'dag': {'work_nodes': ['W_core'], 'integration_nodes': []},
            'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
        }
        sha = _commit_files(repo, {
            'governance/dag.yaml': dag_b, 'governance/budget.yaml': budget_b,
            'governance/contract.json': canonical({'schema': 'prism.contract/v1', 'pdk': {'id': 'g', 'rev': '1'}}),
            'governance/plan.json': canonical(plan),
            'verify/w.py': b'print("gen0")\n',
            'workspace/cells/W_core/d.txt': b'v1\n',
        }, 'gen0')
        amended_files = {
            'governance/dag.yaml': dag_b, 'governance/budget.yaml': budget_b,
            'governance/contract.json': canonical({'schema': 'prism.contract/v1', 'pdk': {'id': 'g', 'rev': '1'}}),
            'governance/plan.json': canonical(plan),
            'verify/w.py': b'print("gen1")\n',
            'workspace/cells/W_core/d.txt': b'v1\n',
        }
        gen1_rel = {
            'head': 'd' * 40,
            'record': {
                'generation': 1, 'epoch': 1, 'frozen_commit': sha, 'qualified': True,
                'oracle_tree_sha256': 'c' * 64,
                'qualification_sha256': digest({'gen': 1}),
                'amendments': [{'base_oracle_tree_sha256': 'b' * 64, 'stale_nodes': []}],
                'repository_id': self.repo_id,
            },
            'files': amended_files,
        }
        meas_ok = {
            'schema': 'prism.work-measurement/v1', 'work': 'W_core', 'recipe': 'r1',
            'corners': ['tt'], 'checks': {'c1': 'Pass'}, 'metrics': {}, 'budget_usage': {'power': 1}, 'artifacts': {},
        }
        int_meas_ok = {
            'schema': 'prism.integration-measurement/v1', 'node': 'G1_walking_skeleton', 'recipe': 'r1',
            'corners': ['tt'], 'checks': {'c1': 'Pass'}, 'metrics': {}, 'budget_usage': {'power': 1}, 'artifacts': {},
            'covered_works': ['W_core'],
        }
        captured_frozen: list[bytes] = []

        from contextlib import contextmanager as _cm

        @_cm
        def mock_hold(*a, **kw):
            captured_frozen.append(kw['frozen_files']['verify/w.py'])
            yield True, None

        with patch.object(oracle_runner, '_verify_hg1_freeze', return_value=True), \
             patch.object(oracle_runner, 'current_release', return_value=gen1_rel), \
             patch.object(oracle_runner, 'check_current', return_value=None), \
             patch.object(verification_release, 'check_toolchain', return_value=None), \
             patch.object(oracle_runner.epoch_usage, 'ledger', return_value=tpath / 'usage.json'), \
             patch.object(oracle_runner.epoch_usage, 'bind', return_value=None), \
             patch.object(oracle_runner, '_exec_oracle', return_value=meas_ok), \
             patch('prism_runtime.oracle_sandbox._exec_oracle', return_value=meas_ok), \
             patch.object(oracle_runner, '_execute_integration_in_isolated_scratch', return_value=int_meas_ok), \
             patch('prism_runtime.oracle_amendment_runner.requalify', return_value={'gen': 1}), \
             patch('prism_runtime.qualification.validate_observations', return_value=None), \
             patch.object(approval, 'hold_epoch_work_authority', side_effect=mock_hold), \
             patch.object(oracle_runner, 'write_receipt_bundle'):
            oracle_runner.run_chip_dag(
                repo, sha, sha, repo_id=self.repo_id, artifacts_out=tpath / 'art_g1', max_workers=1,
            )
        self.assertEqual(captured_frozen, [b'print("gen0")\n'], 'hold_epoch_work_authority MUST verify against original Gen-0 frozen files')

        # End-to-end real hold_epoch_work_authority + verify_freeze_attestation on Gen-1 and Gen-2 amended verifiers!
        home2 = tpath / 'home2'
        home2.mkdir(mode=0o700)
        ext2 = tpath / 'ext2'
        ext2.mkdir()
        _git(repo, 'remote', 'add', 'origin', 'local/rr10-chip')
        with patch.dict(os.environ, {'HOME': str(home2)}):
            odir2 = home2 / '.local/state/prism/personal-v1' / str(self.repo_id)
            odir2.mkdir(parents=True, mode=0o700)
            _, pub2 = _gen_ed25519(odir2, 'signer')
            owner2 = {
                'schema': personal.TRUSTFUL, 'repo': 'local/rr10-chip', 'repo_id': self.repo_id,
                'approver': 'alice', 'public_key': pub2, 'fingerprint': personal._fingerprint(pub2),
            }
            personal.store(odir2 / 'owner.json', owner2)
            now2 = int(time.time())
            contract_obj = {'schema': 'prism.contract/v1', 'pdk': {'id': 'g', 'rev': '1'}}
            anc2 = {
                'epoch': 1, 'merged_sha': sha, 'contract_sha256': digest(contract_obj),
                'subject_sha256': '5' * 64, 'decision_sha256': '6' * 64,
                'hg1_manifest_sha256': '7' * 64, 'ralplan_sha256': '8' * 64, 'work': ['W_core'],
            }
            fake_last2 = {'response': {'signed': {
                'sequence': 1, 'decision': 'Approve',
                'subject': {'work': ['W_core'], 'hg1': {'epoch': 1}},
            }}}
            att_p2 = ext2 / 'gen0-worker-att.json'
            with patch.object(approval, 'verify_oracle_freeze_locked', return_value=anc2), \
                 patch.object(personal, 'history', return_value=(fake_last2, [], 'frozen')), \
                 patch.object(approval, 'validate_plan', return_value=digest(plan)):
                approval.export_freeze_attestation_locked(odir2, owner2, repo, sha, att_p2, issued_at=now2)
            for gen_num, head_hex, ver_bytes in (
                (1, '1' * 40, b'print("gen1")\n'),
                (2, '2' * 40, b'print("gen2")\n'),
            ):
                with self.subTest(amendment_generation=gen_num):
                    gen_rel = {
                        'head': head_hex,
                        'record': {
                            'generation': gen_num, 'epoch': 1, 'frozen_commit': sha, 'qualified': True,
                            'oracle_tree_sha256': digest({'verify/w.py': ver_bytes.decode()}),
                            'qualification_sha256': digest({'gen': gen_num}),
                            'amendments': [{'base_oracle_tree_sha256': 'b' * 64, 'stale_nodes': []}],
                            'repository_id': self.repo_id,
                        },
                        'files': {**amended_files, 'verify/w.py': ver_bytes},
                    }
                    with patch.object(approval, 'validate_plan', return_value=digest(plan)), \
                         patch.object(oracle_runner, 'current_release', return_value=gen_rel), \
                         patch.object(oracle_runner, 'check_current', return_value=None), \
                         patch.object(verification_release, 'check_toolchain', return_value=None), \
                         patch.object(oracle_runner.epoch_usage, 'ledger', return_value=tpath / f'usage-{gen_num}.json'), \
                         patch.object(oracle_runner.epoch_usage, 'bind', return_value=None), \
                         patch.object(oracle_runner, '_exec_oracle', return_value=meas_ok), \
             patch('prism_runtime.oracle_sandbox._exec_oracle', return_value=meas_ok), \
                         patch.object(oracle_runner, '_execute_integration_in_isolated_scratch', return_value=int_meas_ok), \
                         patch('prism_runtime.oracle_amendment_runner.requalify', return_value={'gen': gen_num}), \
                         patch('prism_runtime.qualification.validate_observations', return_value=None), \
                         patch.object(oracle_runner, 'write_receipt_bundle'):
                        dag_out = oracle_runner.run_chip_dag(
                            repo, sha, sha, repo_id=self.repo_id, freeze_attestation=att_p2,
                            artifacts_out=tpath / f'art_dag_{gen_num}', max_workers=1,
                        )
                        self.assertTrue(dag_out['work_released'], dag_out)
                        self.assertEqual(dag_out['verification_release'], head_hex)
                        work_out = oracle_runner.run_work_oracle(
                            repo, sha, sha, 'W_core', repo_id=self.repo_id, freeze_attestation=att_p2,
                            artifacts_out=tpath / f'art_work_{gen_num}',
                        )
                        self.assertTrue(work_out['work_released'], work_out)
                        self.assertEqual(work_out['verification_release'], head_hex)

    def test_p1_20_transition_pr_verifies_prior_contract_sha256_and_all_five_lineage_digests(self) -> None:
        seeded = self._seed_epoch1_approval_freeze_and_hg2()
        epoch_transition.run_epoch_transition(
            self.repo, self.repo_id,
            hg1_manifest_path=seeded['ext'] / 'hg1_manifest.json',
            layer0_path=seeded['ext'] / 'layer0.json',
            audit_path=seeded['ext'] / 'audit.json',
            amendments_folder=self.amd_dir,
            handoff_out=seeded['ext'] / 'handoff.json',
            transition_cert_out=seeded['ext'] / 'epoch_transition.json',
        )
        tip1 = self._create_protected_release_branch('prism/verification/epoch-1', 1, self.e1_commit, self.prior_plan)
        handoff = load_json(seeded['ext'] / 'handoff.json')
        cert_bytes = (seeded['ext'] / 'epoch_transition.json').read_bytes()
        base_lineage = {
            'schema': EPOCH_LINEAGE_SCHEMA, 'from_epoch': 1, 'to_epoch': 2,
            'parent_hg2_ballot_sha256': handoff['source_ballot_sha256'],
            'parent_hg2_manifest_sha256': handoff['source_manifest_sha256'],
            'prior_frozen_commit': self.e1_commit,
            'prior_plan_sha256': digest(self.prior_plan),
            'prior_contract_sha256': digest(self.prior_contract),
            'obligation_dispositions': [{'obligation_id': 'contract:OB_PLL', 'disposition': 'not_applicable', 'prior_status': 'closed', 'rationale': 'ext clk'}],
        }
        def lookup(ep: int):
            return {'protected': True, 'name': 'prism/verification/epoch-1', 'commit': {'sha': tip1}} if ep == 1 else None
        for key in ('parent_hg2_ballot_sha256', 'parent_hg2_manifest_sha256', 'prior_frozen_commit', 'prior_plan_sha256', 'prior_contract_sha256'):
            with self.subTest(tampered=key):
                bad_lin = dict(base_lineage)
                bad_lin[key] = 'f' * len(str(bad_lin[key]))
                p2_bad = _base_plan(2, signer_sha=self.dist_fp, lineage=bad_lin)
                _git(self.repo, 'checkout', '-B', f'tr-{key}', self.e1_commit)
                c = _commit_files(self.repo, {
                    'governance/plan.json': canonical(p2_bad),
                    'governance/epoch_transition.json': cert_bytes,
                }, f'bad {key}')
                with self.assertRaisesRegex(ValueError, key):
                    verification_release.classify_ci_pr(
                        self.repo, base_sha=self.e1_commit, head_sha=c, merge_sha=c,
                        repo_id=self.repo_id, prism_frozen=False, branch_lookup=lookup,
                    )

    def test_p2_05_chip_epoch_rejects_floats_nan_duplicate_keys_and_corrupt_json(self) -> None:
        from prism_core.chip_epoch import _strict_json_object
        for label, raw in (
            ('float', b'{"x": 1.5}'),
            ('nan', b'{"x": NaN}'),
            ('dup_key', b'{"x": 1, "x": 2}'),
            ('truncated', b'{"x": '),
            ('non_obj', b'[1, 2]'),
        ):
            with self.subTest(case=label):
                doc, err = _strict_json_object(raw, 'test')
                self.assertIsNone(doc)
                self.assertTrue(err)

    def test_revocation_lock_mode_survives_restrictive_umask_077(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tpath = Path(tmp.name)
        repo = tpath / 'repo'
        repo.mkdir()
        home = tpath / 'home'
        home.mkdir(mode=0o700)
        ext = tpath / 'ext'
        ext.mkdir(mode=0o755)
        _git(repo, 'init', '-b', 'main')
        _git(repo, 'remote', 'add', 'origin', 'local/umask-chip')
        dag_b = (
            b'schema: prism.dag/v1\n'
            b'nodes:\n'
            b'  - {id: C_if, kind: Contract, ports: [spec]}\n'
            b'  - {id: C_budget, kind: Contract, ports: [W_core, total]}\n'
            b'  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
            b'  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
            b'  - {id: W_core, kind: Work, level: L3, ports: [budget], write_scope: [workspace/cells/W_core/d.txt]}\n'
            b'  - {id: A_budget_check, kind: Check, ports: []}\n'
            b'edges:\n'
            b'  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
            b'  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: W_core, to: W_core}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
            b'  - {kind: bind, from: W_core, port: budget, to: A_budget_check}\n'
        )
        budget_b = b'schema: prism.budget/v1\naxes: [power]\nchip_budget: {power: 100}\nallocations: {W_core: {power: 100}}\n'
        contract = {'schema': 'prism.contract/v1', 'pdk': {'id': 'g', 'rev': '1'}}
        plan = {
            'schema': 'prism.plan/v1', 'epoch': 1,
            'atomic_gates': {'W_core': {'recipe': 'r1', 'required_checks': ['c1'], 'budget_axes': ['power'], 'corners': ['tt'], 'oracle_cmd': 'verify/w.py'}},
            'integration_gate': {'node': 'G1_walking_skeleton', 'recipe': 'r1', 'required_checks': ['c1'], 'budget_axes': ['power'], 'corners': ['tt'], 'oracle_cmd': 'verify/w.py'},
            'subagent_tasks': {'W_core': {'write_scope': ['workspace/cells/W_core/d.txt'], 'max_attempts': 2}},
            'dag': {'integration_nodes': ['G1_walking_skeleton']},
            'budget_split': {'W_core': {'power': 100}},
        }
        e1_sha = _commit_files(repo, {
            'governance/dag.yaml': dag_b,
            'governance/budget.yaml': budget_b,
            'governance/contract.json': canonical(contract),
            'governance/plan.json': canonical(plan),
            'verify/w.py': b'print("ok")\n',
            'workspace/cells/W_core/d.txt': b'v1\n',
        }, 'e1')
        repo_id = 91099
        old_umask = os.umask(0o077)
        try:
            with patch.dict(os.environ, {'HOME': str(home)}):
                odir = home / '.local/state/prism/personal-v1' / str(repo_id)
                odir.mkdir(parents=True, mode=0o700)
                _, pub = _gen_ed25519(odir, 'signer')
                owner = {
                    'schema': personal.TRUSTFUL, 'repo': 'local/umask-chip', 'repo_id': repo_id,
                    'approver': 'alice', 'public_key': pub, 'fingerprint': personal._fingerprint(pub),
                }
                personal.store(odir / 'owner.json', owner)
                now = int(time.time())
                subj = {
                    'schema': 'prism.personal-hg1-subject/v1', 'domain': 'undine',
                    'ci': {'schema': 'prism.ci-subject/v1', 'domain': 'undine', 'repository': owner['repo'],
                           'repository_id': repo_id, 'pr': 1, 'base_sha': e1_sha, 'head_sha': e1_sha, 'merge_sha': e1_sha,
                           'engine_sha': e1_sha, 'ci_sha': e1_sha, 'run_id': 1, 'attempt': 1, 'gate': 'prism.v1-hg1/v1',
                           'node': 'hg1_skeleton', 'result_sha256': '1' * 64},
                    'hg1': {'gate_type': 'hg1_skeleton', 'epoch': 1, 'contract_sha256': digest(contract),
                            'plan_sha256': digest(plan), 'ralplan_sha256': '2' * 64, 'hg1_manifest_sha256': '3' * 64},
                    'fingerprint': owner['fingerprint'], 'pi_run_id': '00000000-0000-0000-0000-000000000001',
                    'approver': 'alice', 'verdict': 'PASS', 'work': ['W_core'], 'watchlist': [],
                }
                vote = {'schema': 'prism.personal-hg1/v1', 'issued_at': now, 'approver': 'alice', 'subject': subj,
                        'subject_sha256': digest(subj), 'sequence': 1, 'previous': None, 'decision': 'Approve',
                        'checkpoint_run_id': '00000000-0000-0000-0000-000000000002'}
                proof = {'journal_sha256': '3' * 64, 'vote': vote}
                binding = {'schema': hg1.BINDINGS[personal.TRUSTFUL], 'owner_sha256': digest(owner),
                           'nonce': '4' * 64, 'checkpoint_sha256': digest(proof)}
                personal.store(odir / 'event-00000001.json', {'recorded_at': now, 'checkpoint': proof, 'response': {'signed': vote, 'binding': binding}})
                anc = approval._anchor(repo_id, {'response': {'signed': vote}}, e1_sha)
                personal.store(odir / 'freeze-00000001.json', anc)
                out_att = ext / 'worker-att.json'
                with patch.object(approval, 'verify_oracle_freeze_locked', return_value=anc), \
                     patch.object(personal, 'history', return_value=({'response': {'signed': vote}}, [], 'frozen')), \
                     patch.object(approval, 'validate_plan', return_value=digest(plan)):
                    approval.export_freeze_attestation_locked(odir, owner, repo, e1_sha, out_att, issued_at=now)
                sib_rev = ext / approval.FREEZE_REVOCATION_FILENAME
                sib_lock = approval._revocation_lock_path(sib_rev)
                self.assertEqual(out_att.stat().st_mode & 0o777, 0o644)
                self.assertEqual(sib_rev.stat().st_mode & 0o777, 0o644)
                self.assertEqual(sib_lock.stat().st_mode & 0o777, 0o644)

                # hold_epoch_work_authority passes on 0o644 lock, rejects group/world-writable 0o666 lock.
                frozen_files = approval.Revision.at(repo, e1_sha).read_head()
                with patch.object(approval, 'validate_plan', return_value=digest(plan)):
                    with approval.hold_epoch_work_authority(
                        repo, repo_id=repo_id, freeze_attestation=out_att,
                        allow_unfrozen_dry_run=False, frozen_commit=e1_sha, work_ids=['W_core'],
                        frozen_files=frozen_files,
                    ) as (ok, err):
                        self.assertTrue(ok, err)
                        self.assertIsNone(err)
                    sib_lock.chmod(0o666)
                    with approval.hold_epoch_work_authority(
                        repo, repo_id=repo_id, freeze_attestation=out_att,
                        allow_unfrozen_dry_run=False, frozen_commit=e1_sha, work_ids=['W_core'],
                        frozen_files=frozen_files,
                    ) as (ok, err):
                        self.assertFalse(ok)
                        self.assertIn('permissions', err or '')

                # Re-running invalidation restores 0o644 on public lock while private Personal lock stays 0o600.
                approval.invalidate_freeze_attestations(odir)
                priv_rev = odir / 'revoked-attestations.json'
                priv_lock = approval._revocation_lock_path(priv_rev)
                self.assertEqual(sib_lock.stat().st_mode & 0o777, 0o644)
                self.assertEqual(priv_rev.stat().st_mode & 0o777, 0o600)
                self.assertEqual(priv_lock.stat().st_mode & 0o777, 0o600)
        finally:
            os.umask(old_umask)
