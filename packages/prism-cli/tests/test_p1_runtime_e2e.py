"""W1-L3 E2E: P1-01 freeze attestation, P1-03 receipt resume, P1-04 strict two-phase HG2.

Complements (does not duplicate) ``test_r23_audit.py``: this suite pins the
negative matrix and resume semantics that the r23 audit left implicit --
epoch/merged mismatch, missing permission payload (``owner_public``),
out-of-``write_scope`` candidate rejection, stale-receipt re-execution vs
tampered-receipt fail-closed behaviour, and strict-challenge target change.

All Git histories are synthetic disposable repos under a temporary
directory. Trustful signing uses a throwaway keypair created by the shared
fixture helper; no real chip, real YubiKey, or live inference is involved.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from prism_core.canonical import canonical, digest
from prism_core.hg2_dossier import build_manifest
from prism_runtime import approval, hg2_chip, oracle_runner, personal, webauthn
from tests.test_r23_audit import _git, _make_chip_repo, _setup_trustful_hg1_freeze


def _att_variant(base: Path, doc: dict, name: str, mutate, *, recompute: bool = True) -> Path:
    variant = copy.deepcopy(doc)
    mutate(variant)
    if recompute:
        variant['payload_sha256'] = digest(variant['payload'])
    path = base / name
    path.write_bytes(canonical(variant))
    path.chmod(0o644)
    return path


class P1RuntimeE2ETests(unittest.TestCase):
    # =====================================================================
    # P1-01: Gate-signed freeze attestation -- valid path + negative matrix
    # =====================================================================
    def test_p1_01_freeze_attestation_valid_path_and_negative_matrix(self):
        with TemporaryDirectory(prefix='prism-l3-p101-', dir='/tmp') as td:
            base = Path(td)
            gate_home = base / 'gate_home'
            worker_home = base / 'worker_home'
            gate_home.mkdir(mode=0o700)
            worker_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo)
            head = info['head']
            repo_id = 55701
            att_path = base / 'hg1_freeze_attestation.json'

            with patch.dict(os.environ, {'HOME': str(gate_home)}):
                _setup_trustful_hg1_freeze(repo, head, repo_id, base, 'a' * 40, 'b' * 40, att_out=att_path)
            self.assertTrue(att_path.is_file())
            self.assertEqual(att_path.stat().st_mode & 0o777, 0o644)
            doc = json.loads(att_path.read_text(encoding='utf-8'))
            self.assertEqual(doc['schema'], 'prism.hg1-freeze-attestation/v1')
            self.assertFalse(doc['revoked'])
            self.assertEqual(doc['payload']['approval_mode'], 'trustful')

            with patch.dict(os.environ, {'HOME': str(worker_home)}):
                # Valid path: Worker HOME has no Personal ledger / private key.
                res = oracle_runner.run_work_oracle(
                    repo, head, head, 'W_digital', repo_id=repo_id, freeze_attestation=att_path,
                )
                self.assertTrue(res['freeze_verified'])
                self.assertTrue(res['work_released'])
                self.assertEqual(res['gate']['result'], 'Pass')
                self.assertFalse(res.get('can_promote', False))
                self.assertFalse(res.get('can_approve_from_file', False))

                def reject(label: str, path: Path, needle: str, **kw) -> None:
                    with self.assertRaises(ValueError, msg=label) as ctx:
                        approval.verify_freeze_attestation(repo, path, **kw)
                    self.assertIn(needle, str(ctx.exception), msg=label)

                ok = {'repo_id': repo_id, 'merged': head, 'work_id': 'W_digital'}
                reject('different repo_id', att_path, 'repository_id mismatch',
                       **{**ok, 'repo_id': repo_id + 1})
                reject('different frozen commit', att_path, 'merged_sha does not match',
                       **{**ok, 'merged': '1' * 40})
                reject('expired', att_path, 'expired',
                       **{**ok, 'now': int(doc['payload']['expires_at']) + 10})
                reject('issued in future', att_path, 'issued_at is in the future',
                       **{**ok, 'now': int(doc['payload']['issued_at']) - 3600})
                reject('revoked flag', _att_variant(
                    base, doc, 'revoked.json', lambda d: d.__setitem__('revoked', True),
                    recompute=False), 'revoked', **ok)
                reject('tampered payload (stale digest)', _att_variant(
                    base, doc, 'tampered.json',
                    lambda d: d['payload'].__setitem__('epoch', 99),
                    recompute=False), 'tampered HG1 freeze attestation payload digest', **ok)
                reject('epoch forged + signature now invalid', _att_variant(
                    base, doc, 'epoch_forged.json',
                    lambda d: d['payload'].__setitem__('epoch', 99)), 'signature', **ok)
                reject('owner_public missing', _att_variant(
                    base, doc, 'owner_missing.json',
                    lambda d: d['payload'].pop('owner_public')), 'freeze attestation payload', **ok)
                reject('owner_public empty', _att_variant(
                    base, doc, 'owner_empty.json',
                    lambda d: d['payload'].__setitem__('owner_public', {})), 'trustful registration', **ok)
                reject('unknown work', att_path, 'not unlocked', **{**ok, 'work_id': 'W_nope'})

                # Epoch cross-check sits *after* signature verification, so
                # isolating it requires neutralising only the signature step;
                # the digest/repo/epoch comparisons against the frozen
                # governance tree still run for real.
                epoch_path = _att_variant(
                    base, doc, 'epoch99.json', lambda d: d['payload'].__setitem__('epoch', 99))
                with patch.object(approval, '_verify_freeze_attestation_trustful', lambda *a, **k: None):
                    reject('epoch disagrees with frozen plan', epoch_path,
                           'epoch disagrees', **ok)

                # Group/world-writable attestation file is refused.
                writable = base / 'writable.json'
                writable.write_bytes(att_path.read_bytes())
                writable.chmod(0o666)
                reject('writable attestation', writable, 'must not be group- or world-writable', **ok)

                # Candidate outside the frozen write_scope is refused even
                # with a fully valid attestation.
                (repo / 'workspace/outside.txt').write_text('outside scope\n', encoding='utf-8')
                _git(repo, 'add', '.')
                _git(repo, 'commit', '-m', 'touch outside write_scope')
                outside_cand = _git(repo, 'rev-parse', 'HEAD')
                with self.assertRaises(ValueError) as ctx_scope:
                    oracle_runner.run_work_oracle(
                        repo, head, outside_cand, 'W_digital',
                        repo_id=repo_id, freeze_attestation=att_path,
                    )
                self.assertIn('change outside write_scope: workspace/outside.txt',
                              str(ctx_scope.exception))

    # =====================================================================
    # P1-03: Receipt resume restores results; stale re-executes, tamper fails closed
    # =====================================================================
    def test_p1_03_receipt_reuse_restores_results_and_stale_reexecutes(self):
        with TemporaryDirectory(prefix='prism-l3-p103-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True, with_integration=True)
            head = info['head']
            receipts_p = base / 'receipts.json'
            art_dir = base / 'arts'

            rep1 = oracle_runner.run_chip_dag(
                repo, head, head, allow_unfrozen_dry_run=True,
                receipts_out=receipts_p, artifacts_out=art_dir,
            )
            self.assertEqual(rep1['executed_works'], ['W_digital'])
            self.assertEqual(rep1['work_results']['W_digital']['gate']['result'], 'Pass')
            self.assertEqual(rep1['integration_results']['I_top']['gate']['result'], 'Pass')
            self.assertTrue(rep1['work_results']['W_digital']['archived_artifacts']['files'])
            self.assertTrue(rep1['integration_results']['I_top']['archived_artifacts']['files'])

            # Resume from the valid bundle: nothing re-executes, but
            # work/integration results and per-node archived_artifacts are
            # restored byte-for-byte instead of coming back empty (P1-03).
            rep2 = oracle_runner.run_chip_dag(
                repo, head, head, allow_unfrozen_dry_run=True, receipts_in=receipts_p,
            )
            self.assertEqual(rep2['executed_works'], [])
            self.assertEqual(rep2['reused_works'], ['W_digital'])
            self.assertEqual(rep2['work_results']['W_digital']['gate'], rep1['work_results']['W_digital']['gate'])
            self.assertEqual(rep2['integration_results']['I_top']['gate'], rep1['integration_results']['I_top']['gate'])
            self.assertTrue(rep2['integration_results']['I_top'].get('reused'))
            self.assertEqual(
                rep2['work_results']['W_digital']['archived_artifacts'],
                rep1['work_results']['W_digital']['archived_artifacts'],
            )
            self.assertEqual(
                rep2['integration_results']['I_top']['archived_artifacts'],
                rep1['integration_results']['I_top']['archived_artifacts'],
            )

            # Stale receipts (candidate design changed inside write_scope)
            # must not be reused: the affected Work re-executes.
            (repo / 'workspace/cells/W_digital/design.json').write_text(
                json.dumps({'ok': True, 'area_um2': 11000, 'idd_ua': 70}) + '\n', encoding='utf-8')
            _git(repo, 'add', '.')
            _git(repo, 'commit', '-m', 'design tweak')
            cand = _git(repo, 'rev-parse', 'HEAD')
            rep_stale = oracle_runner.run_chip_dag(
                repo, head, cand, allow_unfrozen_dry_run=True,
                receipts_in=receipts_p, artifacts_out=base / 'arts_stale',
            )
            self.assertEqual(rep_stale['executed_works'], ['W_digital'])
            self.assertEqual(rep_stale['reused_works'], [])
            self.assertEqual(rep_stale['work_results']['W_digital']['gate']['result'], 'Pass')
            self.assertTrue(rep_stale['work_results']['W_digital']['archived_artifacts']['files'])
            self.assertFalse(rep_stale['integration_results']['I_top'].get('reused'))
            self.assertEqual(rep_stale['integration_results']['I_top']['gate']['result'], 'Pass')
            self.assertTrue(rep_stale['integration_results']['I_top']['archived_artifacts']['files'])

            # Tampered receipt body (receipt digest no longer matches) fails
            # closed instead of silently reusing or fabricating evidence.
            bundle = json.loads(receipts_p.read_text(encoding='utf-8'))
            bundle['receipts']['W_digital']['receipt']['measurement']['checks']['func_tb'] = 'Fail'
            tampered_p = base / 'receipts_tampered.json'
            tampered_p.write_bytes(canonical(bundle))
            with self.assertRaises(ValueError) as ctx_tamper:
                oracle_runner.run_chip_dag(
                    repo, head, head, allow_unfrozen_dry_run=True, receipts_in=tampered_p)
            self.assertIn('tampered Work receipt digest', str(ctx_tamper.exception))

            # Syntactically broken bundle is refused (JSONDecodeError is a
            # ValueError), never treated as an empty-but-valid resume.
            garbage_p = base / 'receipts_garbage.json'
            garbage_p.write_text('not json{{{', encoding='utf-8')
            with self.assertRaises(ValueError):
                oracle_runner.run_chip_dag(
                    repo, head, head, allow_unfrozen_dry_run=True, receipts_in=garbage_p)

    # =====================================================================
    # P1-04: Strict two-phase challenge -- target change, expiry, replay
    # (disposable fake authenticator; real YubiKey touch is NOT exercised)
    # =====================================================================
    def test_p1_04_strict_challenge_target_change_expiry_and_replay(self):
        with TemporaryDirectory(prefix='prism-l3-p104-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            repo_id = 55704
            engine_sha, ci_sha = 'a' * 40, 'b' * 40

            art_dir = base / 'arts'
            dag_rep = oracle_runner.run_chip_dag(
                repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=art_dir)
            dag_rep['freeze_verified'] = True
            dag_p, hg1_p = base / 'dag.json', base / 'hg1.json'
            hg1_m = {
                'schema': 'prism.hg1-manifest/v1', 'project': 'r23-audit', 'epoch': 1,
                'commit_sha': head, 'plan_sha256': dag_rep['plan_sha256'],
            }
            dag_p.write_bytes(canonical(dag_rep))
            hg1_p.write_bytes(canonical(hg1_m))
            l0_p = base / 'layer0.json'
            l0_res = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir,
                spent_usd_cents=0, spent_cpu_minutes=0, output_path=l0_p,
            )
            self.assertTrue(l0_res['all_can_tapeout'])
            self.assertFalse(l0_res['can_tapeout'])

            audit_doc = {
                'schema': 'prism.hg2-reviewer-audit/v1',
                'candidate_id': l0_res['layer0']['candidate_id'],
                'reviewer_model': 'openai-codex/gpt-6.3-astra:high',
                'verdict': 'PASS_TO_HUMAN',
                'integrity_checks': {
                    'hg1_oracle_intact': True, 'test_conditions_valid': True,
                    'physical_sanity_ok': True, 'no_margin_cliff': True,
                },
                'findings': [],
                'waivers': [],
                'recommendation': 'APPROVE_TAPEOUT',
                'rationale': 'All checks verified (disposable-key E2E)',
            }
            audit_p = base / 'audit.json'
            audit_p.write_bytes(canonical(audit_doc))
            models_p = base / 'models.json'
            models_p.write_bytes(canonical(info['prism']))
            hg2_m_p = base / 'hg2_manifest.json'
            hg2_m_p.write_bytes(canonical(build_manifest(l0_res['layer0'], audit_doc, info['prism']['models'])))
            assertion_p = base / 'assertion.json'
            assertion_p.write_bytes(canonical(
                {'authenticatorData': 'AA==', 'clientDataJSON': 'AA==', 'signature': 'AA=='}))

            with patch.dict(os.environ, {'HOME': str(fake_home)}):
                yk_id = {'rp': personal.RP, 'credential': 'abcd1234', 'user_id': '9' * 64}
                personal.register_owner(repo, {
                    'schema': personal.YUBIKEY,
                    'repo': 'eleva4890/r23-audit-chip',
                    'repo_id': repo_id,
                    'approver': 'strict-op',
                    **yk_id,
                    'fingerprint': digest(yk_id),
                }, mode='chip')
                fake_freeze = {
                    'schema': 'prism.personal-freeze/v1',
                    'epoch': 1,
                    'repository_id': repo_id,
                    'subject_sha256': '4' * 64,
                    'decision_sha256': '5' * 64,
                    'merged_sha': head,
                    'contract_sha256': '6' * 64,
                    'hg1_manifest_sha256': digest(hg1_m),
                    'ralplan_sha256': '7' * 64,
                    'work': ['W_digital'],
                }
                fake_last = {
                    'checkpoint': True,
                    'response': {'signed': {'decision': 'Approve', 'subject': {'ci': {'merge_sha': head}}}},
                }
                verified: list[str] = []

                def _fake_verify(_own, challenge_bytes, _assertion):
                    verified.append(challenge_bytes.hex())

                def record(decision: str, challenge_hex: str, now: int):
                    return hg2_chip.record(
                        repo, repo_id, base, engine_sha, ci_sha,
                        layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                        hg2_manifest_path=hg2_m_p, human_decision=decision,
                        confirm_subject=sub_sha, hg1_commit=head, artifacts_dir=art_dir,
                        dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                        webauthn_assertion_path=assertion_p, challenge_sha256=challenge_hex,
                        now_override=now,
                    )

                with (
                    patch.object(hg2_chip.release, 'verify_local'),
                    patch.object(personal, 'history', return_value=(fake_last, 1, 'frozen')),
                    patch.object(approval, 'verify_oracle_freeze_locked', return_value=fake_freeze),
                    patch.object(webauthn, 'verify_chip_hg2', side_effect=_fake_verify),
                ):
                    insp = hg2_chip.inspect_hg2(
                        repo, repo_id, base, engine_sha, ci_sha,
                        layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                        hg2_manifest_path=hg2_m_p, hg1_commit=head, artifacts_dir=art_dir,
                        dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    )
                    sub_sha = insp['subject_sha256']

                    # Phase 1: prepare at t=1000 (ttl 60s).
                    prep = hg2_chip.prepare_strict_challenge(
                        repo, repo_id, base, engine_sha, ci_sha,
                        layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                        hg2_manifest_path=hg2_m_p, human_decision='APPROVE_TAPEOUT',
                        confirm_subject=sub_sha, hg1_commit=head, artifacts_dir=art_dir,
                        dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                        ttl_sec=60, now_override=1000,
                    )
                    ch_hex = prep['challenge_sha256']

                    # Target change: same challenge, flipped decision -> refused.
                    with self.assertRaises(ValueError) as ctx_target:
                        record('SCRAP_AND_REBUILD', ch_hex, 1045)
                    self.assertIn('changed since --prepare-challenge', str(ctx_target.exception))

                    # The refused attempt must not consume the challenge:
                    # the original decision still records at a later wall-clock.
                    rec = record('APPROVE_TAPEOUT', ch_hex, 1045)
                    self.assertEqual(rec['status'], 'hg2_recorded')
                    self.assertIn(ch_hex, verified)
                    self.assertFalse(rec.get('can_tapeout', False))
                    self.assertFalse(rec.get('can_ship', False))

                    # Replay of the consumed challenge -> refused, and the
                    # single-use consumed marker exists on disk.
                    with self.assertRaises(ValueError) as ctx_replay:
                        record('APPROVE_TAPEOUT', ch_hex, 1050)
                    self.assertIn('consumed', str(ctx_replay.exception))
                    folder = personal.directory(repo, repo_id)
                    consumed = folder / f'hg2-challenge-{ch_hex[:16]}.consumed.json'
                    self.assertTrue(consumed.is_file(), str(consumed))
                    marker = json.loads(consumed.read_text(encoding='utf-8'))
                    self.assertEqual(marker['schema'], 'prism.chip-hg2-challenge-consumed/v1')
                    self.assertEqual(marker['challenge_sha256'], ch_hex)

                    # Fresh challenge, submitted after its TTL -> expired.
                    prep2 = hg2_chip.prepare_strict_challenge(
                        repo, repo_id, base, engine_sha, ci_sha,
                        layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                        hg2_manifest_path=hg2_m_p, human_decision='APPROVE_TAPEOUT',
                        confirm_subject=sub_sha, hg1_commit=head, artifacts_dir=art_dir,
                        dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                        ttl_sec=60, now_override=2000,
                    )
                    with self.assertRaises(ValueError) as ctx_exp:
                        record('APPROVE_TAPEOUT', prep2['challenge_sha256'], 2061)
                    self.assertIn('expired', str(ctx_exp.exception))
                    self.assertNotIn(prep2['challenge_sha256'], verified,
                                     'expired challenge must never reach the authenticator')


if __name__ == '__main__':
    unittest.main()
