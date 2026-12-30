from pathlib import Path
import os
import json
import tempfile
import unittest
from unittest.mock import patch
from subprocess import CalledProcessError, run

from test_hg2_dossier import _layer0, _audit, MODELS
from prism_core.hg2_dossier import build_manifest, evaluate_human_decision
from prism_core.schemas import validate_structured_output
from prism_core.pre_hg1_interview import resolve_interview_policy
from prism_runtime import verification_release as vr


class BlockedReview(unittest.TestCase):
    def audit(self, verdict='BLOCK'):
        f = dict(_audit()['findings'][0], id='F-008', severity='P1', waiver_id=None)
        audit = _audit(verdict=verdict, findings=[f], waivers=[])
        return audit

    def test_block_dossier_including_unwaived_p1(self):
        a = self.audit()
        a['findings'][:0] = [dict(a['findings'][0], severity='P0', id=f'F-{i:03d}') for i in range(1, 8)]
        layer = _layer0(all_ok=False)
        self.assertTrue(validate_structured_output('hg2_reviewer_audit', a, models=MODELS, layer0=layer)['valid'])
        m = build_manifest(layer, a, MODELS)
        self.assertEqual(m['layer1_reviewer']['unwaived_p1_ids'], ['F-008'])
        self.assertEqual(m['layer1_reviewer']['p0_count'], 7)
        self.assertEqual(m['required_waiver_ids'], [])
        self.assertFalse(evaluate_human_decision(m, 'APPROVE_TAPEOUT', verified_hardware_signature=True)['allowed'])
        from prism_runtime.brief import hg2_reviewer_audit
        self.assertIn('F-008', hg2_reviewer_audit(m, a))

    def test_no_ship_even_on_reviewer_override(self):
        m = build_manifest(_layer0(), self.audit(), MODELS)
        self.assertEqual(m['escalation_state'], 'BLOCKED_REVIEWER')
        for accepted in ([], ['F-008']):
            self.assertFalse(evaluate_human_decision(m, 'APPROVE_TAPEOUT', override_reviewer_block=True,
                accepted_waiver_ids=accepted, override_reason='disputed', verified_hardware_signature=True)['allowed'])

    def test_no_silent_waiver(self):
        for verdict, wid in [('ESCALATE_WITH_WAIVERS', None), ('PASS_TO_HUMAN', None), ('BLOCK', 'NO-SUCH-ID')]:
            a = self.audit(verdict)
            a['findings'][0]['waiver_id'] = wid
            self.assertFalse(validate_structured_output('hg2_reviewer_audit', a, models=MODELS)['valid'])
            with self.assertRaises(ValueError):
                build_manifest(_layer0(), a, MODELS)

    def test_bound_packet_matches_reviewer_and_layer0(self):
        from prism_core.canonical import digest
        a = self.audit()
        layer = dict(candidate_id=a['candidate_id'], all_can_tapeout=False)
        facts = dict(layer0=layer,layer0_sha256=digest(layer),reviewer_model=a['reviewer_model'])
        packet = dict(schema='prism.chip-review-request/v1',facts=facts,facts_sha256=digest(facts))
        def valid():
            return validate_structured_output('hg2_reviewer_audit', a, models=MODELS, chip_review=packet)['valid']
        self.assertTrue(valid())
        facts['reviewer_model'] = MODELS['prism-builder']
        packet['facts_sha256'] = digest(facts)
        self.assertFalse(valid())
        facts['reviewer_model'] = a['reviewer_model']
        packet['facts_sha256'] = digest(facts)
        layer['all_can_tapeout'] = True
        self.assertFalse(valid())

    def test_reviewer_is_not_self_selected(self):
        a = self.audit()
        a['reviewer_model'] = MODELS['prism-architect']
        self.assertFalse(validate_structured_output('hg2_reviewer_audit', a, models=MODELS)['valid'])

    def test_interview_skip_policy(self):
        explicit = resolve_interview_policy(allow_skipped=True, cli_max_ambiguity_permille=350,
                                            cli_min_dimension_clarity_permille=700)
        self.assertEqual(resolve_interview_policy(allow_skipped=True), explicit)
        self.assertEqual(resolve_interview_policy()['max_ambiguity_permille'], 150)
        with self.assertRaises(ValueError):
            resolve_interview_policy(cli_max_ambiguity_permille=350)

