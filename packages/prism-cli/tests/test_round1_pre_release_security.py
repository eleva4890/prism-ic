"""Round 1 pre-release security regression tests (ADR-007: R1-P0-01..04, R1-P1-01..09, hardeners)."""
from __future__ import annotations

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from prism_core import chip_dag, compute_budget, evidence_graph, hg2_dossier, work_contract
from prism_core.canonical import canonical, digest
from prism_core.dag import compile_dag
from prism_core.plan import PLAN_PATH, validate_plan
from prism_runtime import approval, cli, confirmation, hg2_chip, oracle_receipts, oracle_runner, personal, review_sheet, trial_ledger, webauthn
from prism_runtime.documents import parse_dag, parse_json, parse_quantities
from prism_runtime.git_snapshot import Revision

from tests.test_r23_audit import _git, _make_chip_repo


def _run_cli(argv: list[str]) -> tuple[int, dict]:
    buf = StringIO()
    with redirect_stdout(buf):
        rc = cli.main(argv)
    return rc, json.loads(buf.getvalue())


def _fake_strict_owner(repo_id: int) -> dict:
    ident = {'rp': personal.RP, 'user_id': 'ab' * 32, 'credential': '1234'}
    return {
        **ident,
        'schema': personal.YUBIKEY,
        'repo': 'local/r1-sec',
        'repo_id': repo_id,
        'approver': 'gate-owner',
        'fingerprint': digest(ident),
    }


def _init_strict_revocation_signer(base: Path, owner: dict) -> tuple[Path, str]:
    signer_dir = base / f'strict_signer_{owner["repo_id"]}'
    signer_dir.mkdir(mode=0o700, exist_ok=True)
    (signer_dir / 'owner.json').write_bytes(canonical(owner) + b'\n')
    _, rev_pub = approval._ensure_revocation_signer(signer_dir, owner)
    return signer_dir, rev_pub


