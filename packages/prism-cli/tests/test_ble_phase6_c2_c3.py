"""Regression and security tests for BLE Field Proposal Phase 6 (C-2 Gate Fresh Receipt & C-3 Measurement Tolerance)."""
from __future__ import annotations

import copy
from pathlib import Path
import tempfile
import unittest

from prism_core.hg2_dossier import compare_must_checks_with_tolerance
from prism_runtime.hg2_fresh_receipt import (
    issue_fresh_verification_receipt,
    verify_fresh_verification_receipt,
)


class Phase6C3ToleranceTests(unittest.TestCase):
    def _row(self, measured: str, *, passed: bool = True) -> dict[str, object]:
        return {
            'contract_id': 'W_rf',
            'metric': 'budget.area_um2',
            'must_limit': '<= 500',
            'worst_measured': measured,
            'worst_corner': 'tt',
            'margin': '+100',
            'passed': passed,
            'ci_ref': 'ci#W_rf.budget.area_um2',
        }

    def test_tolerance_accepts_within_bound_and_rejects_beyond_bound_or_pass_flip(self) -> None:
        a = [self._row('100', passed=True)]
        b = [self._row('104', passed=True)]
        # Default tolerance 0 -> strict mismatch
        errs0 = compare_must_checks_with_tolerance(a, b)
        self.assertEqual(len(errs0), 1)
        self.assertIn("initial='100'", errs0[0])
        self.assertIn("fresh='104'", errs0[0])
        self.assertIn('diff=4', errs0[0])

        # Registered tolerance 5 -> PASS
        errs5 = compare_must_checks_with_tolerance(a, b, tolerances={'W_rf.budget.area_um2': 5})
        self.assertEqual(errs5, [])

        # Beyond tolerance -> FAIL with both values
        c = [self._row('110', passed=True)]
        errs_over = compare_must_checks_with_tolerance(a, c, tolerances={'W_rf.budget.area_um2': 5})
        self.assertEqual(len(errs_over), 1)
        self.assertIn('diff=10', errs_over[0])

        # Pass/Fail flip -> ALWAYS rejected regardless of tolerance
        d = [self._row('101', passed=False)]
        errs_flip = compare_must_checks_with_tolerance(a, d, tolerances={'W_rf.budget.area_um2': 999})
        self.assertTrue(any('passed mismatch' in e for e in errs_flip))


class Phase6C2FreshReceiptTests(unittest.TestCase):
    def test_gate_signed_receipt_verifies_and_rejects_expiry_tamper_and_binding_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / 'personal'
            fresh_l0 = {'schema': 'prism.hg2-layer0/v1', 'all_can_tapeout': True, 'nodes': []}
            kwargs = {
                'frozen_commit': '1' * 40,
                'candidate_commit': '2' * 40,
                'plan_sha256': '3' * 64,
                'oracle_tree_sha256': '4' * 64,
                'toolchain_provenance_sha256': '5' * 64,
                'budget_ledger_sha256': '6' * 64,
                'layer0_sha256': '7' * 64,
                'owner_fingerprint': 'owner-fp-1',
                'engine_sha': 'ace9c19b',
            }
            receipt = issue_fresh_verification_receipt(
                folder, **kwargs, fresh_l0=fresh_l0, ttl_sec=7200, now=1_700_000_000,
            )

            expected_kwargs = {f'expected_{k}': v for k, v in kwargs.items()}
            # Valid within TTL
            out = verify_fresh_verification_receipt(folder, receipt, **expected_kwargs, now=1_700_001_000)
            self.assertEqual(out, fresh_l0)

            # Expired -> rejected
            with self.assertRaisesRegex(ValueError, 'expired'):
                verify_fresh_verification_receipt(folder, receipt, **expected_kwargs, now=1_700_007_201)

            # Tampered fresh_l0 -> rejected
            tampered = copy.deepcopy(receipt)
            tampered['fresh_l0']['all_can_tapeout'] = False
            with self.assertRaisesRegex(ValueError, 'fresh_l0_sha256 mismatch'):
                verify_fresh_verification_receipt(folder, tampered, **expected_kwargs, now=1_700_001_000)

            # Binding drift (e.g. oracle_tree_sha256 or engine_sha changed) -> rejected
            drifted = dict(expected_kwargs, expected_oracle_tree_sha256='f' * 64)
            with self.assertRaisesRegex(ValueError, 'binding mismatch on oracle_tree_sha256'):
                verify_fresh_verification_receipt(folder, receipt, **drifted, now=1_700_001_000)

            drifted_eng = dict(expected_kwargs, expected_engine_sha='deadbeef')
            with self.assertRaisesRegex(ValueError, 'binding mismatch on engine_sha'):
                verify_fresh_verification_receipt(folder, receipt, **drifted_eng, now=1_700_001_000)

            # Forged key from another folder -> rejected
            other_folder = Path(td) / 'attacker'
            forged = issue_fresh_verification_receipt(
                other_folder, **kwargs, fresh_l0=fresh_l0, ttl_sec=7200, now=1_700_000_000,
            )
            with self.assertRaisesRegex(ValueError, 'untrusted key'):
                verify_fresh_verification_receipt(folder, forged, **expected_kwargs, now=1_700_001_000)


if __name__ == '__main__':
    unittest.main()