class ReleaseLookup(unittest.TestCase):
    def test_auth_required_retries_once_only_for_public_read(self):
        from types import SimpleNamespace
        payload = json.dumps(dict(name=vr.BRANCH, protected=True, commit={'sha':'a'*40})).encode()
        with patch.object(vr.subprocess, 'run', side_effect=CalledProcessError(4, 'gh')), \
             patch.object(vr, '_public_branch', return_value=payload) as get:
            self.assertEqual(vr.remote_head(77), 'a'*40)
            get.assert_called_once_with('repositories/77/branches/prism%2Fverification%2Fepoch-1')
            for bad in [payload.replace(b'true', b'false'), payload.replace(b'epoch-1', b'epoch-2'),
                        payload.replace(b'a'*40, b'abc')]:
                get.return_value = bad
                with self.assertRaises(ValueError):
                    vr.remote_head(77)
        with patch.object(vr, '_public_branch') as get:
            for result in [CalledProcessError(1,'gh'), SimpleNamespace(stdout=payload.replace(b'true',b'false'))]:
                with patch.object(vr.subprocess,'run', side_effect=[result]), self.assertRaises(ValueError):
                    vr.remote_head(77)
            get.assert_not_called()
        with patch.dict(os.environ, GITHUB_REPOSITORY_ID='77', PRISM_VERIFICATION_HEAD='b'*40), \
             patch.object(vr.subprocess,'run') as gh:
            self.assertEqual(vr.remote_head(77, ci=True),'b'*40)
            gh.assert_not_called()

    def test_local_uid_diagnostic(self):
        from hashlib import sha256
        from prism_runtime.distribution_check import diagnose_distribution
        from prism_runtime import epoch_usage
        with tempfile.TemporaryDirectory() as td:
            private = Path(td)
            chip = private/'chip'
            chip.mkdir()
            run(['git','init','-q',str(chip)],check=True)
            directory = private/'shared'
            directory.mkdir()
            ledger = directory/'attempts'
            plan = {'design_contract':{}}
            self.assertEqual(diagnose_distribution(chip, plan)['status'], 'not_configured')
            pub = 'ssh-ed25519 synthetic'
            (private/'oracle-amendment-signer.pub').write_text(pub+' comment')
            (private/'oracle_amendments.json').write_text('[]')
            keys = private/'.prism'
            keys.mkdir()
            (keys/'epoch-accounting.pub').write_text(pub+'-trial')
            (keys/'epoch-accounting').touch(mode=0o600)
            cfg = plan['design_contract']['distribution'] = dict(repository_id=77,
                signer_sha256=sha256(pub.encode()).hexdigest(), ledger_path_sha256=sha256(os.fsencode(ledger)).hexdigest())
            # The hosting Actions repository is not this disposable chip repository.
            with patch.dict(os.environ, GITHUB_REPOSITORY_ID='77',
                            PRISM_EPOCH_LEDGER=str(ledger), PRISM_AMENDMENTS_FOLDER=td), \
                 patch.object(epoch_usage,'accounting_home',return_value=private), \
                 patch('prism_runtime.distribution_check._journal_root'):
                self.assertEqual(diagnose_distribution(chip, plan, 77)['mode'],'single_uid')
                self.assertEqual(diagnose_distribution(chip, plan, 78)['status'],'blocked')
                with patch.dict(os.environ, GITHUB_REPOSITORY_ID='78'):
                    foreign = diagnose_distribution(chip, plan)
                    self.assertEqual(foreign['status'], 'blocked')
                    self.assertIn('distribution', [c['name'] for c in foreign['checks'] if c['status'] == 'FAIL'])
                cfg['accounting_signers']=['2'*64]
                bad = diagnose_distribution(chip,plan)
                self.assertEqual({c['name'] for c in bad['checks'] if c['status']=='FAIL'},
                                 {'attempt_directory','epoch_accounting_key'})
                directory.chmod(0o2770)
                cfg['accounting_signers']=[sha256((pub+'-trial').encode()).hexdigest()]
                good = diagnose_distribution(chip,plan)
                self.assertEqual(good['status'],'local_checks_passed',good)
                self.assertEqual(good['other_uids'],'not_checked')
                self.assertFalse(ledger.exists())
                self.assertFalse(epoch_usage._checkpoint(ledger).parent.exists())
                self.assertFalse(good['can_promote'])
                cfg['ledger_path_sha256']='4'*64
                self.assertEqual(diagnose_distribution(chip,plan)['status'],'blocked')