class Round1PreReleaseSecurityTests(unittest.TestCase):
    # =========================================================================
    # RC-01 (P0, Option A1) + R-A #4 (strict bool revoked)
    # =========================================================================
    def test_rc01_strict_freeze_attestation_binds_payload_and_rejects_old_bundle(self):
        with TemporaryDirectory(prefix='prism-r1-rc01-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            repo_id = 61001
            owner = _fake_strict_owner(repo_id)
            frozen_files = Revision.at(repo, head).read_head()
            nodes = compile_dag(parse_dag(frozen_files['governance/dag.yaml']))
            budget = parse_quantities(frozen_files['governance/budget.yaml'])
            plan = parse_json(frozen_files[PLAN_PATH])
            plan_sha = validate_plan(plan, nodes, budget, epoch=1)
            contract_sha = digest(parse_json(frozen_files['governance/contract.json']))
            oracle_sha = oracle_runner.oracle_tree_digest(frozen_files)
            hg1_sha, ral_sha = '1' * 64, '2' * 64

            subject = {
                'ci': {'merge_sha': head, 'repository_id': repo_id},
                'work': ['W_digital'],
                'hg1': {
                    'epoch': 1,
                    'contract_sha256': contract_sha,
                    'plan_sha256': plan_sha,
                    'oracle_tree_sha256': oracle_sha,
                    'hg1_manifest_sha256': hg1_sha,
                    'ralplan_sha256': ral_sha,
                },
            }
            signed_vote = {'decision': 'Approve', 'sequence': 1, 'subject': subject}
            bundle = {'signed': signed_vote, 'assertion': {'mock': True}}
            payload = {
                'schema': approval.FREEZE_ATTESTATION_SCHEMA,
                'repository_id': repo_id,
                'repository': owner['repo'],
                'epoch': 1,
                'sequence': 1,
                'merged_sha': head,
                'contract_sha256': contract_sha,
                'plan_sha256': plan_sha,
                'oracle_tree_sha256': oracle_sha,
                'hg1_manifest_sha256': hg1_sha,
                'ralplan_sha256': ral_sha,
                'subject_sha256': digest(subject),
                'decision_sha256': digest(signed_vote),
                'work': ['W_digital'],
                'work_scopes': {'W_digital': list(plan['subagent_tasks']['W_digital']['write_scope'])},
                'approval_mode': 'strict',
                'issued_at': 1700000000,
                'expires_at': 1700003600,
                'owner_public': owner,
            }
            payload_sha = digest(payload)
            bundle_sha = digest(bundle)
            signer_dir, rev_pub_key = _init_strict_revocation_signer(base, owner)
            expected_challenge = approval.strict_freeze_attestation_challenge(
                owner, payload_sha, bundle_sha, revocation_public_key=rev_pub_key,
            )

            def _fake_verify_freeze(own, chal, assertion):
                if assertion.get('bound_challenge') != chal.hex():
                    raise ValueError('strict WebAuthn assertion challenge mismatch')

            att_path = base / 'strict_att.json'
            approval.ensure_revocation_list(
                att_path.parent / approval.FREEZE_REVOCATION_FILENAME,
                signer_folder=signer_dir, signer_owner=owner,
            )
            valid_doc = {
                'schema': approval.FREEZE_ATTESTATION_SCHEMA,
                'revoked': False,
                'payload': payload,
                'payload_sha256': payload_sha,
                'proof': {
                    'kind': 'strict_webauthn_attestation',
                    'decision_bundle': bundle,
                    'attestation_assertion': {'bound_challenge': expected_challenge.hex()},
                    'revocation_public_key': rev_pub_key,
                },
            }

            def _write(doc: dict) -> None:
                att_path.write_bytes(canonical(doc) + b'\n')
                os.chmod(att_path, 0o644)

            with (
                patch.object(personal, 'signed_ballot', return_value=None),
                patch.object(webauthn, 'verify_freeze_attestation', side_effect=_fake_verify_freeze),
            ):
                # Normal control: properly WebAuthn-bound strict attestation succeeds
                _write(valid_doc)
                verified = approval.verify_freeze_attestation(
                    repo, att_path, repo_id=repo_id, merged=head, work_id='W_digital', now=1700000100,
                )
                self.assertEqual(verified['approval_mode'], 'strict')
                self.assertEqual(verified['work'], ['W_digital'])

                # 1. Legacy unsigned strict_webauthn_decision_bundle MUST be rejected
                legacy = deepcopy(valid_doc)
                legacy['proof'] = {'kind': 'strict_webauthn_decision_bundle', 'decision_bundle': bundle}
                _write(legacy)
                with self.assertRaisesRegex(ValueError, 'strict_webauthn_attestation'):
                    approval.verify_freeze_attestation(
                        repo, att_path, repo_id=repo_id, merged=head, work_id='W_digital', now=1700000100,
                    )

                # 2. Tampering expires_at while keeping old attestation_assertion MUST fail WebAuthn challenge check
                tampered_exp = deepcopy(valid_doc)
                tampered_exp['payload']['expires_at'] = 1900000000
                tampered_exp['payload_sha256'] = digest(tampered_exp['payload'])
                _write(tampered_exp)
                with self.assertRaisesRegex(ValueError, 'challenge mismatch'):
                    approval.verify_freeze_attestation(
                        repo, att_path, repo_id=repo_id, merged=head, work_id='W_digital', now=1700000100,
                    )

                # 3. Tampering work list in payload even with re-bound assertion fails signed_vote cross-check
                tampered_work = deepcopy(valid_doc)
                tampered_work['payload']['work'] = ['W_digital', 'W_extra']
                tampered_work['payload']['work_scopes']['W_extra'] = ['workspace/cells/W_extra']
                tampered_work['payload_sha256'] = digest(tampered_work['payload'])
                tampered_work['proof']['attestation_assertion'] = {
                    'bound_challenge': approval.strict_freeze_attestation_challenge(
                        owner, tampered_work['payload_sha256'], bundle_sha, revocation_public_key=rev_pub_key,
                    ).hex(),
                }
                _write(tampered_work)
                with self.assertRaisesRegex(ValueError, 'signed work list mismatch'):
                    approval.verify_freeze_attestation(
                        repo, att_path, repo_id=repo_id, merged=head, work_id='W_digital', now=1700000100,
                    )

                # 4. R-A #4: non-boolean revoked flag MUST be rejected fail-closed
                for bad_rev in (0, 1, 'false', None, []):
                    bad_doc = deepcopy(valid_doc)
                    bad_doc['revoked'] = bad_rev
                    _write(bad_doc)
                    with self.subTest(revoked=bad_rev), self.assertRaisesRegex(ValueError, 'revoked flag'):
                        approval.verify_freeze_attestation(
                            repo, att_path, repo_id=repo_id, merged=head, work_id='W_digital', now=1700000100,
                        )

    # =========================================================================
    # RC-08 (P1) + P1-01 isolation: revoke invalidates pre-existing copies
    # =========================================================================
    def test_rc08_freeze_revocation_blocks_preexisting_copy_without_personal_access(self):
        with TemporaryDirectory(prefix='prism-r1-rc08-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            repo_id = 61008
            engine_sha, ci_sha = 'a' * 40, 'b' * 40

            att_dir = base / 'att_dir'
            att_dir.mkdir(mode=0o755)
            tracked = att_dir / 'tracked.json'
            same_dir_copy = att_dir / 'preexisting_copy.json'
            other_dir = base / 'other_dir'
            other_dir.mkdir(mode=0o755)
            other_dir_copy = other_dir / 'external_copy.json'
            central_rev = base / 'central_revocations.json'

            env_patch = {'HOME': str(fake_home), 'PRISM_FREEZE_REVOCATIONS': str(central_rev)}
            with patch.dict(os.environ, env_patch):
                personal.register_owner(
                    repo,
                    {'schema': personal.TRUSTFUL, 'repo': 'local/r1-rc08', 'repo_id': repo_id, 'approver': 'gate-admin'},
                    mode='chip',
                )
                folder = personal.directory(repo, repo_id)
                owner = json.loads((folder / 'owner.json').read_text(encoding='utf-8'))

                def _sign(own, ch):
                    proc = subprocess.run(
                        [personal.KEYGEN, '-q', '-Y', 'sign', '-f', 'signer', '-n', personal.TRUSTFUL_NAMESPACE],
                        cwd=folder, env=personal.KEY_ENV, input=ch, capture_output=True, check=True,
                    )
                    return proc.stdout.decode('ascii')

                files_h = Revision.at(repo, head).read_head()
                nodes_h = compile_dag(parse_dag(files_h['governance/dag.yaml']))
                budget_h = parse_quantities(files_h['governance/budget.yaml'])
                plan_h = parse_json(files_h[PLAN_PATH])
                plan_sha_h = validate_plan(plan_h, nodes_h, budget_h, epoch=1)
                contract_h = parse_json(files_h['governance/contract.json'])
                l1 = {
                    'commit_sha': head,
                    'oracle_tree_sha256': oracle_runner.oracle_tree_digest(files_h),
                    'measurement': {'blockers': [], 'recipe': 'l1/v1'},
                }
                l1['measurement_sha256'] = digest(l1['measurement'])
                l1_p = base / 'l1.json'
                l1_p.write_bytes(canonical(l1))
                plan_p = base / 'plan.json'
                plan_p.write_bytes(canonical(plan_h))
                hg1_m = {
                    'schema': 'prism.hg1-manifest/v1', 'project': 'r1-rc08', 'epoch': 1,
                    'commit_sha': head, 'plan_sha256': plan_sha_h,
                }
                hg1_p = base / 'hg1.json'
                hg1_p.write_bytes(canonical(hg1_m))
                subject = {
                    'schema': 'prism.personal-hg1-subject/v1', 'domain': 'undine',
                    'ci': {
                        'schema': 'prism.ci-subject/v1', 'domain': 'undine',
                        'repository': owner['repo'], 'repository_id': repo_id,
                        'pr': 1, 'base_sha': head, 'head_sha': head, 'merge_sha': head,
                        'engine_sha': engine_sha, 'ci_sha': ci_sha,
                        'run_id': 1, 'attempt': 1, 'gate': 'prism.v1-hg1/v1',
                        'node': 'hg1_skeleton', 'result_sha256': digest(l1),
                    },
                    'hg1': {
                        'gate_type': 'hg1_skeleton', 'epoch': 1,
                        'contract_sha256': digest(contract_h),
                        'plan_sha256': plan_sha_h,
                        'oracle_tree_sha256': l1['oracle_tree_sha256'],
                        'l1_measurement_sha256': l1['measurement_sha256'],
                        'snapshot_sha256': '3' * 64,
                        'ralplan_sha256': digest(plan_h),
                        'hg1_manifest_sha256': digest(hg1_m),
                        'interview_skipped': False,
                        'interview_skip_acknowledged': False,
                        'recipe': 'l1/v1',
                    },
                    'work': ['W_digital'], 'pi_run_id': '11111111-1111-1111-1111-111111111111',
                    'verdict': 'PASS', 'watchlist': [],
                    'approver': owner['approver'], 'fingerprint': owner['fingerprint'],
                }
                with patch.object(
                    confirmation, '_v1_subject',
                    return_value=(subject, l1, digest(hg1_m), 'rc08 test'),
                ):
                    confirmation.confirm_v1_trustful(
                        repo, repo_id, base, engine_sha, ci_sha, l1_p, 'Approve',
                        ralplan_path=plan_p, hg1_manifest_path=hg1_p,
                        prompt=lambda _: {'confirm': True, 'feedback': {}},
                        authenticate=_sign,
                    )
                approval.activate_v1_freeze(repo, repo_id, head, freeze_attestation_out=tracked)
                shutil.copyfile(tracked, same_dir_copy)
                shutil.copyfile(tracked, other_dir_copy)
                os.chmod(same_dir_copy, 0o644)
                os.chmod(other_dir_copy, 0o644)

                # Before revoke: all 3 copies verify cleanly WITHOUT touching personal.directory!
                with patch.object(personal, 'directory', side_effect=AssertionError('Worker accessed Personal')):
                    for p in (tracked, same_dir_copy, other_dir_copy):
                        res = approval.verify_freeze_attestation(
                            repo, p, repo_id=repo_id, merged=head, work_id='W_digital',
                        )
                        self.assertEqual(res['epoch'], 1)

                # Gate revokes HG1 attestations
                approval.invalidate_freeze_attestations(folder)

                # After revoke: tracked, same-dir copy, AND external-dir copy (via central revocation list)
                # ALL fail with 'revoked' WITHOUT accessing personal.directory!
                with patch.object(personal, 'directory', side_effect=AssertionError('Worker accessed Personal')):
                    for label, p in (
                        ('tracked', tracked),
                        ('same_dir_copy', same_dir_copy),
                        ('other_dir_copy', other_dir_copy),
                    ):
                        with self.subTest(copy=label), self.assertRaisesRegex(ValueError, 'revoked'):
                            approval.verify_freeze_attestation(
                                repo, p, repo_id=repo_id, merged=head, work_id='W_digital',
                            )

    # =========================================================================
    # RB-01 (P0): Mixed-signal top integration MUST NOT pass with absent coverage
    # =========================================================================
    def test_rb01_mixed_signal_top_integration_requires_explicit_coverage_evidence(self):
        base_manifest = {
            'project': 'rb01-mixed',
            'candidate_id': 'cand_rb01',
            'parent_hg1': {'epoch': 1, 'manifest_sha256': '1' * 64},
            'layer0_ci': {
                'all_can_tapeout': True,
                'hg1_freeze_intact': True,
                'nodes': [
                    {'id': 'W_analog', 'node_type': 'AnalogLayout', 'can_tapeout': True, 'drc': 'PASS', 'lvs': 'PASS'},
                    {'id': 'W_digital', 'node_type': 'DigitalRTL', 'can_tapeout': True, 'drc': 'PASS', 'lvs': 'PASS'},
                    {'id': 'I_top', 'node_type': 'Integration', 'can_tapeout': True, 'drc': 'PASS', 'lvs': 'PASS'},
                ],
                'must_checks': [],
                'budget_accounting': {
                    'hard_cap_usd_cents': 1000, 'spent_usd_cents': 100,
                    'max_cpu_minutes': 120, 'spent_cpu_minutes': 10,
                    'attempts_used': 1, 'max_attempts': 4, 'usage_verified': True,
                },
            },
            'layer1_reviewer': {'model_id': 'openai-codex/gpt-6.3-astra:high', 'verdict': 'PASS_TO_HUMAN', 'p0_count': 0},
        }
        audit = {
            'schema': 'prism.hg2-reviewer-audit/v1',
            'candidate_id': 'cand_rb01',
            'reviewer_model': 'openai-codex/gpt-6.3-astra:high',
            'verdict': 'PASS_TO_HUMAN',
            'integrity_checks': {
                'hg1_oracle_intact': True, 'test_conditions_valid': True,
                'physical_sanity_ok': True, 'no_margin_cliff': True,
            },
            'findings': [], 'waivers': [], 'recommendation': 'APPROVE_TAPEOUT', 'rationale': 'ok',
        }
        # Absent covered_works AND absent integration_policy MUST be blocked as Pending Check!
        blocked = review_sheet.evaluate_signoff_ssot(base_manifest, audit)
        self.assertFalse(blocked['tapeout_allowed'])
        self.assertEqual(blocked['overall_status'], 'TAPEOUT_BLOCKED')
        pnd = [p for p in blocked['pending_checks'] if p['id'] == 'PND-TOP-MIXED-SIGNAL']
        self.assertEqual(len(pnd), 1)
        self.assertIn('依存被覆証跡', pnd[0]['summary'])

        # Control: explicit full coverage passes cleanly
        good = deepcopy(base_manifest)
        good['layer0_ci']['nodes'][2]['covered_works'] = ['W_analog', 'W_digital']
        ok = review_sheet.evaluate_signoff_ssot(good, audit)
        self.assertTrue(ok['tapeout_allowed'], ok['headline_reason'])
        self.assertEqual(ok['overall_status'], 'READY_FOR_SIGNOFF')

    # =========================================================================
    # RC-02 (P0) + CLUE-08: Contradictory must_checks & hg2-decision rebuild check
    # =========================================================================
    def test_rc02_contradictory_must_check_and_hg2_decision_deterministic_rebuild(self):
        with TemporaryDirectory(prefix='prism-r1-rc02-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            art_dir = base / 'arts'
            dag_rep = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=art_dir)
            dag_rep['freeze_verified'] = True
            dag_p, hg1_p = base / 'dag.json', base / 'hg1.json'
            dag_p.write_bytes(canonical(dag_rep))
            hg1_p.write_bytes(canonical({
                'schema': 'prism.hg1-manifest/v1', 'project': 'r1-rc02', 'epoch': 1,
                'commit_sha': head, 'plan_sha256': dag_rep['plan_sha256'],
            }))
            l0_p = base / 'layer0.json'
            l0_res = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir,
                spent_usd_cents=0, spent_cpu_minutes=0, output_path=l0_p,
            )
            self.assertTrue(l0_res['all_can_tapeout'])

            # 1. validate_layer0 rejects passed=True paired with FAIL / Missing / UNVERIFIED text
            for fld, bad_val in (
                ('worst_measured', 'FAIL'),
                ('worst_measured', 'Missing'),
                ('margin', 'FAIL (Missing)'),
                ('margin', 'UNVERIFIED'),
            ):
                bad_l0 = deepcopy(l0_res['layer0'])
                bad_l0['must_checks'][0][fld] = bad_val
                bad_l0['must_checks'][0]['passed'] = True
                with self.subTest(field=fld, val=bad_val), self.assertRaisesRegex(
                    ValueError, 'failing/unverified measurement or margin',
                ):
                    hg2_dossier.validate_layer0(bad_l0)

            # Negative numeric margin (e.g. '-0.62 C') remains valid when passed=True
            neg_margin_l0 = deepcopy(l0_res['layer0'])
            neg_margin_l0['must_checks'][0]['margin'] = '-0.62 C'
            self.assertTrue(hg2_dossier.validate_layer0(neg_margin_l0))

            # 2. hg2-decision deterministic Layer-0 rebuild check rejects forged layer0.json
            audit_doc = {
                'schema': 'prism.hg2-reviewer-audit/v1',
                'candidate_id': l0_res['layer0']['candidate_id'],
                'reviewer_model': 'openai-codex/gpt-6.3-astra:high',
                'verdict': 'PASS_TO_HUMAN',
                'integrity_checks': {
                    'hg1_oracle_intact': True, 'test_conditions_valid': True,
                    'physical_sanity_ok': True, 'no_margin_cliff': True,
                },
                'findings': [], 'waivers': [], 'recommendation': 'APPROVE_TAPEOUT', 'rationale': 'ok',
            }
            audit_p = base / 'audit.json'
            audit_p.write_bytes(canonical(audit_doc))
            models_p = base / 'models.json'
            models_p.write_bytes(canonical(info['prism']))
            m_doc = hg2_dossier.build_manifest(l0_res['layer0'], audit_doc, info['prism']['models'])
            m_p = base / 'hg2_manifest.json'
            m_p.write_bytes(canonical(m_doc))

            # Control: genuine layer0 matches deterministic rebuild from dag_report + hg1_manifest
            owner = _fake_strict_owner(61002)
            folder = base / 'personal_folder'
            folder.mkdir(mode=0o700)
            freeze_anchor = {
                'schema': 'prism.personal-freeze/v1',
                'epoch': 1,
                'merged_sha': head,
                'plan_sha256': dag_rep['plan_sha256'],
                'work': ['W_digital'],
            }
            with (
                patch.object(hg2_chip.release, 'verify_local', return_value=None),
                patch.object(
                    hg2_chip.approval, 'verify_oracle_freeze_locked',
                    return_value=freeze_anchor,
                ),
                patch.object(
                    hg2_chip.personal, 'history',
                    return_value=(
                        {'checkpoint': True, 'response': {'signed': {'decision': 'Approve', 'subject': {'ci': {'merge_sha': head}}}}},
                        [],
                        'frozen',
                    ),
                ),
            ):
                fresh_ctx = {'frozen_commit': head, 'candidate_commit': head, 'fresh_l0': l0_res['layer0']}
                with patch.object(hg2_chip, '_execute_fresh_verification', return_value=fresh_ctx):
                    bound = hg2_chip._rebuild_and_bind(
                        root=repo, folder=folder, owner=owner, repo_id=61002,
                        engine_root=base, engine_sha='a' * 40, ci_sha='b' * 40,
                        layer0_path=l0_p, audit_path=audit_p, models_path=models_p, hg2_manifest_path=m_p,
                        artifacts_dir=art_dir, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    )
                    self.assertEqual(bound['subject']['candidate_id'], l0_res['layer0']['candidate_id'])

                    # Forged layer0 with altered worst_measured (still passes validate_layer0 alone!) MUST fail rebuild bind!
                    forged_l0 = deepcopy(l0_res['layer0'])
                    forged_l0['must_checks'][3]['worst_measured'] = '1'
                    forged_l0_p = base / 'forged_layer0.json'
                    forged_l0_p.write_bytes(canonical(forged_l0))
                    forged_m = hg2_dossier.build_manifest(forged_l0, audit_doc, info['prism']['models'])
                    forged_m_p = base / 'forged_manifest.json'
                    forged_m_p.write_bytes(canonical(forged_m))
                    with self.assertRaisesRegex(ValueError, 'does not match deterministic rebuild from dag_report'):
                        hg2_chip._rebuild_and_bind(
                            root=repo, folder=folder, owner=owner, repo_id=61002,
                            engine_root=base, engine_sha='a' * 40, ci_sha='b' * 40,
                            layer0_path=forged_l0_p, audit_path=audit_p, models_path=models_p, hg2_manifest_path=forged_m_p,
                            artifacts_dir=art_dir, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                        )

    # =========================================================================
    # RA-01 / RB-05 / RC-03 (P0/P1): Non-zero budget defaults & monotonic inheritance
    # =========================================================================
    def test_ra01_rb05_rc03_omitted_budget_and_dag_hard_stop_block_hg2_layer0(self):
        with TemporaryDirectory(prefix='prism-r1-budget-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            art_dir = base / 'arts'
            dag_rep = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=art_dir)
            dag_rep['freeze_verified'] = True
            dag_p, hg1_p = base / 'dag.json', base / 'hg1.json'
            dag_p.write_bytes(canonical(dag_rep))
            hg1_p.write_bytes(canonical({
                'schema': 'prism.hg1-manifest/v1', 'project': 'r1-budget', 'epoch': 1,
                'commit_sha': head, 'plan_sha256': dag_rep['plan_sha256'],
            }))

            # 1. RC-03: Omitting --spent-usd-cents / --spent-cpu-minutes on CLI fails closed (NEVER defaults to 0!)
            rc_omit, out_omit = _run_cli([
                'hg2-layer0', '--root', str(repo), '--dag-report', str(dag_p),
                '--hg1-manifest', str(hg1_p), '--artifacts-dir', str(art_dir), '--json',
            ])
            self.assertEqual(rc_omit, 1)
            self.assertFalse(out_omit['all_can_tapeout'])
            self.assertIs(out_omit['layer0']['budget_accounting']['usage_verified'], False)
            self.assertTrue(any('compute_budget_unverified' in b for b in out_omit['hard_blockers']))

            # 2. RA-01: dag_report recording hard_stop=True blocks Layer-0 even when caller supplies 0 usage
            stopped_rep = deepcopy(dag_rep)
            stopped_rep['compute_budget_status'] = {
                'schema': compute_budget.STATUS_SCHEMA, 'status': 'STOP', 'hard_stop': True,
                'usage_verified': True,
                'usage': {'spent_cpu_ms': 10_000_000, 'spent_cpu_minutes': 167, 'spent_usd_cents': 0, 'attempts_used': 1},
                'violations': ['compute_budget_exceeded:cpu_minutes (167 > 120)'],
            }
            stopped_p = base / 'stopped_dag.json'
            stopped_p.write_bytes(canonical(stopped_rep))
            rc_stop, out_stop = _run_cli([
                'hg2-layer0', '--root', str(repo), '--dag-report', str(stopped_p),
                '--hg1-manifest', str(hg1_p), '--artifacts-dir', str(art_dir),
                '--spent-usd-cents', '0', '--spent-cpu-minutes', '0', '--json',
            ])
            self.assertEqual(rc_stop, 1)
            self.assertFalse(out_stop['all_can_tapeout'])
            self.assertTrue(any('compute_budget_exceeded:budget_stopped' in b for b in out_stop['hard_blockers']))
            self.assertGreaterEqual(out_stop['layer0']['budget_accounting']['spent_cpu_minutes'], 167)

            # 3. RB-05: --budget-ledger cumulative usage monotonically overrides lower CLI usage
            bl_path = base / 'budget.json'
            bl_doc = compute_budget.build_accounting_document(
                epoch=1, spent_cpu_ms=150 * 60_000, attempts_used=1,
                attempts_by_work={'W_digital': 1}, spent_usd_cents=50, spent_tokens=100,
            )
            bl_path.write_bytes(canonical(bl_doc) + b'\n')
            rc_bl, out_bl = _run_cli([
                'hg2-layer0', '--root', str(repo), '--dag-report', str(dag_p),
                '--hg1-manifest', str(hg1_p), '--artifacts-dir', str(art_dir),
                '--budget-ledger', str(bl_path),
                '--spent-usd-cents', '0', '--spent-cpu-minutes', '0', '--json',
            ])
            self.assertEqual(rc_bl, 1)
            self.assertFalse(out_bl['all_can_tapeout'])
            self.assertTrue(any('compute_budget_exceeded:cpu_minutes (150 > 120)' in b for b in out_bl['hard_blockers']))

    # =========================================================================
    # RA-02 (P1): evaluate_compute_budget_compliance requires usage_verified & tokens
    # =========================================================================
    def test_ra02_evaluate_compute_budget_compliance_requires_usage_verified_and_tokens(self):
        base_acct = {
            'hard_cap_usd_cents': 1000,
            'spent_usd_cents': 100,
            'max_cpu_minutes': 120,
            'spent_cpu_minutes': 10,
            'attempts_used': 1,
            'max_attempts': 4,
        }
        # Missing usage_verified fails closed
        v_missing = compute_budget.evaluate_compute_budget_compliance(dict(base_acct))
        self.assertEqual(v_missing, ['compute_budget_unverified: budget.usage_verified is missing'])
        # Invalid type still raises ValueError even when usage_verified is missing!
        with self.assertRaisesRegex(ValueError, 'spent_cpu_minutes'):
            compute_budget.evaluate_compute_budget_compliance({**base_acct, 'spent_cpu_minutes': -1})
        # max_tokens without spent_tokens fails closed
        v_tok = compute_budget.evaluate_compute_budget_compliance({**base_acct, 'usage_verified': True, 'max_tokens': 5000})
        self.assertEqual(v_tok, ['compute_budget_unverified: budget.spent_tokens missing while max_tokens is set'])
        # Control: usage_verified=True + spent_tokens within cap passes
        self.assertEqual(
            compute_budget.evaluate_compute_budget_compliance(
                {**base_acct, 'usage_verified': True, 'max_tokens': 5000, 'spent_tokens': 4999},
            ),
            [],
        )

    # =========================================================================
    # RA-03 (P1): Sandbox overlay MUST NOT resurrect candidate-deleted in-scope files
    # =========================================================================
    def test_ra03_sandbox_overlay_does_not_resurrect_candidate_deleted_files(self):
        with TemporaryDirectory(prefix='prism-r1-ra03-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            _make_chip_repo(repo, emit_artifacts=False, with_integration=False)
            # Add obsolete.v explicitly inside W_digital write_scope
            plan_p = repo / PLAN_PATH
            plan_doc = json.loads(plan_p.read_text(encoding='utf-8'))
            plan_doc['subagent_tasks']['W_digital']['write_scope'] = [
                'workspace/cells/W_digital/rtl/core.v',
                'workspace/cells/W_digital/rtl/obsolete.v',
                'workspace/cells/W_digital/design.json',
            ]
            plan_p.write_bytes(canonical(plan_doc) + b'\n')
            dag_p = repo / 'governance/dag.yaml'
            dag_p.write_text(
                dag_p.read_text(encoding='utf-8').replace(
                    '      - workspace/cells/W_digital/rtl/core.v\n',
                    '      - workspace/cells/W_digital/rtl/core.v\n      - workspace/cells/W_digital/rtl/obsolete.v\n',
                ),
                encoding='utf-8',
            )
            obsolete = repo / 'workspace/cells/W_digital/rtl/obsolete.v'
            obsolete.write_text('// stale file in frozen commit\n', encoding='utf-8')
            # Oracle fails if obsolete.v is still visible!
            work_py = repo / 'verify/run_work.py'
            work_py.write_text(
                'import json\nfrom pathlib import Path\n'
                'stale_seen = Path("workspace/cells/W_digital/rtl/obsolete.v").exists()\n'
                'core_ok = "module core" in Path("workspace/cells/W_digital/rtl/core.v").read_text(encoding="utf-8")\n'
                'ok = core_ok and (not stale_seen)\n'
                'print(json.dumps({"schema": "prism.work-measurement/v1", "work": "W_digital", "recipe": "dig/v1", '
                '"corners": ["tt"], "checks": {"func_tb": "Pass" if ok else "Fail", '
                '"drc_clean": "Pass" if ok else "Fail", "lvs_clean": "Pass" if ok else "Fail"}, '
                '"metrics": {"stale_seen": int(stale_seen)}, "budget_usage": {"area_um2": 100, "idd_ua": 10}, "artifacts": {}}))\n',
                encoding='utf-8',
            )
            _git(repo, 'add', '.')
            _git(repo, 'commit', '-q', '-m', 'freeze with obsolete.v')
            frozen_head = _git(repo, 'rev-parse', 'HEAD')

            # Frozen head itself sees obsolete.v -> Fail
            res_frozen = oracle_runner.run_work_oracle(repo, frozen_head, frozen_head, 'W_digital', allow_unfrozen_dry_run=True)
            self.assertEqual(res_frozen['gate']['result'], 'Fail')
            self.assertEqual(res_frozen['measurement']['metrics']['stale_seen'], 1)

            # Candidate deletes obsolete.v -> sandbox MUST NOT resurrect it from frozen_head!
            obsolete.unlink()
            _git(repo, 'add', '-A')
            _git(repo, 'commit', '-q', '-m', 'delete obsolete.v')
            cand_head = _git(repo, 'rev-parse', 'HEAD')
            res_cand = oracle_runner.run_work_oracle(repo, frozen_head, cand_head, 'W_digital', allow_unfrozen_dry_run=True)
            self.assertEqual(res_cand['gate']['result'], 'Pass', res_cand)
            self.assertEqual(res_cand['measurement']['metrics']['stale_seen'], 0)

    # =========================================================================
    # RA-04 / RB-03 / RB-04 / RB-07 (P1): Unified completion verdict & CLI exits
    # =========================================================================
    def test_ra04_rb03_rb04_rb07_unified_dag_completion_and_cli_exit_codes(self):
        # 1. Core evaluate_dag_completion == Runtime evaluate_pr_ci_work_verdict on every failing condition
        base_run = {
            'failed_works': {},
            'dag_status': {
                'nodes': {
                    'W_digital': {'status': 'Valid', 'kind': 'Work'},
                    'A_budget_check': {'status': 'Valid', 'verdict': 'Pass', 'reasons': []},
                    'I_top': {'status': 'Valid', 'kind': 'Integration'},
                },
            },
            'integration_results': {
                'I_top': {
                    'gate': {'result': 'Pass'},
                    'measurement': {'schema': 'prism.integration-measurement/v1', 'node': 'I_top', 'checks': {'drc': 'Pass'}},
                },
            },
            'compute_budget_status': {'status': 'OK', 'hard_stop': False},
        }
        self.assertIs(chip_dag.evaluate_dag_completion(base_run)['passed'], True)
        self.assertIs(oracle_receipts.evaluate_pr_ci_work_verdict(base_run)[0], True)

        for label, mutate, check_fn in (
            ('budget_check_fail', lambda d: d['dag_status']['nodes']['A_budget_check'].update(verdict='Fail'),
             lambda c, _e: c['budget_ok'] is False),
            ('integration_not_valid', lambda d: d['dag_status']['nodes']['I_top'].update(status='Unverified'),
             lambda c, e: c['unverified_integrations'] == ['I_top'] and e.get('unverified_integrations') == ['I_top']),
            ('compute_hard_stop', lambda d: d['compute_budget_status'].update(hard_stop=True, status='STOP'),
             lambda c, e: c['compute_budget_stopped'] is True and 'budget_stopped' in (e.get('stop_reasons') or [])),
        ):
            case = deepcopy(base_run)
            mutate(case)
            with self.subTest(case=label):
                c_ver = chip_dag.evaluate_dag_completion(case)
                r_ok, r_extra = oracle_receipts.evaluate_pr_ci_work_verdict(case)
                self.assertIs(c_ver['passed'], False)
                self.assertIs(r_ok, False)
                self.assertTrue(check_fn(c_ver, r_extra), (c_ver, r_extra))

        # 2. RB-04 & RB-07: oracle-work --budget-ledger returns exit 2 on hard_stop
        with TemporaryDirectory(prefix='prism-r1-rb04-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=False)
            head = info['head']
            bl_path = base / 'budget_ledger.json'
            bl_doc = compute_budget.build_accounting_document(
                epoch=1, spent_cpu_ms=0, attempts_used=4,
                attempts_by_work={'W_digital': 4}, spent_usd_cents=0, spent_tokens=0,
            )
            bl_path.write_bytes(canonical(bl_doc) + b'\n')
            rc_w, out_w = _run_cli([
                'oracle-work', '--root', str(repo), '--frozen', head, '--candidate', head,
                '--work', 'W_digital', '--budget-ledger', str(bl_path),
                '--dry-run', '--json',
            ])
            self.assertEqual(rc_w, 2, out_w)
            self.assertIn('compute_budget_exceeded:attempts', out_w.get('error', ''))

            # oracle-dag --budget-ledger ALSO returns non-zero when hard_stop occurs
            rc_d, out_d = _run_cli([
                'oracle-dag', '--root', str(repo), '--frozen', head, '--candidate', head,
                '--budget-ledger', str(bl_path), '--dry-run', '--json',
            ])
            self.assertEqual(rc_d, 2, out_d)
            self.assertTrue(out_d['compute_budget_status']['hard_stop'])

    # =========================================================================
    # RB-02 (P1): Ambiguous multi-integration without integration_gate.node fails closed
    # =========================================================================
    def test_rb02_ambiguous_multi_integration_without_explicit_gate_node_fails_closed(self):
        ambig_plan = {
            'dag': {'work_nodes': ['W_a'], 'integration_nodes': ['I_sub', 'I_top']},
            'integration_gate': {'required_checks': ['top_lvs'], 'corners': ['tt']},
        }
        with self.assertRaisesRegex(ValueError, 'ambiguous top integration node'):
            work_contract.resolve_top_integration_node(ambig_plan, require_unambiguous=True)

        explicit_plan = deepcopy(ambig_plan)
        explicit_plan['integration_gate']['node'] = 'I_top'
        self.assertEqual(work_contract.resolve_top_integration_node(explicit_plan, require_unambiguous=True), 'I_top')

    # =========================================================================
    # RB-06 / RC-04 / RC-05 / CLUE-03 / R-B schema: Receipt freshness & integrity
    # =========================================================================
    def test_rb06_rc04_rc05_clue03_receipt_freshness_toolchain_rules_schema_and_archives(self):
        with TemporaryDirectory(prefix='prism-r1-rcpt-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True, with_integration=True)
            head = info['head']
            rec1 = base / 'r1.json'
            rec2 = base / 'r2.json'
            art1 = base / 'art1'

            oracle_runner.run_chip_dag(
                repo, head, head, allow_unfrozen_dry_run=True,
                receipts_out=rec1, artifacts_out=art1,
            )
            # RB-06: Chained reuse (--receipts-in r1 --receipts-out r2) preserves archived_artifacts!
            rep2 = oracle_runner.run_chip_dag(
                repo, head, head, allow_unfrozen_dry_run=True,
                receipts_in=rec1, receipts_out=rec2,
            )
            self.assertEqual(rep2['executed_works'], [])
            self.assertEqual(rep2['reused_works'], ['W_digital'])
            r2_doc = json.loads(rec2.read_text(encoding='utf-8'))
            self.assertTrue(r2_doc['archived_artifacts']['W_digital']['files'])
            self.assertTrue(r2_doc['archived_artifacts']['I_top']['files'])

            # CLUE-03: Old-engine receipt missing '@rules' in recorded_inputs is rejected as Stale!
            old_rules_doc = json.loads(rec1.read_text(encoding='utf-8'))
            w_rec = old_rules_doc['receipts']['W_digital']['receipt']
            self.assertEqual(w_rec['recorded_inputs'].get('@rules'), chip_dag.RECEIPT_RULE_DIGEST)
            w_rec['recorded_inputs'] = {k: v for k, v in w_rec['recorded_inputs'].items() if k != '@rules'}
            old_rules_doc['receipts']['W_digital']['receipt_sha256'] = digest(w_rec)
            old_rules_p = base / 'old_rules.json'
            old_rules_p.write_bytes(canonical(old_rules_doc))
            rep_old = oracle_runner.run_chip_dag(
                repo, head, head, allow_unfrozen_dry_run=True,
                receipts_in=old_rules_p, status_only=True,
            )
            self.assertEqual(rep_old['dag_status']['nodes']['W_digital']['status'], 'Stale')
            self.assertIn('bind_changed:@rules', rep_old['dag_status']['nodes']['W_digital']['reasons'])

            # R-B: Receipt with wrong schema is marked Stale (schema_mismatch)
            bad_schema_doc = json.loads(rec1.read_text(encoding='utf-8'))
            bw_rec = bad_schema_doc['receipts']['W_digital']['receipt']
            bw_rec['schema'] = 'prism.forged-receipt/v0'
            bad_schema_doc['receipts']['W_digital']['receipt_sha256'] = digest(bw_rec)
            bad_schema_p = base / 'bad_schema.json'
            bad_schema_p.write_bytes(canonical(bad_schema_doc))
            rep_bad_schema = oracle_runner.run_chip_dag(
                repo, head, head, allow_unfrozen_dry_run=True,
                receipts_in=bad_schema_p, status_only=True,
            )
            self.assertEqual(rep_bad_schema['dag_status']['nodes']['W_digital']['status'], 'Stale')
            self.assertIn('schema_mismatch', rep_bad_schema['dag_status']['nodes']['W_digital']['reasons'])

            # RC-05: Receipt with stale toolchain_provenance against active toolchain_env is NOT reused!
            tc_env = {
                'pdk_id': 'sky130A',
                'pdk_revision': '9' * 40,
                'tools': {'ngspice': {'version': '42'}},
            }
            stale_tc_doc = json.loads(rec1.read_text(encoding='utf-8'))
            tw_rec = stale_tc_doc['receipts']['W_digital']['receipt']
            tw_rec['measurement']['toolchain_provenance'] = {
                'pdk_id': 'sky130A',
                'pdk_revision': '0' * 40,  # stale PDK revision!
                'tools': {'ngspice': {'version': '42'}},
            }
            stale_tc_doc['receipts']['W_digital']['receipt_sha256'] = digest(tw_rec)
            budget_doc = parse_quantities(Revision.at(repo, head).read_head()['governance/budget.yaml'])
            restored_bad = oracle_receipts._try_restore_single_work(
                work_id='W_digital',
                active_receipts={'W_digital': stale_tc_doc['receipts']['W_digital']},
                receipt_archived_artifacts={},
                plan=info['plan'],
                budget=budget_doc,
                design_digests={'W_digital': tw_rec['design_sha256']},
                toolchain_env=tc_env,
            )
            self.assertIsNone(restored_bad)

            # Also verify wrapped toolchain_env {'env': ..., 'provenance': ...} from resolve_oracle_toolchain_env!
            restored_wrapped_bad = oracle_receipts._try_restore_single_work(
                work_id='W_digital',
                active_receipts={'W_digital': stale_tc_doc['receipts']['W_digital']},
                receipt_archived_artifacts={},
                plan=info['plan'],
                budget=budget_doc,
                design_digests={'W_digital': tw_rec['design_sha256']},
                toolchain_env={'env': {}, 'provenance': tc_env},
            )
            self.assertIsNone(restored_wrapped_bad)

            # Control: matching toolchain_provenance IS restored cleanly (both direct and wrapped)
            tw_rec['measurement']['toolchain_provenance']['pdk_revision'] = '9' * 40
            stale_tc_doc['receipts']['W_digital']['receipt_sha256'] = digest(tw_rec)
            restored_ok = oracle_receipts._try_restore_single_work(
                work_id='W_digital',
                active_receipts={'W_digital': stale_tc_doc['receipts']['W_digital']},
                receipt_archived_artifacts={},
                plan=info['plan'],
                budget=budget_doc,
                design_digests={'W_digital': tw_rec['design_sha256']},
                toolchain_env={'env': {}, 'provenance': tc_env},
            )
            self.assertIsNotNone(restored_ok)
            self.assertTrue(restored_ok['reused'])

            # RC-04: Reused dag_report blocked on hg2-layer0 unless --allow-reused-receipts
            rep2['freeze_verified'] = True
            dag2_p, hg1_p = base / 'dag2.json', base / 'hg1.json'
            dag2_p.write_bytes(canonical(rep2))
            hg1_p.write_bytes(canonical({
                'schema': 'prism.hg1-manifest/v1', 'project': 'r1-rcpt', 'epoch': 1,
                'commit_sha': head, 'plan_sha256': rep2['plan_sha256'],
            }))
            rc_blk, out_blk = _run_cli([
                'hg2-layer0', '--root', str(repo), '--dag-report', str(dag2_p),
                '--hg1-manifest', str(hg1_p), '--artifacts-dir', str(art1),
                '--spent-usd-cents', '0', '--spent-cpu-minutes', '0', '--json',
            ])
            self.assertEqual(rc_blk, 1)
            self.assertTrue(any('unverified_reused_receipts' in b for b in out_blk['hard_blockers']))
            rc_allow, out_allow = _run_cli([
                'hg2-layer0', '--root', str(repo), '--dag-report', str(dag2_p),
                '--hg1-manifest', str(hg1_p), '--artifacts-dir', str(art1),
                '--spent-usd-cents', '0', '--spent-cpu-minutes', '0',
                '--allow-reused-receipts', '--json',
            ])
            self.assertEqual(rc_allow, 0, out_allow)
            self.assertTrue(out_allow['all_can_tapeout'])

    # =========================================================================
    # RC-07 (P1): Trial is_current requires exact epoch AND candidate_commit match
    # =========================================================================
    def test_rc07_trial_is_current_requires_exact_epoch_and_candidate_commit(self):
        old_commit = 'a' * 40
        cur_commit = 'd' * 40
        old_rec = {
            'schema': 'prism.trial-record/v1',
            'index': 1,
            'epoch': 1,
            'work': 'W_a',
            'candidate_commit': old_commit,
            'dut_sha256': 'b' * 64,
            'result': 'Pass',
            'reasons': [],
            'summary': 'W_a Pass',
            'resolution': '過去候補',
            'unverified_hypothesis': False,
            'trial_id': 'cand-new',
        }
        # 1. project_trials_for_graph filters by epoch and refuses commit mismatch
        proj_ep2 = trial_ledger.project_trials_for_graph(
            [old_rec], current_candidate_id='cand-new', current_candidate_commit=cur_commit, epoch=2,
        )
        self.assertEqual(proj_ep2, [])
        proj_wrong_commit = trial_ledger.project_trials_for_graph(
            [old_rec], current_candidate_id='cand-new', current_candidate_commit=cur_commit, epoch=1,
        )
        self.assertEqual(len(proj_wrong_commit), 1)
        self.assertIs(proj_wrong_commit[0]['is_current'], False)

        # 2. compile_evidence_graph ignores forged is_current=True on stale epoch/commit trial
        g = evidence_graph.compile_evidence_graph(
            project='rc07-test',
            epoch=2,
            candidate_id='cand-new',
            layer0_ci={
                'worktree_ref': cur_commit,
                'all_can_tapeout': False,
                'hg1_freeze_intact': True,
            },
            trials=[{
                'trial_id': 'cand-new',
                'epoch': 1,
                'work': 'W_a',
                'result': 'Pass',
                'candidate_commit': old_commit,
                'dut_sha256': 'b' * 64,
                'is_current': True,  # forged!
            }],
        )
        self.assertEqual(len(g['tables']['trials']), 1)
        self.assertIs(g['tables']['trials'][0]['is_current'], False)
        self.assertFalse(any(e['from'] == 'ART:cand-new' and e['kind'] == 'produces' for e in g['edges']))

        # Control: matching epoch AND candidate_commit marks is_current=True
        g_ok = evidence_graph.compile_evidence_graph(
            project='rc07-test',
            epoch=2,
            candidate_id='cand-new',
            layer0_ci={'worktree_ref': cur_commit, 'all_can_tapeout': False, 'hg1_freeze_intact': True},
            trials=[{
                'trial_id': 'cand-new',
                'epoch': 2,
                'work': 'W_a',
                'result': 'Pass',
                'candidate_commit': cur_commit,
                'dut_sha256': 'b' * 64,
            }],
        )
        self.assertIs(g_ok['tables']['trials'][0]['is_current'], True)
        self.assertTrue(any(e['from'] == 'ART:cand-new' and e['kind'] == 'produces' for e in g_ok['edges']))

    # =========================================================================
    # RA-05 / RA-06 / U-02: Fail-closed empty graph, missing Check, Strict timestamps
    # =========================================================================
    def test_ra05_ra06_u02_empty_graph_missing_budget_check_and_strict_hg2_timestamps(self):
        # RA-05: Empty layer0_ci & audit default to fail-closed False / BLOCK
        g_empty = evidence_graph.compile_evidence_graph(project='ra05', epoch=1)
        self.assertIs(g_empty['meta']['all_can_tapeout'], False)
        self.assertIs(g_empty['meta']['hg1_freeze_intact'], False)
        self.assertEqual(g_empty['meta']['reviewer_verdict'], 'BLOCK')

        # RA-06: Missing A_budget_check in dag_report when frozen DAG declares Check -> hard blocker
        frozen = 'c' * 40
        dag_nodes = compile_dag({
            'schema': 'prism.dag/v1',
            'nodes': [
                {'id': 'G1_walking_skeleton', 'kind': 'Integration', 'ports': ['out']},
                {'id': 'W_a', 'kind': 'Work', 'level': 'L2', 'ports': ['out'], 'write_scope': ['workspace/cells/W_a/d.json']},
                {'id': 'A_budget_check', 'kind': 'Check', 'ports': ['verdict']},
            ],
            'edges': [
                {'from': 'G1_walking_skeleton', 'to': 'W_a', 'kind': 'unlock', 'requires': 'Frozen'},
                {'from': 'W_a', 'to': 'A_budget_check', 'kind': 'bind', 'port': 'out'},
            ],
        })
        plan = {
            'epoch': 1,
            'dag': {'work_nodes': ['W_a'], 'integration_nodes': []},
            'atomic_gates': {'W_a': {'required_checks': ['drc'], 'budget_axes': ['area_um2']}},
            'subagent_tasks': {'W_a': {'max_attempts': 4}},
            'compute_budget': {'hard_cap_usd_cents': 1000, 'max_cpu_minutes': 120},
        }
        l0_missing_chk = hg2_dossier.build_chip_layer0_signoff(
            dag_report={
                'frozen_commit': frozen, 'candidate_commit': frozen, 'plan_sha256': digest(plan),
                'freeze_verified': True,
                'dag_status': {'nodes': {'W_a': {'status': 'Valid'}}},  # A_budget_check omitted!
                'executed_works': ['W_a'],
                'work_results': {'W_a': {'measurement': {
                    'checks': {'drc': 'Pass'}, 'budget_usage': {'area_um2': 100},
                    'artifacts': {'final_gds': 'a' * 64, 'extracted_netlist': 'b' * 64},
                }}},
                'integration_results': {},
            },
            hg1_manifest={'schema': 'prism.hg1-manifest/v1', 'project': 'ra06', 'epoch': 1, 'commit_sha': frozen},
            plan=plan, budget={'allocations': {'W_a': {'area_um2': 300}}},
            candidate_id='cand_ra06', official_ci_run_id='run-ra06',
            dag_nodes_def=dag_nodes, spent_usd_cents=0, spent_cpu_minutes=0,
        )
        self.assertFalse(l0_missing_chk['all_can_tapeout'])
        self.assertTrue(any('missing_budget_check_node' in b for b in l0_missing_chk['hard_blockers']))

        # U-02: Strict HG2 pending challenge rejects future issued_at & non-int timestamps
        with TemporaryDirectory(prefix='prism-r1-u02-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            _make_chip_repo(repo, emit_artifacts=True)
            repo_id = 61002
            owner = _fake_strict_owner(repo_id)
            with patch.dict(os.environ, {'HOME': str(fake_home)}):
                personal.register_owner(repo, owner, mode='chip')
                folder = personal.directory(repo, repo_id)
                subj = {'candidate_id': 'cand-u02', 'required_waiver_ids': [], 'hg1_freeze_sha256': '1' * 64, 'hg2_manifest_sha256': '2' * 64}
                manifest = {
                    'schema': 'prism.hg2-manifest/v1', 'approval_authority': 'external_hg2_webauthn_ledger',
                    'layer0_ci': {'all_can_tapeout': True}, 'escalation_state': 'READY_FOR_HUMAN', 'required_waiver_ids': [],
                }
                bound = {'subject': subj, 'subject_sha256': digest(subj), 'hg2_manifest': manifest, 'ssot': {'tapeout_allowed': True}}
                dummy = base / 'd.json'
                dummy.write_text('{}', encoding='utf-8')
                with (
                    patch.object(hg2_chip, '_rebuild_and_bind', return_value=bound),
                    patch.object(hg2_chip, 'time', return_value=1700000000),
                ):
                    prep = hg2_chip.prepare_strict_challenge(
                        repo, repo_id, base, 'a' * 40, 'b' * 40,
                        layer0_path=dummy, audit_path=dummy, models_path=dummy, hg2_manifest_path=dummy,
                        human_decision='REJECT_TO_ITERATE',
                        confirm_subject=bound['subject_sha256'], ttl_sec=60,
                    )
                    chal = prep['challenge_sha256']
                    c_file = folder / f'hg2-challenge-{chal[:16]}.json'
                    pending = json.loads(c_file.read_text(encoding='utf-8'))

                    # Future issued_at (> now + 60) rejected
                    assertion_p = base / 'assertion.json'
                    assertion_p.write_text('{"mock": true}', encoding='utf-8')
                    bad_future = deepcopy(pending)
                    bad_future['issued_at'] = 1700000500
                    bad_future['expires_at'] = 1700000600
                    c_file.write_bytes(canonical(bad_future))
                    with self.assertRaisesRegex(ValueError, 'issued_at is in the future'):
                        hg2_chip.record(
                            repo, repo_id, base, 'a' * 40, 'b' * 40,
                            layer0_path=dummy, audit_path=dummy, models_path=dummy, hg2_manifest_path=dummy,
                            human_decision='REJECT_TO_ITERATE',
                            confirm_subject=bound['subject_sha256'],
                            challenge_sha256=chal, webauthn_assertion_path=assertion_p,
                        )

                    # Non-int expires_at (float/bool) rejected
                    bad_type = deepcopy(pending)
                    bad_type['expires_at'] = True
                    c_file.write_bytes(canonical(bad_type))
                    with self.assertRaisesRegex(ValueError, 'invalid Strict HG2 pending challenge timestamps'):
                        hg2_chip.record(
                            repo, repo_id, base, 'a' * 40, 'b' * 40,
                            layer0_path=dummy, audit_path=dummy, models_path=dummy, hg2_manifest_path=dummy,
                            human_decision='REJECT_TO_ITERATE',
                            confirm_subject=bound['subject_sha256'],
                            challenge_sha256=chal, webauthn_assertion_path=assertion_p,
                        )

    # =========================================================================
    # Round 2 (Stage 4.5) — RA2-01 / RB2-02 / RB2-07: Integration & Check parity
    # =========================================================================
    def test_r2_ra2_01_rb2_02_rb2_07_dag_completion_integration_and_check_symmetry(self):
        # 1. RA2-01 / RB2-02: Unverified Integration with ready_for_top_signoff MUST NOT pass.
        unver_top_run = {
            'failed_works': {},
            'integration_results': {},
            'dag_status': {
                'nodes': {
                    'W_digital': {'kind': 'Work', 'status': 'Valid'},
                    'A_budget_check': {'kind': 'Check', 'status': 'Valid', 'verdict': 'Pass', 'reasons': []},
                    'I_top': {'kind': 'Integration', 'status': 'Unverified', 'reasons': ['ready_for_top_signoff']},
                },
            },
            'compute_budget_status': {'status': 'OK', 'hard_stop': False},
        }
        comp = chip_dag.evaluate_dag_completion(unver_top_run)
        self.assertIs(comp['passed'], False)
        self.assertEqual(comp['unverified_integrations'], ['I_top'])
        pr_ok, pr_extra = oracle_receipts.evaluate_pr_ci_work_verdict(unver_top_run)
        self.assertIs(pr_ok, False)
        self.assertEqual(pr_extra.get('unverified_integrations'), ['I_top'])

        # 2. RB2-07: Check-less DAG passes symmetrically in BOTH evaluate_dag_completion AND build_chip_layer0_signoff.
        with TemporaryDirectory(prefix='prism-r2-rb207-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            _make_chip_repo(repo, emit_artifacts=True)
            dag_doc = parse_dag((repo / 'governance/dag.yaml').read_bytes())
            dag_doc['nodes'] = [n for n in dag_doc['nodes'] if n.get('id') != 'A_budget_check']
            dag_doc['edges'] = [
                e for e in dag_doc['edges']
                if e.get('from') != 'A_budget_check' and e.get('to') != 'A_budget_check'
            ]
            (repo / 'governance/dag.yaml').write_bytes(canonical(dag_doc) + b'\n')
            _git(repo, 'add', 'governance/dag.yaml')
            _git(repo, 'commit', '-q', '-m', 'check-less dag')
            head = _git(repo, 'rev-parse', 'HEAD')
            art_dir = base / 'arts'
            rep = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=art_dir)
            self.assertIs(chip_dag.evaluate_dag_completion(rep)['passed'], True)
            self.assertIs(chip_dag.evaluate_dag_completion(rep)['budget_ok'], True)
            rep['freeze_verified'] = True
            dag_p, hg1_p = base / 'dag.json', base / 'hg1.json'
            dag_p.write_bytes(canonical(rep))
            hg1_p.write_bytes(canonical({
                'schema': 'prism.hg1-manifest/v1', 'project': 'r2-nocheck',
                'epoch': 1, 'commit_sha': head, 'plan_sha256': rep['plan_sha256'],
            }))
            l0_res = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir, spent_usd_cents=0, spent_cpu_minutes=0,
            )
            self.assertIs(l0_res['all_can_tapeout'], True)

    # =========================================================================
    # Round 2 (Stage 4.5) — RB2-01 / RC2-01: Diagnostic reuse marker & flag strip
    # =========================================================================
    def test_r2_rb2_01_rc2_01_reused_receipt_diagnostic_marker_and_flag_strip_detection(self):
        with TemporaryDirectory(prefix='prism-r2-rb201-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            rec_p = base / 'receipts.json'
            art1 = base / 'arts1'
            oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True, receipts_out=rec_p, artifacts_out=art1)
            rep_reused = oracle_runner.run_chip_dag(
                repo, head, head, allow_unfrozen_dry_run=True, receipts_in=rec_p, artifacts_out=art1,
            )
            rep_reused['freeze_verified'] = True
            self.assertEqual(rep_reused['reused_works'], ['W_digital'])
            dag_p, hg1_p = base / 'dag_reused.json', base / 'hg1.json'
            dag_p.write_bytes(canonical(rep_reused))
            hg1_m = {
                'schema': 'prism.hg1-manifest/v1', 'project': 'r2-reuse',
                'epoch': 1, 'commit_sha': head, 'plan_sha256': rep_reused['plan_sha256'],
            }
            hg1_p.write_bytes(canonical(hg1_m))

            # 1. Diagnostic --allow-reused-receipts stamps diagnostic_reused_receipts on Layer 0
            l0_diag_p = base / 'layer0_diag.json'
            diag_res = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art1, spent_usd_cents=0, spent_cpu_minutes=0,
                allow_reused_receipts=True, output_path=l0_diag_p,
            )
            self.assertTrue(diag_res['layer0'].get('diagnostic_reused_receipts'))
            self.assertIn('W_digital', diag_res['layer0']['diagnostic_reused_receipts'])

            # 2. hg2-dossier / SSOT blocks diagnostic Layer-0 from READY_FOR_HUMAN
            audit = {
                'schema': 'prism.hg2-reviewer-audit/v1', 'candidate_id': diag_res['layer0']['candidate_id'],
                'reviewer_model': 'openai-codex/gpt-6.3-astra:high', 'verdict': 'PASS_TO_HUMAN',
                'integrity_checks': dict.fromkeys(('hg1_oracle_intact', 'test_conditions_valid', 'physical_sanity_ok', 'no_margin_cliff'), True),
                'findings': [], 'waivers': [], 'recommendation': 'APPROVE_TAPEOUT', 'rationale': 'diag check',
            }
            manifest = hg2_dossier.build_manifest(diag_res['layer0'], audit, info['prism']['models'])
            ssot = review_sheet.evaluate_signoff_ssot(manifest, audit)
            self.assertIs(ssot['tapeout_allowed'], False)
            self.assertTrue(any(b['id'] == 'BLK-DIAG-REUSED' for b in ssot['hard_blockers']))

            # 3. Official hg2-decision rejects diagnostic Layer-0 unconditionally
            audit_p, models_p, man_p = base / 'audit.json', base / 'models.json', base / 'hg2_m.json'
            audit_p.write_bytes(canonical(audit))
            models_p.write_bytes(canonical(info['prism']))
            man_p.write_bytes(canonical(manifest))
            with patch.object(hg2_chip.release, 'verify_local', return_value=None):
                with self.assertRaisesRegex(ValueError, 'diagnostic Layer-0 built with --allow-reused-receipts'):
                    hg2_chip._rebuild_and_bind(
                        root=repo, folder=base, owner=_fake_strict_owner(62001), repo_id=62001,
                        engine_root=base, engine_sha='a' * 40, ci_sha='b' * 40,
                        layer0_path=l0_diag_p, audit_path=audit_p, models_path=models_p,
                        hg2_manifest_path=man_p, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    )

            # 4. Stripping reused=False / reused_works=[] while keeping work receipt_sha256 still fails
            forged_rcpt = deepcopy(rep_reused)
            forged_rcpt['reused_works'] = []
            forged_rcpt['executed_works'] = ['W_digital']
            forged_rcpt['work_results']['W_digital']['reused'] = False
            forged_rcpt['integration_results']['I_top']['reused'] = False
            forged_rcpt['integration_results']['I_top'].pop('receipt_sha256', None)
            forged_p = base / 'dag_forged_rcpt.json'
            forged_p.write_bytes(canonical(forged_rcpt))
            res_rcpt = hg2_chip.build_layer0_from_dag(
                repo, forged_p, hg1_p, artifacts_dir=art1, spent_usd_cents=0, spent_cpu_minutes=0,
            )
            self.assertIs(res_rcpt['all_can_tapeout'], False)
            self.assertTrue(any('unverified_reused_receipts' in b for b in res_rcpt['hard_blockers']))

            # 5. Putting non-Work node ('I_top') in executed_works triggers invalid_dag_report blocker
            forged_nonwork = deepcopy(forged_rcpt)
            forged_nonwork['work_results']['W_digital'].pop('receipt_sha256', None)
            forged_nonwork['integration_results']['I_top'].pop('receipt_sha256', None)
            forged_nonwork['executed_works'] = ['W_digital', 'I_top']
            forged_nw_p = base / 'dag_forged_nw.json'
            forged_nw_p.write_bytes(canonical(forged_nonwork))
            res_nw = hg2_chip.build_layer0_from_dag(
                repo, forged_nw_p, hg1_p, artifacts_dir=art1, spent_usd_cents=0, spent_cpu_minutes=0,
            )
            self.assertIs(res_nw['all_can_tapeout'], False)
            self.assertTrue(any('invalid_dag_report' in b for b in res_nw['hard_blockers']))

    # =========================================================================
    # Round 2 (Stage 4.5) — RB2-03 / RC-08: Fail-closed revocation list guards
    # =========================================================================
    def test_r2_rb2_03_rc08_revocation_list_fail_closed_corruption_deletion_writefail(self):
        with TemporaryDirectory(prefix='prism-r2-rb203-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            repo_id = 62003
            att_dir = base / 'att_dir'
            att_dir.mkdir(mode=0o755)
            att_path = att_dir / 'att.json'
            other_dir = base / 'untracked_dir'
            other_dir.mkdir(mode=0o755)
            other_copy = other_dir / 'copy.json'

            with patch.dict(os.environ, {'HOME': str(fake_home)}, clear=False):
                os.environ.pop('PRISM_FREEZE_REVOCATIONS', None)
                from tests.test_r23_audit import _setup_trustful_hg1_freeze
                _setup_trustful_hg1_freeze(repo, head, repo_id, base, 'a' * 40, 'b' * 40, att_out=att_path)
                sibling_rev = att_dir / approval.FREEZE_REVOCATION_FILENAME
                self.assertTrue(sibling_rev.is_file())
                shutil.copy2(att_path, other_copy)
                os.chmod(other_copy, 0o644)

                # 1. Copying attestation to untracked dir without revocation list MUST fail closed
                with self.assertRaisesRegex(ValueError, 'missing Gate-owned freeze revocation list'):
                    approval.verify_freeze_attestation(repo, other_copy, repo_id=repo_id, merged=head, work_id='W_digital')

                # 2. Deleting sibling revocation list MUST fail closed
                rev_backup = sibling_rev.read_bytes()
                sibling_rev.unlink()
                with self.assertRaisesRegex(ValueError, 'missing Gate-owned freeze revocation list'):
                    approval.verify_freeze_attestation(repo, att_path, repo_id=repo_id, merged=head, work_id='W_digital')
                sibling_rev.write_bytes(rev_backup)
                os.chmod(sibling_rev, 0o644)

                # 3. Corrupt revocation list MUST raise on merge (never silently wipe prior revocations!)
                sibling_rev.write_text('{"schema": "prism.freeze-revocation-list/v1", "revoked_payload_sha256s": ["aaa', encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'corrupt freeze revocation list'):
                    approval._merge_revocation_list(
                        sibling_rev, mode=0o644, payloads={'b' * 64}, decisions=set(), subjects=set(),
                    )
                sibling_rev.write_bytes(rev_backup)
                os.chmod(sibling_rev, 0o644)

                # 4. Read-only attestation directory MUST propagate OSError on revoke (never swallow!)
                folder = personal.directory(repo, repo_id)
                os.chmod(att_dir, 0o555)
                try:
                    with self.assertRaises(OSError):
                        approval.invalidate_freeze_attestations(folder)
                finally:
                    os.chmod(att_dir, 0o755)

    # =========================================================================
    # Round 2 (Stage 4.5) — RB2-04 / RC-07: Production manifest -> SSOT trial commit
    # =========================================================================
    def test_r2_rb2_04_rc07_production_manifest_ssot_trial_commit_freshness(self):
        with TemporaryDirectory(prefix='prism-r2-rb204-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            art_dir = base / 'arts'
            rep = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=art_dir)
            rep['freeze_verified'] = True
            dag_p, hg1_p = base / 'dag.json', base / 'hg1.json'
            dag_p.write_bytes(canonical(rep))
            hg1_p.write_bytes(canonical({
                'schema': 'prism.hg1-manifest/v1', 'project': 'r2-trials',
                'epoch': 1, 'commit_sha': head, 'plan_sha256': rep['plan_sha256'],
            }))
            l0 = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir, spent_usd_cents=0, spent_cpu_minutes=0,
            )['layer0']
            audit = {
                'schema': 'prism.hg2-reviewer-audit/v1', 'candidate_id': l0['candidate_id'],
                'reviewer_model': 'openai-codex/gpt-6.3-astra:high', 'verdict': 'PASS_TO_HUMAN',
                'integrity_checks': dict.fromkeys(('hg1_oracle_intact', 'test_conditions_valid', 'physical_sanity_ok', 'no_margin_cliff'), True),
                'findings': [], 'waivers': [], 'recommendation': 'APPROVE_TAPEOUT', 'rationale': 'ok',
            }
            manifest = hg2_dossier.build_manifest(l0, audit, info['prism']['models'])
            old_commit = 'f' * 40
            stale_trial = {
                'trial_id': l0['candidate_id'], 'work': 'W_digital', 'result': 'Pass',
                'epoch': 1, 'candidate_commit': old_commit, 'dut_sha256': '3' * 64,
            }
            fresh_trial = {
                'trial_id': 'trial_cur', 'work': 'W_digital', 'result': 'Pass',
                'epoch': 1, 'candidate_commit': head, 'dut_sha256': '4' * 64,
            }
            # Production path: build_manifest -> evaluate_signoff_ssot passes manifest['worktree_ref']
            ssot = review_sheet.evaluate_signoff_ssot(manifest, audit, trials=[stale_trial, fresh_trial])
            rows = {r['candidate_commit']: r['is_current'] for r in ssot['evidence_graph']['tables']['trials']}
            self.assertIs(rows[old_commit], False)
            self.assertIs(rows[head], True)
            self.assertTrue(any(n['id'].startswith('DEC:supersede:') for n in ssot['evidence_graph']['nodes']))

            # Direct compile_evidence_graph with empty current_commit still rejects trial with commit via no tid==cand fallback
            g_empty = evidence_graph.compile_evidence_graph(
                project='r2-trials', epoch=1, candidate_id=l0['candidate_id'],
                trials=[stale_trial],
            )
            self.assertIs(g_empty['tables']['trials'][0]['is_current'], False)

    # =========================================================================
    # Round 2 (Stage 4.5) — RC-05: Missing toolchain_provenance rejected on restore
    # =========================================================================
    def test_r2_rc05_omitted_toolchain_provenance_rejected_on_receipt_restore(self):
        with TemporaryDirectory(prefix='prism-r2-rc05-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            files = Revision.at(repo, head).read_head()
            budget = parse_quantities(files['governance/budget.yaml'])
            plan = parse_json(files[PLAN_PATH])
            oracle_sha = oracle_runner.oracle_tree_digest(files)
            tc_env = {'provenance': {'pdk_id': 'sky130A', 'pdk_revision': '1' * 40, 'tools': {'ngspice': {'version': '42'}}}}

            w_gate = plan['atomic_gates']['W_digital']
            meas_no_prov = {
                'schema': 'prism.work-measurement/v1', 'work': 'W_digital', 'recipe': w_gate['recipe'],
                'corners': list(w_gate['corners']), 'checks': dict.fromkeys(w_gate['required_checks'], 'Pass'),
                'metrics': {'gain_db': 45}, 'budget_usage': {ax: 1 for ax in w_gate['budget_axes']},
                'artifacts': {'raw_sha256': 'b' * 64},
            }
            rec_no_prov = chip_dag.build_work_receipt(
                epoch=1, work_id='W_digital', oracle_tree_sha256=oracle_sha, design_sha256='5' * 64,
                recorded_inputs={'@rules': chip_dag.RECEIPT_RULE_DIGEST},
                measurement=meas_no_prov, plan=plan, budget_doc=budget,
            )
            # Active toolchain_env + omitted toolchain_provenance -> MUST return None (forces fresh run)
            restored_missing = oracle_receipts._try_restore_single_work(
                work_id='W_digital', active_receipts={'W_digital': rec_no_prov},
                receipt_archived_artifacts={}, plan=plan, budget=budget,
                design_digests={'W_digital': '5' * 64}, toolchain_env=tc_env,
            )
            self.assertIsNone(restored_missing)

            # Matching toolchain_provenance -> restores cleanly
            meas_with_prov = {**meas_no_prov, 'toolchain_provenance': tc_env['provenance']}
            rec_with_prov = chip_dag.build_work_receipt(
                epoch=1, work_id='W_digital', oracle_tree_sha256=oracle_sha, design_sha256='5' * 64,
                recorded_inputs={'@rules': chip_dag.RECEIPT_RULE_DIGEST},
                measurement=meas_with_prov, plan=plan, budget_doc=budget,
            )
            restored_ok = oracle_receipts._try_restore_single_work(
                work_id='W_digital', active_receipts={'W_digital': rec_with_prov},
                receipt_archived_artifacts={}, plan=plan, budget=budget,
                design_digests={'W_digital': '5' * 64}, toolchain_env=tc_env,
            )
            self.assertIsNotNone(restored_ok)
            self.assertTrue(restored_ok['reused'])

            # Integration receipt restore also rejects omitted toolchain_provenance
            ig_cfg = plan['integration_gate']
            ig_meas_no_prov = {
                'schema': 'prism.integration-measurement/v1', 'node': ig_cfg['node'], 'recipe': ig_cfg['recipe'],
                'corners': list(ig_cfg['corners']), 'checks': dict.fromkeys(ig_cfg['required_checks'], 'Pass'),
                'metrics': {}, 'artifacts': {'final_gds': 'c' * 64, 'extracted_netlist': 'd' * 64},
            }
            ig_rec = chip_dag.build_integration_receipt(
                epoch=1, node_id='I_top', oracle_tree_sha256=oracle_sha,
                recorded_inputs={'@rules': chip_dag.RECEIPT_RULE_DIGEST},
                measurement=ig_meas_no_prov, plan=plan,
            )
            ig_restored = oracle_receipts._try_restore_integration(
                ig_node='I_top', ig_state={'status': 'Valid'},
                active_integration_receipts={'I_top': ig_rec},
                receipt_archived_artifacts={}, plan=plan, toolchain_env=tc_env,
            )
            self.assertIsNone(ig_restored)

    # =========================================================================
    # Round 2 (Stage 4.5) — RB2-05 / RB2-06: Missing budget ledger & HG2 rebuild
    # =========================================================================
    def test_r2_rb2_05_rb2_06_missing_budget_ledger_and_hg2_decision_ledger_rebuild(self):
        with TemporaryDirectory(prefix='prism-r2-rb205-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            art_dir = base / 'arts'
            rep = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=art_dir)
            rep['freeze_verified'] = True
            dag_p, hg1_p = base / 'dag.json', base / 'hg1.json'
            dag_p.write_bytes(canonical(rep))
            hg1_m = {
                'schema': 'prism.hg1-manifest/v1', 'project': 'r2-ledger',
                'epoch': 1, 'commit_sha': head, 'plan_sha256': rep['plan_sha256'],
            }
            hg1_p.write_bytes(canonical(hg1_m))

            # 1. RB2-05: Nonexistent explicit --budget-ledger MUST raise (never silently reset to 0)
            with self.assertRaisesRegex(ValueError, 'compute budget ledger not found'):
                hg2_chip.build_layer0_from_dag(
                    repo, dag_p, hg1_p, artifacts_dir=art_dir,
                    budget_ledger=base / 'missing_budget.json',
                    spent_usd_cents=0, spent_cpu_minutes=0,
                )

            # 2. RB2-06: Legitimate ledger-backed Layer-0 passes hg2-decision rebuild when ledgers are passed
            bl_p = base / 'budget_ledger.json'
            bl_doc = compute_budget.build_accounting_document(
                epoch=1, spent_cpu_ms=44 * 60_000, attempts_used=3,
                attempts_by_work={'W_digital': 3}, spent_usd_cents=7, spent_tokens=0,
            )
            bl_p.write_bytes(canonical(bl_doc) + b'\n')
            l0_p = base / 'layer0.json'
            l0_res = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir, budget_ledger=bl_p, output_path=l0_p,
            )
            self.assertEqual(l0_res['layer0']['budget_accounting']['attempts_used'], 3)
            self.assertEqual(l0_res['layer0']['budget_accounting']['spent_cpu_minutes'], 44)
            audit = {
                'schema': 'prism.hg2-reviewer-audit/v1', 'candidate_id': l0_res['layer0']['candidate_id'],
                'reviewer_model': 'openai-codex/gpt-6.3-astra:high', 'verdict': 'PASS_TO_HUMAN',
                'integrity_checks': dict.fromkeys(('hg1_oracle_intact', 'test_conditions_valid', 'physical_sanity_ok', 'no_margin_cliff'), True),
                'findings': [], 'waivers': [], 'recommendation': 'APPROVE_TAPEOUT', 'rationale': 'ok',
            }
            man = hg2_dossier.build_manifest(l0_res['layer0'], audit, info['prism']['models'])
            audit_p, models_p, man_p = base / 'audit.json', base / 'models.json', base / 'hg2_m.json'
            audit_p.write_bytes(canonical(audit))
            models_p.write_bytes(canonical(info['prism']))
            man_p.write_bytes(canonical(man))
            fake_last = {'checkpoint': True, 'response': {'signed': {'decision': 'Approve', 'subject': {'ci': {'merge_sha': head}}}}}
            fake_freeze = {'hg1_manifest_sha256': digest(hg1_m), 'merged_sha': head, 'work': ['W_digital']}
            with (
                patch.object(hg2_chip.release, 'verify_local', return_value=None),
                patch.object(hg2_chip.personal, 'history', return_value=(fake_last, 1, 'frozen')),
                patch.object(hg2_chip.approval, 'verify_oracle_freeze_locked', return_value=fake_freeze),
                patch.object(
                    hg2_chip, '_execute_fresh_verification',
                    return_value={'frozen_commit': head, 'candidate_commit': head, 'fresh_l0': l0_res['layer0'], 'strict_budget_exact': True},
                ),
            ):
                bound = hg2_chip._rebuild_and_bind(
                    root=repo, folder=base, owner=_fake_strict_owner(62006), repo_id=62006,
                    engine_root=base, engine_sha='a' * 40, ci_sha='b' * 40,
                    layer0_path=l0_p, audit_path=audit_p, models_path=models_p, hg2_manifest_path=man_p,
                    artifacts_dir=art_dir, dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    budget_ledger=bl_p,
                )
                self.assertEqual(bound['subject']['candidate_id'], l0_res['layer0']['candidate_id'])

    # =========================================================================
    # Round 2 (Stage 4.5) — RC2-02 / RC2-03: Strict attestation bundle binding & CLI
    # =========================================================================
    def test_r2_rc2_02_rc2_03_strict_freeze_attestation_cli_and_bundle_binding(self):
        with TemporaryDirectory(prefix='prism-r2-rc202-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            repo_id = 62022
            owner = _fake_strict_owner(repo_id)
            frozen_files = Revision.at(repo, head).read_head()
            nodes = compile_dag(parse_dag(frozen_files['governance/dag.yaml']))
            budget = parse_quantities(frozen_files['governance/budget.yaml'])
            plan = parse_json(frozen_files[PLAN_PATH])
            plan_sha = validate_plan(plan, nodes, budget, epoch=1)
            contract_sha = digest(parse_json(frozen_files['governance/contract.json']))
            oracle_sha = oracle_runner.oracle_tree_digest(frozen_files)
            hg1_sha, ral_sha = '1' * 64, '2' * 64

            # 1. RC2-02: Swapping decision_bundle or omitting plan_sha256 from signed subject fails closed
            subject = {
                'ci': {'merge_sha': head, 'repository_id': repo_id},
                'work': ['W_digital'],
                'hg1': {
                    'epoch': 1, 'contract_sha256': contract_sha,
                    'plan_sha256': plan_sha, 'oracle_tree_sha256': oracle_sha,
                    'hg1_manifest_sha256': hg1_sha, 'ralplan_sha256': ral_sha,
                },
            }
            bundle = {'signed': {'decision': 'Approve', 'sequence': 1, 'subject': subject}, 'assertion': {'k': 'orig'}}
            bundle_swap = {'signed': {'decision': 'Approve', 'sequence': 1, 'subject': subject}, 'assertion': {'k': 'swapped'}}
            payload = {
                'schema': approval.FREEZE_ATTESTATION_SCHEMA, 'repository_id': repo_id, 'repository': owner['repo'],
                'epoch': 1, 'sequence': 1, 'merged_sha': head, 'contract_sha256': contract_sha,
                'plan_sha256': plan_sha, 'oracle_tree_sha256': oracle_sha,
                'hg1_manifest_sha256': hg1_sha, 'ralplan_sha256': ral_sha,
                'subject_sha256': digest(subject), 'decision_sha256': digest(bundle),
                'work': ['W_digital'], 'work_scopes': {'W_digital': list(plan['subagent_tasks']['W_digital']['write_scope'])},
                'approval_mode': 'strict', 'issued_at': 1700000000, 'expires_at': 1700003600, 'owner_public': owner,
            }
            payload_sha = digest(payload)
            signer_dir, rev_pub_key = _init_strict_revocation_signer(base, owner)
            chal_orig = approval.strict_freeze_attestation_challenge(
                owner, payload_sha, digest(bundle), revocation_public_key=rev_pub_key,
            )
            att_p = base / 'strict_rc202.json'
            approval.ensure_revocation_list(
                att_p.parent / approval.FREEZE_REVOCATION_FILENAME,
                signer_folder=signer_dir, signer_owner=owner,
            )

            def _fake_vf(own, ch, ass):
                if ass.get('bound_challenge') != ch.hex():
                    raise ValueError('strict WebAuthn challenge mismatch')

            swapped_doc = {
                'schema': approval.FREEZE_ATTESTATION_SCHEMA, 'revoked': False,
                'payload': payload, 'payload_sha256': payload_sha,
                'proof': {'kind': 'strict_webauthn_attestation', 'decision_bundle': bundle_swap,
                          'attestation_assertion': {'bound_challenge': chal_orig.hex()},
                          'revocation_public_key': rev_pub_key},
            }
            att_p.write_bytes(canonical(swapped_doc))
            os.chmod(att_p, 0o644)
            with (
                patch.object(personal, 'signed_ballot', return_value=None),
                patch.object(webauthn, 'verify_freeze_attestation', side_effect=_fake_vf),
            ):
                with self.assertRaisesRegex(ValueError, 'challenge mismatch'):
                    approval.verify_freeze_attestation(repo, att_p, repo_id=repo_id, merged=head, now=1700000100)

                # Missing plan_sha256 in signed subject fails closed even with valid challenge
                subj_no_plan = deepcopy(subject)
                del subj_no_plan['hg1']['plan_sha256']
                b_np = {'signed': {'decision': 'Approve', 'sequence': 1, 'subject': subj_no_plan}, 'assertion': {'k': 'np'}}
                pl_np = {**payload, 'subject_sha256': digest(subj_no_plan)}
                pl_np_sha = digest(pl_np)
                c_np = approval.strict_freeze_attestation_challenge(
                    owner, pl_np_sha, digest(b_np), revocation_public_key=rev_pub_key,
                )
                doc_np = {
                    'schema': approval.FREEZE_ATTESTATION_SCHEMA, 'revoked': False,
                    'payload': pl_np, 'payload_sha256': pl_np_sha,
                    'proof': {'kind': 'strict_webauthn_attestation', 'decision_bundle': b_np,
                              'attestation_assertion': {'bound_challenge': c_np.hex()},
                              'revocation_public_key': rev_pub_key},
                }
                att_p.write_bytes(canonical(doc_np))
                with self.assertRaisesRegex(ValueError, 'signed plan_sha256 mismatch'):
                    approval.verify_freeze_attestation(repo, att_p, repo_id=repo_id, merged=head, now=1700000100)

            # 2. RC2-03: Two-phase Strict CLI (--prepare-freeze-attestation -> --export-freeze-attestation)
            with patch.dict(os.environ, {'HOME': str(fake_home)}):
                personal.register_owner(repo, owner, mode='chip')
                fake_anchor = {
                    'schema': 'prism.personal-freeze/v1', 'epoch': 1, 'repository_id': repo_id,
                    'subject_sha256': digest(subject), 'decision_sha256': digest(bundle),
                    'merged_sha': head, 'contract_sha256': contract_sha,
                    'hg1_manifest_sha256': hg1_sha, 'ralplan_sha256': ral_sha, 'work': ['W_digital'],
                }
                fake_last = {'checkpoint': True, 'response': bundle, 'recorded_at': 1700000000}
                out_att = base / 'cli_strict_att.json'
                ass_p = base / 'cli_strict_assertion.json'
                with (
                    patch.object(approval.release, 'verify_local', return_value=None),
                    patch.object(approval, 'verify_oracle_freeze_locked', return_value=fake_anchor),
                    patch.object(personal, 'history', return_value=(fake_last, set(), 'frozen')),
                    patch.object(personal, 'signed_ballot', return_value=None),
                    patch.object(webauthn, 'verify_freeze_attestation', side_effect=_fake_vf),
                ):
                    rc1, prep = _run_cli([
                        'hg1-decision', '--mode', 'chip', '--root', str(repo), '--repo-id', str(repo_id),
                        '--engine-root', str(base), '--engine-sha', 'a' * 40, '--ci-sha', 'b' * 40,
                        '--prepare-freeze-attestation', str(out_att), '--commit', head,
                        '--attestation-issued-at', '1700000000', '--attestation-ttl-sec', '3600', '--json',
                    ])
                    self.assertEqual(rc1, 0, prep)
                    self.assertEqual(prep['status'], 'freeze_attestation_prepared')
                    ass_p.write_bytes(canonical({'bound_challenge': prep['challenge_sha256']}))
                    rc2, exp = _run_cli([
                        'hg1-decision', '--mode', 'chip', '--root', str(repo), '--repo-id', str(repo_id),
                        '--engine-root', str(base), '--engine-sha', 'a' * 40, '--ci-sha', 'b' * 40,
                        '--export-freeze-attestation', str(out_att), '--commit', head,
                        '--strict-attestation-assertion', str(ass_p),
                        '--attestation-issued-at', '1700000000', '--attestation-ttl-sec', '3600', '--json',
                    ])
                    self.assertEqual(rc2, 0, exp)
                    self.assertEqual(exp['status'], 'freeze_attestation_exported')
                    self.assertIs(exp['can_tapeout'], False)
                    ver = approval.verify_freeze_attestation(repo, out_att, repo_id=repo_id, merged=head, now=1700000100)
                    self.assertEqual(ver['approval_mode'], 'strict')

    # =========================================================================
    # Round 2 (Stage 4.5) — Option D1: Mandatory source & Gate --verify-fresh
    # =========================================================================
    def test_r2_option_d1_hg2_decision_mandatory_source_and_verify_fresh(self):
        with TemporaryDirectory(prefix='prism-r2-d1-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            repo_id = 62099
            engine_sha, ci_sha = 'a' * 40, 'b' * 40

            with patch.dict(os.environ, {'HOME': str(fake_home)}):
                from tests.test_r23_audit import _setup_trustful_hg1_freeze
                setup = _setup_trustful_hg1_freeze(repo, head, repo_id, base, engine_sha, ci_sha)
                hg1_m = setup['hg1_manifest']
                hg1_p = base / 'hg1_manifest.json'
                hg1_p.write_bytes(canonical(hg1_m))
                art_dir = base / 'arts'
                dag_rep = oracle_runner.run_chip_dag(repo, head, head, repo_id=repo_id, artifacts_out=art_dir)
                dag_p = base / 'dag.json'
                dag_p.write_bytes(canonical(dag_rep))
                l0_p = base / 'layer0.json'
                l0_res = hg2_chip.build_layer0_from_dag(
                    repo, dag_p, hg1_p, artifacts_dir=art_dir,
                    spent_usd_cents=0, spent_cpu_minutes=0, output_path=l0_p,
                )
                self.assertIs(l0_res['all_can_tapeout'], True)
                audit = {
                    'schema': 'prism.hg2-reviewer-audit/v1', 'candidate_id': l0_res['layer0']['candidate_id'],
                    'reviewer_model': 'openai-codex/gpt-6.3-astra:high', 'verdict': 'PASS_TO_HUMAN',
                    'integrity_checks': dict.fromkeys(('hg1_oracle_intact', 'test_conditions_valid', 'physical_sanity_ok', 'no_margin_cliff'), True),
                    'findings': [], 'waivers': [], 'recommendation': 'APPROVE_TAPEOUT', 'rationale': 'ok',
                }
                man = hg2_dossier.build_manifest(l0_res['layer0'], audit, info['prism']['models'])
                audit_p, models_p, man_p = base / 'audit.json', base / 'models.json', base / 'hg2_m.json'
                audit_p.write_bytes(canonical(audit))
                models_p.write_bytes(canonical(info['prism']))
                man_p.write_bytes(canonical(man))

                with patch.object(hg2_chip.release, 'verify_local', return_value=None):
                    # 1. Explicit verify_fresh=False or omitting --hg1-manifest MUST fail closed
                    with self.assertRaisesRegex(ValueError, 'requires Gate-authoritative --verify-fresh'):
                        hg2_chip.inspect_hg2(
                            repo, repo_id, base, engine_sha, ci_sha,
                            layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                            hg2_manifest_path=man_p, artifacts_dir=art_dir,
                            dag_report_path=dag_p, hg1_manifest_path=hg1_p, verify_fresh=False,
                        )
                    with self.assertRaisesRegex(ValueError, 'requires --hg1-manifest'):
                        hg2_chip.inspect_hg2(
                            repo, repo_id, base, engine_sha, ci_sha,
                            layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                            hg2_manifest_path=man_p, artifacts_dir=art_dir,
                        )

                    # 2. Gate --verify-fresh (now mandatory default) re-executes oracle-dag cleanly and PASSES
                    insp_fresh = hg2_chip.inspect_hg2(
                        repo, repo_id, base, engine_sha, ci_sha,
                        layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                        hg2_manifest_path=man_p, artifacts_dir=art_dir,
                        hg1_manifest_path=hg1_p, verify_fresh=True,
                    )
                    self.assertEqual(insp_fresh['status'], 'hg2_preflight_ready')
                    self.assertIs(insp_fresh['can_tapeout'], False)

                    # 3. Forged self-consistent layer0.json (e.g. swapped final_gds_sha256) MUST fail --verify-fresh
                    forged_l0 = deepcopy(l0_res['layer0'])
                    forged_l0['tapeout_artifacts']['final_gds_sha256'] = '9' * 64
                    forged_man = hg2_dossier.build_manifest(forged_l0, audit, info['prism']['models'])
                    forged_l0_p, forged_man_p = base / 'forged_l0.json', base / 'forged_m.json'
                    forged_l0_p.write_bytes(canonical(forged_l0))
                    forged_man_p.write_bytes(canonical(forged_man))
                    with self.assertRaisesRegex(ValueError, 'does not match fresh Gate oracle-dag verification'):
                        hg2_chip.inspect_hg2(
                            repo, repo_id, base, engine_sha, ci_sha,
                            layer0_path=forged_l0_p, audit_path=audit_p, models_path=models_p,
                            hg2_manifest_path=forged_man_p, hg1_manifest_path=hg1_p, verify_fresh=True,
                        )

                    # 4. Candidate whose real oracle FAILS + forged self-consistent PASS layer0 MUST fail --verify-fresh
                    (repo / 'workspace/cells/W_digital/design.json').write_text(
                        json.dumps({'area_um2': 999999, 'idd_ua': 999}), encoding='utf-8',
                    )
                    _git(repo, 'add', 'workspace/cells/W_digital/design.json')
                    _git(repo, 'commit', '-q', '-m', 'failing candidate')
                    bad_head = _git(repo, 'rev-parse', 'HEAD')
                    forged_pass = deepcopy(l0_res['layer0'])
                    forged_pass['worktree_ref'] = bad_head
                    forged_pass.pop('artifact_manifest_sha256', None)
                    forged_pass_man = hg2_dossier.build_manifest(forged_pass, audit, info['prism']['models'])
                    fp_l0_p, fp_man_p = base / 'fp_l0.json', base / 'fp_m.json'
                    fp_l0_p.write_bytes(canonical(forged_pass))
                    fp_man_p.write_bytes(canonical(forged_pass_man))
                    with self.assertRaisesRegex(ValueError, 'does not match fresh Gate oracle-dag verification'):
                        hg2_chip.inspect_hg2(
                            repo, repo_id, base, engine_sha, ci_sha,
                            layer0_path=fp_l0_p, audit_path=audit_p, models_path=models_p,
                            hg2_manifest_path=fp_man_p, hg1_manifest_path=hg1_p, verify_fresh=True,
                        )

    # =========================================================================
    # Round 3 (Stage 4.6) — RB3-01 / RC3-01 / RB3-03 / RB3-04 / RC3-03
    # =========================================================================
    def test_r3_rb3_01_rc3_01_mandatory_verify_fresh_blocks_forged_dag_report_and_extra_fields(self):
        with TemporaryDirectory(prefix='prism-r3-rb301-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            repo_id = 63001
            engine_sha, ci_sha = 'a' * 40, 'b' * 40

            with patch.dict(os.environ, {'HOME': str(fake_home)}):
                from tests.test_r23_audit import _setup_trustful_hg1_freeze
                setup = _setup_trustful_hg1_freeze(repo, head, repo_id, base, engine_sha, ci_sha)
                hg1_p = base / 'hg1_manifest.json'
                hg1_p.write_bytes(canonical(setup['hg1_manifest']))
                art_dir = base / 'arts'
                bl_p = base / 'budget_ledger.json'
                bl_doc = compute_budget.build_accounting_document(
                    epoch=1, spent_cpu_ms=5 * 60_000, attempts_used=2,
                    attempts_by_work={'W_digital': 2}, spent_usd_cents=12, spent_tokens=0,
                )
                bl_p.write_bytes(canonical(bl_doc) + b'\n')

                good_dag = oracle_runner.run_chip_dag(repo, head, head, repo_id=repo_id, artifacts_out=art_dir)
                good_dag_p = base / 'good_dag.json'
                good_dag_p.write_bytes(canonical(good_dag))
                l0_good_p = base / 'l0_good.json'
                l0_good = hg2_chip.build_layer0_from_dag(
                    repo, good_dag_p, hg1_p, artifacts_dir=art_dir, budget_ledger=bl_p, output_path=l0_good_p,
                )['layer0']
                audit = {
                    'schema': 'prism.hg2-reviewer-audit/v1', 'candidate_id': l0_good['candidate_id'],
                    'reviewer_model': 'openai-codex/gpt-6.3-astra:high', 'verdict': 'PASS_TO_HUMAN',
                    'integrity_checks': dict.fromkeys(('hg1_oracle_intact', 'test_conditions_valid', 'physical_sanity_ok', 'no_margin_cliff'), True),
                    'findings': [], 'waivers': [], 'recommendation': 'APPROVE_TAPEOUT', 'rationale': 'ok',
                }
                audit_p, models_p = base / 'audit.json', base / 'models.json'
                audit_p.write_bytes(canonical(audit))
                models_p.write_bytes(canonical(info['prism']))
                man_good_p = base / 'man_good.json'
                man_good_p.write_bytes(canonical(hg2_dossier.build_manifest(l0_good, audit, info['prism']['models'])))

                # Create a failing candidate commit
                (repo / 'workspace/cells/W_digital/design.json').write_text(
                    json.dumps({'area_um2': 999999, 'idd_ua': 999}), encoding='utf-8',
                )
                _git(repo, 'add', 'workspace/cells/W_digital/design.json')
                _git(repo, 'commit', '-q', '-m', 'failing candidate')
                bad_head = _git(repo, 'rev-parse', 'HEAD')

                # RB3-01 / RC3-01: Forged dag_report substituting good results onto failing candidate commit
                forged_dag = deepcopy(good_dag)
                forged_dag['candidate_commit'] = bad_head
                forged_dag.pop('artifact_manifest_sha256', None)
                forged_dag_p = base / 'forged_dag.json'
                forged_dag_p.write_bytes(canonical(forged_dag))
                l0_bad_p = base / 'l0_bad.json'
                l0_bad = hg2_chip.build_layer0_from_dag(
                    repo, forged_dag_p, hg1_p, spent_usd_cents=0, spent_cpu_minutes=1, output_path=l0_bad_p,
                )['layer0']
                self.assertIs(l0_bad['all_can_tapeout'], True)
                audit_bad = {**audit, 'candidate_id': l0_bad['candidate_id']}
                audit_bad_p = base / 'audit_bad.json'
                audit_bad_p.write_bytes(canonical(audit_bad))
                man_bad_p = base / 'man_bad.json'
                man_bad_p.write_bytes(canonical(hg2_dossier.build_manifest(l0_bad, audit_bad, info['prism']['models'])))

                with patch.object(hg2_chip.release, 'verify_local', return_value=None):
                    # CLI hg2-decision with --dag-report alone (even without --verify-fresh flag) MUST reject!
                    rc_cli, out_cli = _run_cli([
                        'hg2-decision', '--mode', 'chip', '--root', str(repo), '--repo-id', str(repo_id),
                        '--engine-root', str(base), '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                        '--layer0', str(l0_bad_p), '--audit', str(audit_bad_p), '--models', str(models_p),
                        '--hg2-manifest', str(man_bad_p), '--dag-report', str(forged_dag_p),
                        '--hg1-manifest', str(hg1_p), '--inspect', '--json',
                    ])
                    self.assertEqual(rc_cli, 2, out_cli)
                    self.assertIn('does not match fresh Gate oracle-dag verification', out_cli['error'])

                    # RB3-03: Stripping artifact_manifest_sha256 from genuine layer0 MUST fail fresh check
                    l0_no_art = deepcopy(l0_good)
                    l0_no_art.pop('artifact_manifest_sha256', None)
                    l0_na_p, man_na_p = base / 'l0_na.json', base / 'man_na.json'
                    l0_na_p.write_bytes(canonical(l0_no_art))
                    man_na_p.write_bytes(canonical(hg2_dossier.build_manifest(l0_no_art, audit, info['prism']['models'])))
                    with self.assertRaisesRegex(ValueError, 'artifact_manifest_sha256 does not match fresh Gate'):
                        hg2_chip.inspect_hg2(
                            repo, repo_id, base, engine_sha, ci_sha,
                            layer0_path=l0_na_p, audit_path=audit_p, models_path=models_p,
                            hg2_manifest_path=man_na_p, hg1_manifest_path=hg1_p, budget_ledger=bl_p,
                        )

                    # RB3-04 / RC3-03: Tampering fallback_archive_refs, visuals, or budget_accounting MUST fail
                    for label, mutate_fn, err_re, pass_ledger in (
                        ('fallback', lambda d: d['fallback_archive_refs'].append('fake_prev'), 'fallback_archive_refs', True),
                        ('visuals', lambda d: d['visuals'].append('fake.svg'), 'visuals', True),
                        ('inflate_usd', lambda d: d['budget_accounting'].__setitem__('spent_usd_cents', 99), 'budget_accounting', True),
                        ('inflate_cpu_ledger', lambda d: d['budget_accounting'].__setitem__('spent_cpu_minutes', 9), 'budget_accounting', True),
                        ('lower_attempts_no_ledger', lambda d: d['budget_accounting'].__setitem__('attempts_used', 0), 'below fresh/ledger verified', False),
                    ):
                        tampered = deepcopy(l0_good)
                        mutate_fn(tampered)
                        t_l0_p = base / f'l0_{label}.json'
                        t_man_p = base / f'man_{label}.json'
                        t_l0_p.write_bytes(canonical(tampered))
                        t_man_p.write_bytes(canonical(hg2_dossier.build_manifest(tampered, audit, info['prism']['models'])))
                        with self.subTest(case=label), self.assertRaisesRegex(ValueError, err_re):
                            hg2_chip.inspect_hg2(
                                repo, repo_id, base, engine_sha, ci_sha,
                                layer0_path=t_l0_p, audit_path=audit_p, models_path=models_p,
                                hg2_manifest_path=t_man_p, artifacts_dir=art_dir,
                                hg1_manifest_path=hg1_p, budget_ledger=bl_p if pass_ledger else None,
                            )

                    # Positive control: honest ledger-backed Layer-0 PASSES mandatory fresh verification
                    ok_insp = hg2_chip.inspect_hg2(
                        repo, repo_id, base, engine_sha, ci_sha,
                        layer0_path=l0_good_p, audit_path=audit_p, models_path=models_p,
                        hg2_manifest_path=man_good_p, artifacts_dir=art_dir,
                        hg1_manifest_path=hg1_p, budget_ledger=bl_p,
                    )
                    self.assertEqual(ok_insp['status'], 'hg2_preflight_ready')

    # =========================================================================
    # Round 3 (Stage 4.6) — RB3-02 (atomic revoke order) & RC3-02 (signed rev list)
    # =========================================================================
    def test_r3_rb3_02_rc3_02_signed_revocation_list_and_atomic_revoke_ordering(self):
        with TemporaryDirectory(prefix='prism-r3-rc302-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            repo_id = 63002

            dir_a = base / 'dir_a'
            dir_b = base / 'dir_b'
            evil_dir = base / 'evil_planted'
            for d in (dir_a, dir_b, evil_dir):
                d.mkdir(mode=0o755)
            att_a = dir_a / 'good.json'
            att_b = dir_b / 'corrupt.json'
            copy_a = dir_a / 'preexisting_copy.json'
            evil_copy = evil_dir / 'stolen_copy.json'

            with patch.dict(os.environ, {'HOME': str(fake_home)}, clear=False):
                os.environ.pop('PRISM_FREEZE_REVOCATIONS', None)
                from tests.test_r23_audit import _setup_trustful_hg1_freeze
                _setup_trustful_hg1_freeze(repo, head, repo_id, base, 'a' * 40, 'b' * 40, att_out=att_a)
                approval.export_freeze_attestation(repo, repo_id, head, att_b)
                shutil.copy2(att_a, copy_a)
                shutil.copy2(att_a, evil_copy)
                os.chmod(copy_a, 0o644)
                os.chmod(evil_copy, 0o644)

                # RC3-02: Planting an unsigned empty revocation list next to stolen copy MUST fail closed!
                evil_rev = evil_dir / approval.FREEZE_REVOCATION_FILENAME
                evil_rev.write_bytes(canonical({
                    'schema': approval.FREEZE_REVOCATION_LIST_SCHEMA,
                    'revoked_payload_sha256s': [], 'revoked_decision_sha256s': [],
                    'revoked_subject_sha256s': [], 'updated_at': 1700000000,
                }) + b'\n')
                os.chmod(evil_rev, 0o644)
                with self.assertRaisesRegex(ValueError, 'missing Gate-signed entry'):
                    approval.verify_freeze_attestation(repo, evil_copy, repo_id=repo_id, merged=head, work_id='W_digital')

                # RC3-02: Planting a forged signature in signed_entries MUST also fail closed!
                folder = personal.directory(repo, repo_id)
                owner = json.loads((folder / 'owner.json').read_text(encoding='utf-8'))
                evil_rev.write_bytes(canonical({
                    'schema': approval.FREEZE_REVOCATION_LIST_SCHEMA,
                    'revoked_payload_sha256s': [], 'revoked_decision_sha256s': [],
                    'revoked_subject_sha256s': [], 'updated_at': 1700000000,
                    'signed_entries': {
                        owner['fingerprint']: {
                            'payload': {
                                'schema': approval.FREEZE_REVOCATION_ENTRY_SCHEMA,
                                'owner_fingerprint': owner['fingerprint'],
                                'repository_id': repo_id,
                                'list_path': str(evil_rev.resolve()),
                                'revoked_payload_sha256s': [], 'revoked_decision_sha256s': [],
                                'revoked_subject_sha256s': [], 'updated_at': 1700000000,
                            },
                            'signature': '-----BEGIN SSH SIGNATURE-----\nFORGED\n-----END SSH SIGNATURE-----\n',
                        },
                    },
                }) + b'\n')
                os.chmod(evil_rev, 0o644)
                with self.assertRaisesRegex(ValueError, 'invalid Gate signature on freeze revocation list'):
                    approval.verify_freeze_attestation(repo, evil_copy, repo_id=repo_id, merged=head, work_id='W_digital')

                # RC3-02 (copy-pair defense): Relocating a genuine pre-revocation Gate-signed revocation list
                # alongside a stolen copy into another directory MUST fail closed on list_path mismatch!
                reloc_dir = base / 'relocated_pair'
                reloc_dir.mkdir(mode=0o755)
                reloc_att = reloc_dir / 'stolen.json'
                reloc_rev = reloc_dir / approval.FREEZE_REVOCATION_FILENAME
                shutil.copy2(att_a, reloc_att)
                shutil.copy2(dir_a / approval.FREEZE_REVOCATION_FILENAME, reloc_rev)
                os.chmod(reloc_att, 0o644)
                os.chmod(reloc_rev, 0o644)
                with self.assertRaisesRegex(ValueError, 'list_path mismatch'):
                    approval.verify_freeze_attestation(repo, reloc_att, repo_id=repo_id, merged=head, work_id='W_digital')

                # RB3-02: Corrupt second tracked file MUST NOT prevent revocation lists from being written FIRST!
                att_b.write_text('{"corrupt": "truncated', encoding='utf-8')
                with self.assertRaises(ValueError):
                    approval.invalidate_freeze_attestations(folder)
                # Despite raising on corrupt att_b, folder central list AND dir_a/dir_b lists are written & signed,
                # so pre-existing copy_a is IMMEDIATELY rejected as revoked!
                self.assertTrue((folder / 'revoked-attestations.json').is_file())
                with self.assertRaisesRegex(ValueError, 'has been revoked'):
                    approval.verify_freeze_attestation(repo, copy_a, repo_id=repo_id, merged=head, work_id='W_digital')

    # =========================================================================
    # Round 4 (Stage 4.7) — RA4-01 (stop_pct ledger) / RB4-01 / RB4-02 (fork lock)
    # =========================================================================
    def test_r4_ra4_01_rb4_01_rb4_02_budget_stop_pct_fresh_single_site_and_fork_lock(self):
        with TemporaryDirectory(prefix='prism-r4-ra401-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            # Configure stop_pct=85 on max_cpu_minutes=120 (85% = 102m) and commit before freeze
            plan_p = repo / PLAN_PATH
            plan_doc = json.loads(plan_p.read_text(encoding='utf-8'))
            plan_doc['compute_budget']['max_cpu_minutes'] = 120
            plan_doc['compute_budget']['warn_pct'] = 70
            plan_doc['compute_budget']['stop_pct'] = 85
            plan_p.write_bytes(canonical(plan_doc) + b'\n')
            _git(repo, 'add', PLAN_PATH)
            _git(repo, 'commit', '-q', '-m', 'set stop_pct 85')
            head = _git(repo, 'rev-parse', 'HEAD')
            repo_id = 64001
            engine_sha, ci_sha = 'a' * 40, 'b' * 40

            with patch.dict(os.environ, {'HOME': str(fake_home)}):
                from tests.test_r23_audit import _setup_trustful_hg1_freeze
                setup = _setup_trustful_hg1_freeze(repo, head, repo_id, base, engine_sha, ci_sha)
                hg1_p = base / 'hg1_manifest.json'
                hg1_p.write_bytes(canonical(setup['hg1_manifest']))
                art_dir = base / 'arts'
                dag_rep = oracle_runner.run_chip_dag(repo, head, head, repo_id=repo_id, artifacts_out=art_dir)
                dag_p = base / 'dag.json'
                dag_p.write_bytes(canonical(dag_rep))

                # 1. RA4-01: Ledger at 103m (> 120m * 85% = 102m, yet < 120m) MUST block both hg2-layer0 and inspect_hg2!
                bl_p = base / 'budget_ledger_stop.json'
                bl_doc = compute_budget.build_accounting_document(
                    epoch=1, spent_cpu_ms=103 * 60_000, attempts_used=2,
                    attempts_by_work={'W_digital': 2}, spent_usd_cents=0, spent_tokens=0,
                )
                bl_p.write_bytes(canonical(bl_doc) + b'\n')
                l0_stop = hg2_chip.build_layer0_from_dag(
                    repo, dag_p, hg1_p, artifacts_dir=art_dir, budget_ledger=bl_p,
                )
                self.assertIs(l0_stop['all_can_tapeout'], False)
                self.assertTrue(any('budget_stopped' in b and '85%' in b for b in l0_stop['hard_blockers']))

                # Forged Layer-0 claiming all_can_tapeout=True with spent_cpu_minutes=103 MUST fail Gate inspect_hg2!
                l0_base = hg2_chip.build_layer0_from_dag(
                    repo, dag_p, hg1_p, artifacts_dir=art_dir, spent_usd_cents=0, spent_cpu_minutes=103,
                )['layer0']
                l0_forged = deepcopy(l0_base)
                l0_forged['budget_accounting']['attempts_used'] = 2
                audit = {
                    'schema': 'prism.hg2-reviewer-audit/v1', 'candidate_id': l0_forged['candidate_id'],
                    'reviewer_model': 'openai-codex/gpt-6.3-astra:high', 'verdict': 'PASS_TO_HUMAN',
                    'integrity_checks': dict.fromkeys(('hg1_oracle_intact', 'test_conditions_valid', 'physical_sanity_ok', 'no_margin_cliff'), True),
                    'findings': [], 'waivers': [], 'recommendation': 'APPROVE_TAPEOUT', 'rationale': 'ok',
                }
                man_forged = hg2_dossier.build_manifest(l0_forged, audit, info['prism']['models'])
                l0_fp, audit_p, models_p, man_fp = base / 'l0_f.json', base / 'audit.json', base / 'models.json', base / 'man_f.json'
                l0_fp.write_bytes(canonical(l0_forged))
                audit_p.write_bytes(canonical(audit))
                models_p.write_bytes(canonical(info['prism']))
                man_fp.write_bytes(canonical(man_forged))
                with patch.object(hg2_chip.release, 'verify_local', return_value=None):
                    with self.assertRaisesRegex(ValueError, 'does not match fresh Gate oracle-dag verification'):
                        hg2_chip.inspect_hg2(
                            repo, repo_id, base, engine_sha, ci_sha,
                            layer0_path=l0_fp, audit_path=audit_p, models_path=models_p,
                            hg2_manifest_path=man_fp, artifacts_dir=art_dir,
                            hg1_manifest_path=hg1_p, budget_ledger=bl_p,
                        )

                # 2. RB4-01: _rebuild_and_bind no longer accepts injected fresh_verification kwarg
                with self.assertRaises(TypeError):
                    hg2_chip._rebuild_and_bind(fresh_verification={})  # type: ignore[call-arg]

                # 3. RB4-02: personal.locked() binds PID in lock_key so a forked child cannot bypass flock
                with personal.locked(repo, repo_id, mode='chip') as (folder, _owner):
                    st_f = folder.lstat()
                    held = getattr(personal._LOCK_STATE, 'held', set())
                    self.assertIn((st_f.st_dev, st_f.st_ino, os.getpid()), held)
                    self.assertNotIn((st_f.st_dev, st_f.st_ino), held)
                    with patch.object(personal, 'LOCK_WAIT', 0.1), patch.object(personal.os, 'getpid', return_value=os.getpid() + 1):
                        with self.assertRaisesRegex(ValueError, 'Personal ledger busy'):
                            with personal.locked(repo, repo_id, mode='chip'):
                                pass

    # =========================================================================
    # Stage 4.8 (F3 Cleanroom Findings) — F3-01, F3-02, F3-03
    # =========================================================================
    def test_f3_01_f3_02_f3_03_provenance_completeness_trial_strict_epoch_sha_and_missing_integration(self):
        with TemporaryDirectory(prefix='prism-f3-0103-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True, with_integration=True)
            head = info['head']
            files = Revision.at(repo, head).read_head()
            nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
            budget = parse_quantities(files['governance/budget.yaml'])
            plan = parse_json(files[PLAN_PATH])
            oracle_sha = oracle_runner.oracle_tree_digest(files)

            # 1. F3-01: Active toolchain MUST reject empty / partial toolchain_provenance on Work & Integration restore!
            tc_env = {
                'provenance': {
                    'pdk_id': 'offline',
                    'pdk_revision': 'a' * 40,
                    'tools': {'demo': {'version': '1'}},
                },
            }
            w_gate = plan['atomic_gates']['W_digital']
            ig_cfg = plan['integration_gate']
            base_w_meas = {
                'schema': 'prism.work-measurement/v1', 'work': 'W_digital', 'recipe': w_gate['recipe'],
                'corners': list(w_gate['corners']), 'checks': dict.fromkeys(w_gate['required_checks'], 'Pass'),
                'metrics': {'gain_db': 45}, 'budget_usage': {ax: 1 for ax in w_gate['budget_axes']},
                'artifacts': {'raw_sha256': 'b' * 64},
            }
            base_i_meas = {
                'schema': 'prism.integration-measurement/v1', 'node': ig_cfg['node'], 'recipe': ig_cfg['recipe'],
                'corners': list(ig_cfg['corners']), 'checks': dict.fromkeys(ig_cfg['required_checks'], 'Pass'),
                'metrics': {}, 'artifacts': {'final_gds': 'c' * 64, 'extracted_netlist': 'd' * 64},
            }
            incomplete_provs = (
                ('empty_dict', {}),
                ('pdk_id_only', {'pdk_id': 'offline'}),
                ('missing_pdk_rev_with_tools', {'pdk_id': 'offline', 'tools': {'demo': {'version': '1'}}}),
                ('missing_pdk_id_with_rev_tools', {'pdk_revision': 'a' * 40, 'tools': {'demo': {'version': '1'}}}),
                ('missing_tools', {'pdk_id': 'offline', 'pdk_revision': 'a' * 40}),
                ('missing_tool_entry', {'pdk_id': 'offline', 'pdk_revision': 'a' * 40, 'tools': {}}),
                ('missing_tool_version', {'pdk_id': 'offline', 'pdk_revision': 'a' * 40, 'tools': {'demo': {}}}),
                ('wrong_pdk_rev', {'pdk_id': 'offline', 'pdk_revision': 'b' * 40, 'tools': {'demo': {'version': '1'}}}),
                ('wrong_tool_ver', {'pdk_id': 'offline', 'pdk_revision': 'a' * 40, 'tools': {'demo': {'version': '2'}}}),
            )
            for label, bad_prov in incomplete_provs:
                with self.subTest(f3_01=label):
                    w_rec = chip_dag.build_work_receipt(
                        epoch=1, work_id='W_digital', oracle_tree_sha256=oracle_sha, design_sha256='5' * 64,
                        recorded_inputs={'@rules': chip_dag.RECEIPT_RULE_DIGEST},
                        measurement={**base_w_meas, 'toolchain_provenance': bad_prov}, plan=plan, budget_doc=budget,
                    )
                    self.assertIsNone(oracle_receipts._try_restore_single_work(
                        work_id='W_digital', active_receipts={'W_digital': w_rec},
                        receipt_archived_artifacts={}, plan=plan, budget=budget,
                        design_digests={'W_digital': '5' * 64}, toolchain_env=tc_env,
                    ))
                    i_rec = chip_dag.build_integration_receipt(
                        epoch=1, node_id='I_top', oracle_tree_sha256=oracle_sha,
                        recorded_inputs={'@rules': chip_dag.RECEIPT_RULE_DIGEST},
                        measurement={**base_i_meas, 'toolchain_provenance': bad_prov}, plan=plan,
                    )
                    self.assertIsNone(oracle_receipts._try_restore_integration(
                        ig_node='I_top', ig_state={'status': 'Valid'},
                        active_integration_receipts={'I_top': i_rec},
                        receipt_archived_artifacts={}, plan=plan, toolchain_env=tc_env,
                    ))
            # Positive control: exact full provenance restores cleanly for both Work & Integration
            w_rec_ok = chip_dag.build_work_receipt(
                epoch=1, work_id='W_digital', oracle_tree_sha256=oracle_sha, design_sha256='5' * 64,
                recorded_inputs={'@rules': chip_dag.RECEIPT_RULE_DIGEST},
                measurement={**base_w_meas, 'toolchain_provenance': tc_env['provenance']}, plan=plan, budget_doc=budget,
            )
            self.assertIsNotNone(oracle_receipts._try_restore_single_work(
                work_id='W_digital', active_receipts={'W_digital': w_rec_ok},
                receipt_archived_artifacts={}, plan=plan, budget=budget,
                design_digests={'W_digital': '5' * 64}, toolchain_env=tc_env,
            ))
            i_rec_ok = chip_dag.build_integration_receipt(
                epoch=1, node_id='I_top', oracle_tree_sha256=oracle_sha,
                recorded_inputs={'@rules': chip_dag.RECEIPT_RULE_DIGEST},
                measurement={**base_i_meas, 'toolchain_provenance': tc_env['provenance']}, plan=plan,
            )
            self.assertIsNotNone(oracle_receipts._try_restore_integration(
                ig_node='I_top', ig_state={'status': 'Valid'},
                active_integration_receipts={'I_top': i_rec_ok},
                receipt_archived_artifacts={}, plan=plan, toolchain_env=tc_env,
            ))

            # 2. F3-02: Direct compile_evidence_graph MUST reject missing/bool/float epoch, truncated SHA, and whitespace-padded SHA
            h = 'a' * 40
            for label, bad_tr in (
                ('missing_epoch', {'trial_id': 'prior', 'work': 'W_digital', 'result': 'Pass', 'candidate_commit': h}),
                ('bool_epoch', {'trial_id': 'prior', 'work': 'W_digital', 'result': 'Pass', 'epoch': True, 'candidate_commit': h}),
                ('float_epoch', {'trial_id': 'prior', 'work': 'W_digital', 'result': 'Pass', 'epoch': 1.25, 'candidate_commit': h}),
                ('sha_41chars', {'trial_id': 'prior', 'work': 'W_digital', 'result': 'Pass', 'epoch': 1, 'candidate_commit': h + 'b'}),
                ('non_hex_sha', {'trial_id': 'prior', 'work': 'W_digital', 'result': 'Pass', 'epoch': 1, 'candidate_commit': 'g' * 40}),
                ('trailing_space', {'trial_id': 'prior', 'work': 'W_digital', 'result': 'Pass', 'epoch': 1, 'candidate_commit': h + ' '}),
                ('leading_tab', {'trial_id': 'prior', 'work': 'W_digital', 'result': 'Pass', 'epoch': 1, 'candidate_commit': '\t' + h}),
                ('trailing_newline', {'trial_id': 'prior', 'work': 'W_digital', 'result': 'Pass', 'epoch': 1, 'candidate_commit': h + '\n'}),
            ):
                with self.subTest(f3_02=label):
                    g = evidence_graph.compile_evidence_graph(
                        project='demo', epoch=1, candidate_id='cand_f3', current_commit=h, trials=[bad_tr],
                    )
                    self.assertIs(g['tables']['trials'][0]['is_current'], False)
            # Positive control: exact int epoch=1 and exact 40-hex commit -> is_current=True
            g_ok = evidence_graph.compile_evidence_graph(
                project='demo', epoch=1, candidate_id='cand_f3', current_commit=h,
                trials=[{'trial_id': 'cur', 'work': 'W_digital', 'result': 'Pass', 'epoch': 1, 'candidate_commit': h}],
            )
            self.assertIs(g_ok['tables']['trials'][0]['is_current'], True)

            # 3. F3-03: Declared missing / null Integration or empty integration_results MUST fail evaluate_dag_completion & PR CI!
            rep = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True)
            self.assertIs(chip_dag.evaluate_dag_completion(rep, dag_nodes_def=nodes)['passed'], True)
            self.assertIs(oracle_receipts.evaluate_pr_ci_work_verdict(rep, dag_nodes_def=nodes)[0], True)

            # 3a. I_top removed from dag_status.nodes + empty integration_results
            rep_missing = deepcopy(rep)
            rep_missing['dag_status']['nodes'].pop('I_top', None)
            rep_missing['integration_results'] = {}
            c_miss = chip_dag.evaluate_dag_completion(rep_missing, dag_nodes_def=nodes)
            self.assertIs(c_miss['passed'], False)
            self.assertIn('I_top', c_miss['unverified_integrations'])
            pr_miss, _ = oracle_receipts.evaluate_pr_ci_work_verdict(rep_missing, dag_nodes_def=nodes)
            self.assertIs(pr_miss, False)

            # 3b. I_top set to None in dag_status.nodes (even without dag_nodes_def!)
            rep_null = deepcopy(rep)
            rep_null['dag_status']['nodes']['I_top'] = None
            rep_null['integration_results'] = {}
            self.assertIs(chip_dag.evaluate_dag_completion(rep_null)['passed'], False)
            self.assertIs(oracle_receipts.evaluate_pr_ci_work_verdict(rep_null)[0], False)

            # 3c. I_top claims Valid in dag_status.nodes but integration_results is empty (non-status_only!)
            rep_empty_ir = deepcopy(rep)
            rep_empty_ir['integration_results'] = {}
            c_eir = chip_dag.evaluate_dag_completion(rep_empty_ir, dag_nodes_def=nodes)
            self.assertIs(c_eir['passed'], False)
            self.assertIn('I_top', c_eir['unverified_integrations'])
            self.assertIs(oracle_receipts.evaluate_pr_ci_work_verdict(rep_empty_ir)[0], False)
            # 3d. Self-reported dag_run['status_only'] ("false", 1, [False], True) MUST NEVER relax completion!
            for bad_flag in ('false', 1, [False], True):
                with self.subTest(f3_03_flag=bad_flag):
                    rep_flag = deepcopy(rep_empty_ir)
                    rep_flag['status_only'] = bad_flag
                    self.assertIs(chip_dag.evaluate_dag_completion(rep_flag, dag_nodes_def=nodes)['passed'], False)
                    self.assertIs(oracle_receipts.evaluate_pr_ci_work_verdict(rep_flag, dag_nodes_def=nodes)[0], False)
            # Non-bool status_only kwarg rejected with ValueError
            with self.assertRaisesRegex(ValueError, 'status_only must be a strict boolean'):
                chip_dag.evaluate_dag_completion(rep_empty_ir, dag_nodes_def=nodes, status_only='false')  # type: ignore[arg-type]

            # 3e. Missing measurement or non-dict gate ("Fail") fails cleanly without AttributeError
            rep_no_meas = deepcopy(rep)
            rep_no_meas['integration_results'] = {'I_top': {'gate': {'result': 'Pass'}}}
            self.assertIs(chip_dag.evaluate_dag_completion(rep_no_meas, dag_nodes_def=nodes)['passed'], False)
            self.assertIs(oracle_receipts.evaluate_pr_ci_work_verdict(rep_no_meas, dag_nodes_def=nodes)[0], False)
            rep_str_gate = deepcopy(rep)
            rep_str_gate['integration_results'] = {'I_top': {'gate': 'Fail'}}
            self.assertIs(chip_dag.evaluate_dag_completion(rep_str_gate, dag_nodes_def=nodes)['passed'], False)
            self.assertIs(oracle_receipts.evaluate_pr_ci_work_verdict(rep_str_gate, dag_nodes_def=nodes)[0], False)

            # In explicit strict status_only=True mode, Valid I_top without execution result is allowed to inspect
            self.assertIs(
                chip_dag.evaluate_dag_completion(rep_empty_ir, dag_nodes_def=nodes, status_only=True)['passed'],
                True,
            )


if __name__ == '__main__':
    unittest.main()
