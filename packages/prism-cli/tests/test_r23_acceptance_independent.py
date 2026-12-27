"""W1-F3 offline acceptance. All keys, evidence and Git history are disposable."""

import ast
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from prism_core import hg2_dossier
from prism_core.canonical import digest
from prism_core.dag import G1, compile_dag
from prism_core.plan import validate_plan
from prism_core.repo_identity import parse_origin_url, validate_repo_name
from prism_fixtures import commit, git
from prism_runtime import approval, cli, confirmation, doctor, hg2_chip, oracle_runner
from prism_runtime import personal, review_sheet, trials, trustful, webauthn
from prism_runtime.documents import parse_quantities
from prism_runtime.tt_xml import validate_precheck_xml
from tests.test_chip_v1_e2e_r16 import _make_full_chip_repo  # Input generator only.


ENGINE = '3b9166e9b83f0deedd7044c3a60007d1e2db033b'
CI = '9d32e31068d3d6882caf374dade03947d923d426'
REPO_ID = 230731
WORK = 'W_digital'
TOP = 'tt_um_f3_probe'
TOOLS = 'f4a413270d9a64242e5bdbd5275d2f736a76a1e6'
# Independent, ordered input for the SKY26e revision. Do not ask the validator
# for the list against which it will check this XML.
CHECKS = (
    'Magic DRC', 'Magic LEF read', 'KLayout FEOL', 'KLayout BEOL', 'KLayout offgrid',
    'KLayout pin label overlapping drawing', 'KLayout zero area', 'KLayout Checks',
    'Pin check', 'Boundary check', 'Power pin check', 'Layer check', 'Cell name check',
    'urpm/nwell check', 'hvtp/nwell check', 'lvtn/nwell check', 'Analog pin check',
    'Verilog syntax check',
)


def write_json(path, doc):
    path.write_text(json.dumps(doc, sort_keys=True, separators=(',', ':')), encoding='utf-8')
    return path


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def record(tag, body=b''):
    body += b'\0' * (len(body) % 2)
    return struct.pack('>HH', len(body) + 4, tag) + body


STAMP = struct.pack('>12h', *((2026, 7, 1, 12, 0, 0) * 2))
BGNLIB = record(0x0102, STAMP)


def gds(*cells, library=b'F3'):
    """Build GDSII records directly, including real references and their XY."""
    stream = [
        record(0x0002, struct.pack('>H', 600)), BGNLIB, record(0x0206, library),
        record(0x0305, bytes.fromhex('3e4189374bc6a7f0 3944b82fa09b5a54')),
    ]
    for name, refs in cells:
        stream.extend([record(0x0502, STAMP), record(0x0606, name.encode('ascii'))])
        for ref in refs:
            stream.extend([record(0x0A00), record(0x1206, ref.encode('ascii')),
                           record(0x1003, struct.pack('>ii', 0, 0)), record(0x1100)])
        stream.append(record(0x0700))
    return b''.join(stream) + record(0x0400)


def junit(names=CHECKS):
    cases = ''.join(f'<testcase name="{name}"/>' for name in names)
    return f'<testsuites><testsuite failures="0">{cases}</testsuite></testsuites>'


class OfflineCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory(prefix='prism-w1-f3-')))
        self.repo = self.base / 'fixture'
        self.repo.mkdir()
        home = self.base / 'home'
        home.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {
            'HOME': str(home), 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
            'PRISM_FREEZE_ATTESTATION': '',
        }))

    def invoke(self, *args, rc=0):
        out = StringIO()
        with redirect_stdout(out):
            code = cli.main([*map(str, args), '--json'])
        data = json.loads(out.getvalue())
        self.assertEqual(code, rc, (args[0], data.get('error'), data.get('hard_blockers')))
        if 'can_tapeout' in data:
            self.assertIs(data['can_tapeout'], False)
        return data

    def assert_report_only(self, report):
        # These four CLI schemas predate the explicit can_tapeout field.
        # Missing is permitted, JSON null and numeric zero are not.
        self.assertIs(report.get('can_tapeout', False), False)
        self.assertIs(report['can_promote'], False)
        self.assertIs(report['can_approve_from_file'], False)


class GateAcceptance(OfflineCase):
    def setUp(self):
        super().setUp()
        seed = _make_full_chip_repo(self.repo)
        self.head = seed['head']
        self.plan = seed['plan']
        self.contract = read_json(self.repo / 'governance/contract.json')
        self.budget = parse_quantities((self.repo / 'governance/budget.yaml').read_bytes())
        self.att = self.base / 'freeze.json'
        self.archive = self.base / 'archive'
        self.receipts = self.base / 'receipts.json'
        self.manifest = {
            'schema': 'prism.hg1-manifest/v1', 'project': 'f3-local', 'epoch': 1,
            'commit_sha': self.head, 'plan_sha256': digest(self.plan),
        }

    def sign(self, owner, challenge):
        return trustful._sign(self.repo, owner, challenge)

    def freeze(self):
        # Isolate upstream planning and human input. Exercise the actual local
        # key, ballot, replay, activation, export and Worker verification paths.
        profile = {'schema': personal.TRUSTFUL, 'repo': 'local/f3-acceptance',
                   'repo_id': REPO_ID, 'approver': 'test-gate'}
        personal.register_owner(self.repo, profile, mode='chip')
        self.folder = personal.directory(self.repo, REPO_ID)
        self.owner = read_json(self.folder / 'owner.json')
        l1 = oracle_runner.run_l1_oracle(self.repo, self.head)
        subject = {
            'schema': 'prism.personal-hg1-subject/v1', 'domain': 'undine',
            'ci': {'schema': 'prism.ci-subject/v1', 'domain': 'undine',
                   'repository': profile['repo'], 'repository_id': REPO_ID, 'pr': 1,
                   'base_sha': self.head, 'head_sha': self.head, 'merge_sha': self.head,
                   'engine_sha': ENGINE, 'ci_sha': CI, 'run_id': 7, 'attempt': 1,
                   'gate': 'prism.v1-hg1/v1', 'node': 'hg1_skeleton', 'result_sha256': digest(l1)},
            'hg1': {'gate_type': 'hg1_skeleton', 'epoch': 1, 'contract_sha256': digest(self.contract),
                    'plan_sha256': digest(self.plan), 'oracle_tree_sha256': l1['oracle_tree_sha256'],
                    'hg1_manifest_sha256': digest(self.manifest), 'ralplan_sha256': digest(self.head)},
            'fingerprint': self.owner['fingerprint'], 'pi_run_id': str(uuid4()),
            'approver': profile['approver'], 'verdict': 'PASS', 'work': [WORK], 'watchlist': [],
        }
        self.hg1 = write_json(self.base / 'hg1.json', self.manifest)
        with patch.object(confirmation, '_v1_subject',
                          return_value=(subject, l1, digest(self.manifest), 'synthetic W1-F3')):
            confirmation.confirm_v1_trustful(
                self.repo, REPO_ID, self.base, ENGINE, CI, write_json(self.base / 'l1.json', l1),
                'Approve', ralplan_path=write_json(self.base / 'plan.json', self.plan),
                hg1_manifest_path=self.hg1, prompt=lambda _: {'confirm': True, 'feedback': {}},
                authenticate=self.sign,
            )
        result = approval.activate_v1_freeze(self.repo, REPO_ID, self.head, freeze_attestation_out=self.att)
        self.assertIs(result['can_tapeout'], False)
        self.assertEqual(read_json(self.att)['schema'], 'prism.hg1-freeze-attestation/v1')

    def run_dag(self, *args):
        data = self.invoke('oracle-dag', '--root', self.repo, '--frozen', self.head,
                           '--repo-id', REPO_ID, '--freeze-attestation', self.att,
                           '--artifacts-out', self.archive, '--progress-out', self.base / 'progress.json',
                           *args)
        self.assertIs(data['freeze_verified'], True)
        self.assertEqual(data['integration_results']['I_top']['gate']['result'], 'Pass')
        return data

    def layer_cli(self, report, *args, rc=0):
        extra = list(args)
        if '--spent-usd-cents' not in extra:
            extra.extend(['--spent-usd-cents', '0'])
        if '--spent-cpu-minutes' not in extra:
            extra.extend(['--spent-cpu-minutes', '0'])
        data = self.invoke('hg2-layer0', '--root', self.repo, '--hg1-manifest', self.hg1,
                           '--dag-report', write_json(self.base / 'dag.json', report), *extra, rc=rc)
        if rc != 2:
            self.assertIs(data['can_tapeout'], False)
            self.assertIs(data['all_can_tapeout'], rc == 0)
        return data

    def unarchived_dag(self):
        self.freeze()
        report = self.invoke('oracle-dag', '--root', self.repo, '--frozen', self.head,
                             '--repo-id', REPO_ID, '--freeze-attestation', self.att,
                             '--progress-out', self.base / 'progress.json')
        self.assertNotIn('artifact_manifest_sha256', report)
        return report

    def test_p0_01_pex_cannot_share_top_or_work_gds_digest(self):
        report = self.unarchived_dag()
        good = self.layer_cli(report)['layer0']
        original = report['integration_results']['I_top']['measurement']['artifacts']
        work = report['work_results'][WORK]['measurement']['artifacts']
        self.assertEqual(len({original['final_gds'], original['extracted_netlist'], work['dut.gds']}), 3)
        for source, value in [('top', original['final_gds']), ('work', work['dut.gds'])]:
            with self.subTest(source=source):
                altered = deepcopy(report)
                top = altered['integration_results']['I_top']
                top['measurement']['artifacts']['extracted_netlist'] = value
                if 'measurement_sha256' in top:
                    top['measurement_sha256'] = digest(top['measurement'])
                layer = self.layer_cli(altered, rc=1)['layer0']
                self.assertEqual(layer['nodes'], good['nodes'])
                self.assertEqual(layer['tapeout_artifacts']['final_gds_sha256'], original['final_gds'])
                self.assertEqual(layer['tapeout_artifacts']['extracted_netlist_sha256'], 'MISSING')
                self.assertEqual(layer['missing_artifacts'], ['extracted_netlist'])
                self.assertIn('artifact_class_collision:extracted_netlist', ' '.join(layer['hard_blockers']))

    def test_p0_01_work_gds_cannot_replace_missing_pex(self):
        # Leave the Work measurement intact. Its generic 'dut' is the hash
        # of dut.gds, not a netlist. Remove only the top PEX evidence.
        report = self.unarchived_dag()
        work = report['work_results'][WORK]['measurement']['artifacts']
        self.assertEqual(work['dut'], work['dut.gds'])
        self.assertEqual(set(work), {'dut', 'dut.gds'})
        top = report['integration_results']['I_top']
        artifacts = top['measurement']['artifacts']
        self.assertEqual(set(artifacts), {'final_gds', 'extracted_netlist'})
        good = self.layer_cli(report)['layer0']
        self.assertEqual(good['tapeout_artifacts']['extracted_netlist_sha256'], artifacts['extracted_netlist'])
        self.assertNotEqual(work['dut'], artifacts.pop('extracted_netlist'))
        # Exercise the conversion boundary with the incomplete report. Keep
        # measurement metadata consistent without changing any signed inputs.
        if 'measurement_sha256' in top:
            top['measurement_sha256'] = digest(top['measurement'])
        result = hg2_chip.build_layer0_from_dag(
            self.repo, write_json(self.base / 'missing-pex.json', report), self.hg1,
            spent_usd_cents=0, spent_cpu_minutes=0)
        layer = result['layer0']
        self.assertIs(result['can_tapeout'], False)
        self.assertEqual(
            (layer['all_can_tapeout'], layer['tapeout_artifacts']['extracted_netlist_sha256'],
             layer.get('missing_artifacts'), layer['hard_blockers'] == []),
            (False, 'MISSING', ['extracted_netlist'], False),
            f'Work dut.gds SHA-256 = {work["dut.gds"]}')
        self.layer_cli(report, rc=1)

    def test_p0_02_manifest_binding_disk_and_measurement(self):
        self.freeze()
        report = self.run_dag()
        flag = ('--artifacts-dir', self.archive)
        ok = self.layer_cli(report, *flag)
        self.assertEqual(ok['verified_archived_artifacts'], 3)
        omitted = self.layer_cli(report, rc=1)
        self.assertIn('unverified_archived_artifacts', ' '.join(omitted['hard_blockers']))

        path = self.archive / 'artifact_manifest.json'
        doc = read_json(path)
        self.assertEqual(digest(doc), report['artifact_manifest_sha256'])
        node = doc['nodes']['I_top']
        meta = node['files']['final_gds.gds']
        replacement = gds((TOP, ()))
        (self.archive / meta['relpath']).write_bytes(replacement)
        self.assertIn('tampered on disk', self.layer_cli(report, *flag, rc=2)['error'])
        node['total_bytes'] += len(replacement) - meta['bytes']
        meta.update(sha256=sha256(replacement).hexdigest(), bytes=len(replacement))
        write_json(path, doc)
        self.assertIn('artifact_manifest_sha256 mismatch', self.layer_cli(report, *flag, rc=2)['error'])
        rebound = dict(report, artifact_manifest_sha256=digest(doc))
        self.assertIn('disagrees with oracle measurement', self.layer_cli(rebound, *flag, rc=2)['error'])

    def test_p1_01_signed_scope_epoch_expiry_ownership_and_revocation(self):
        self.freeze()
        original = read_json(self.att)
        self.assertEqual(self.att.stat().st_mode & 0o022, 0)

        def verify(**overrides):
            args = dict(repo_id=REPO_ID, merged=self.head, work_id=WORK)
            return approval.verify_freeze_attestation(self.repo, self.att, **(args | overrides))

        with patch.object(personal, 'directory', side_effect=AssertionError('Worker accessed Personal')):
            work = self.invoke('oracle-work', '--root', self.repo, '--frozen', self.head, '--work', WORK,
                               '--repo-id', REPO_ID, '--freeze-attestation', self.att)
        self.assertIs(work['freeze_verified'], True)
        self.assertEqual(work['gate']['result'], 'Pass')
        expires = original['payload']['expires_at']
        self.assertEqual(verify(now=expires)['epoch'], 1)
        for params, reason in [
            ({'repo_id': REPO_ID + 1}, 'repository_id mismatch'),
            ({'now': expires + 1}, 'expired'), ({'work_id': 'W_unlisted'}, 'not unlocked'),
        ]:
            with self.subTest(params=params), self.assertRaisesRegex(ValueError, reason):
                verify(**params)
        # Sign the negative controls so a digest or signature error cannot mask
        # missing epoch / write-scope validation.
        for change, reason in [
            ({'epoch': 2}, 'epoch disagrees'), ({'work_scopes': {}}, 'write_scope mismatch'),
            ({'work_scopes': {WORK: ['workspace/other']}}, 'write_scope mismatch'),
        ]:
            doc = deepcopy(original)
            doc['payload'].update(change)
            doc['payload_sha256'] = digest(doc['payload'])
            doc['proof']['signature'] = approval._sign_freeze_attestation_trustful(
                self.folder, self.owner, doc['payload_sha256'])
            write_json(self.att, doc)
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                verify()
        write_json(self.att, {k: v for k, v in original.items() if k != 'proof'})
        with self.assertRaisesRegex(ValueError, 'expected exactly'):
            verify()
        write_json(self.att, original)
        with patch.object(approval.pwd, 'getpwuid', return_value=SimpleNamespace(pw_name='prism-worker')):
            with self.assertRaisesRegex(ValueError, 'cannot own'):
                verify()
        self.att.chmod(0o666)
        with self.assertRaisesRegex(ValueError, 'writable'):
            verify()
        self.att.chmod(0o644)
        confirmation.revoke(self.repo, REPO_ID, mode='chip', method=personal.TRUSTFUL,
                            prompt=lambda _: {'confirm': True, 'feedback': {}}, authenticate=self.sign)
        self.assertIs(read_json(self.att)['revoked'], True)
        with self.assertRaisesRegex(ValueError, 'revoked'):
            verify()
        self.att.unlink()
        with self.assertRaisesRegex(ValueError, 'missing'):
            verify()

    def test_p1_02_apply_reviewed_range_and_detect_drift(self):
        commits = []
        for i, name in enumerate(('alpha', 'beta', 'gamma')):
            (self.repo / name).write_text(f'variant {i}\n', encoding='utf-8')
            commits.append(commit(self.repo, name))
        tree = git(self.repo, 'rev-parse', 'HEAD^{tree}')
        chain = trials.verify_trial_chain(self.repo, self.head, commits[-1])
        span = f'{self.head}..{commits[-1]}'
        self.assertEqual(chain['trial_commits'], commits)
        self.assertEqual(chain['commit_range'], span)
        self.assertEqual(chain['apply_hint'], f'git cherry-pick {span}')
        self.assertEqual(chain['winning_tree_sha'], tree)
        git(self.repo, 'switch', '-qc', 'reapply', self.head)
        git(self.repo, 'cherry-pick', span)
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD^{tree}'), tree)
        git(self.repo, 'switch', '-qc', 'drift', self.head)
        (self.repo / 'other').write_text('diverged\n', encoding='utf-8')
        drifted = commit(self.repo, 'independent change')
        with self.assertRaisesRegex(ValueError, 'base drifted'):
            trials.verify_trial_chain(self.repo, drifted, commits[-1])

    def test_p1_03_reused_evidence_rehashes_to_same_layer0(self):
        self.freeze()
        fresh = self.run_dag('--receipts-out', self.receipts)
        before = self.layer_cli(fresh, '--artifacts-dir', self.archive)
        resumed = self.run_dag('--receipts-in', self.receipts)
        self.assertEqual(resumed['executed_works'], [])
        self.assertEqual(resumed['reused_works'], [WORK])
        for section, name in [('work_results', WORK), ('integration_results', 'I_top')]:
            old, new = fresh[section][name], resumed[section][name]
            self.assertIs(new['reused'], True)
            self.assertEqual(new['measurement'], old['measurement'])
            self.assertTrue(old['archived_artifacts']['files'])
            self.assertEqual(new['archived_artifacts'], old['archived_artifacts'])
        self.assertEqual(resumed['artifact_manifest_sha256'], fresh['artifact_manifest_sha256'])
        # RC-04 (Decision B1): Official Layer-0 blocks reused unsigned receipts by default.
        blocked_reused = self.layer_cli(resumed, '--artifacts-dir', self.archive, rc=1)
        self.assertIn('unverified_reused_receipts', ' '.join(blocked_reused['hard_blockers']))
        # Diagnostic opt-in preserves P1-03 rehash equivalence.
        after = self.layer_cli(resumed, '--artifacts-dir', self.archive, '--allow-reused-receipts')
        for key in ('final_gds_sha256', 'extracted_netlist_sha256'):
            self.assertEqual(before['layer0']['tapeout_artifacts'][key], after['layer0']['tapeout_artifacts'][key])
        for key in ('nodes', 'must_checks', 'all_can_tapeout', 'hard_blockers'):
            self.assertEqual(before['layer0'][key], after['layer0'][key])

    def test_p1_04_strict_prepared_ballot_expiry_target_and_single_use(self):
        # Exercise both CLI phases, the real decision kernel and local ledger.
        # A challenge-checking test double replaces the physical authenticator.
        identity = {'rp': personal.RP, 'user_id': 'bc' * 32, 'credential': '1234'}
        owner = dict(identity, schema=personal.YUBIKEY, repo='local/f3-strict', repo_id=REPO_ID,
                     approver='test-gate', fingerprint=digest(identity))
        personal.register_owner(self.repo, owner, mode='chip')
        folder = personal.directory(self.repo, REPO_ID)
        subject = {'candidate_id': 'sample-a', 'required_waiver_ids': []}
        manifest = {'schema': 'prism.hg2-manifest/v1', 'approval_authority': 'external_hg2_webauthn_ledger',
                    'layer0_ci': {'all_can_tapeout': True}, 'escalation_state': 'READY_FOR_HUMAN',
                    'required_waiver_ids': []}
        subject.update(hg1_freeze_sha256=digest(self.head), hg2_manifest_sha256=digest(manifest))
        bound = {'subject': subject, 'subject_sha256': digest(subject), 'hg2_manifest': manifest,
                 'ssot': {'tapeout_allowed': True}, 'verified_artifacts': 2}
        args = ('hg2-decision', '--mode', 'chip', '--root', self.repo, '--repo-id', REPO_ID,
                '--engine-root', self.base, '--engine-sha', ENGINE, '--ci-sha', CI,
                '--layer0', self.base / 'layer.json', '--audit', self.base / 'review.json',
                '--models', self.base / 'models.json', '--hg2-manifest', self.base / 'manifest.json')
        # Record a non-shipping decision. Never synthesize a shipping approval.
        choice = 'REJECT_TO_ITERATE'
        self.enterContext(patch.object(hg2_chip, '_rebuild_and_bind', return_value=bound))
        clock = self.enterContext(patch.object(hg2_chip, 'time', return_value=1700000000))
        inspection = self.invoke(*args, '--inspect')
        self.assertIs(inspection['can_tapeout'], False)
        self.assertEqual(inspection['subject_sha256'], digest(subject))
        prepared = self.invoke(*args, '--prepare-challenge', choice, '--ttl-sec', 60,
                               '--confirm-subject', digest(subject))
        self.assertIs(prepared['can_tapeout'], False)
        token = prepared['challenge_sha256']
        stem = f'hg2-challenge-{token[:16]}'
        ballot = read_json(folder / f'{stem}.json')['ballot']
        self.assertEqual(digest(ballot), prepared['ballot_sha256'])
        self.assertEqual(prepared['expires_at'] - prepared['issued_at'], 60)
        response = write_json(self.base / 'response.json', {'test_challenge': token})

        def check_challenge(signer, raw, assertion):
            self.assertEqual(signer, owner)
            self.assertEqual(raw, bytes.fromhex(token))
            self.assertEqual(assertion, {'test_challenge': token})

        verifier = self.enterContext(patch.object(webauthn, 'verify_chip_hg2', side_effect=check_challenge))

        def submit(rc):
            return self.invoke(*args, '--decision', choice, '--challenge-sha256', token,
                               '--confirm-subject', bound['subject_sha256'],
                               '--webauthn-assertion', response, rc=rc)

        clock.return_value = prepared['expires_at'] + 1
        self.assertIn('expired', submit(2)['error'])
        clock.return_value = prepared['issued_at'] + 17
        other = dict(subject, candidate_id='sample-b')
        bound.update(subject=other, subject_sha256=digest(other))
        self.assertIn('changed since', submit(2)['error'])
        verifier.assert_not_called()
        self.assertFalse((folder / f'{stem}.consumed.json').exists())
        bound.update(subject=subject, subject_sha256=digest(subject))
        recorded = submit(0)
        self.assertIs(recorded['can_ship'], False)
        self.assertIs(recorded['can_tapeout'], False)
        self.assertEqual(read_json(folder / 'hg2-decision-00000001.json')['ballot'], ballot)
        self.assertEqual(read_json(folder / f'{stem}.consumed.json')['challenge_sha256'], token)
        preship = self.invoke(*args, '--verify-preship')
        self.assertIs(preship['can_tapeout'], False)
        self.assertIs(preship['can_ship'], False)
        self.assertIn('replay rejected', submit(2)['error'])
        self.assertEqual(len(list(folder.glob('hg2-decision-*.json'))), 1)

    def test_p1_05_frozen_limits_and_usage(self):
        self.freeze()
        report = self.run_dag()

        def layer(**usage):
            kwargs = {'spent_usd_cents': 0, 'spent_cpu_minutes': 0, **usage}
            return hg2_dossier.build_chip_layer0_signoff(
                dag_report=report, hg1_manifest=self.manifest, plan=self.plan, budget=self.budget,
                candidate_id='sample', official_ci_run_id='synthetic-23', **kwargs)

        cap = self.plan['compute_budget']['max_cpu_minutes']
        for spent in (cap - 1, cap, cap + 1, 999999, None, -1):
            with self.subTest(cpu=spent):
                if spent == -1:
                    with self.assertRaisesRegex(ValueError, 'spent_cpu_minutes'):
                        layer(spent_cpu_minutes=spent)
                    continue
                result = layer(spent_cpu_minutes=spent)
                self.assertIs(result['all_can_tapeout'], spent is not None and spent <= cap)
                if not result['all_can_tapeout']:
                    reason = 'unverified' if spent is None else 'exceeded:cpu_minutes'
                    self.assertIn(f'compute_budget_{reason}', ' '.join(result['hard_blockers']))
                    with self.assertRaisesRegex(ValueError, 'disagrees'):
                        hg2_dossier.validate_layer0(dict(result, all_can_tapeout=True))

        limits = {'hard_cap_usd_cents': 17, 'max_cpu_minutes': 37, 'max_tokens': 4103, 'max_attempts': 5}
        usage = dict(limits, spent_usd_cents=0, spent_cpu_minutes=0, spent_tokens=0, attempts_used=0, usage_verified=True)
        for name, axis, limit in [('spent_usd_cents', 'usd_cents', 17), ('spent_cpu_minutes', 'cpu_minutes', 37),
                                  ('spent_tokens', 'tokens', 4103), ('attempts_used', 'attempts', 5)]:
            for amount in (limit - 1, limit, limit + 1, None, -1, True, 0.5):
                with self.subTest(axis=axis, usage=amount):
                    accounting = dict(usage)
                    if amount is None:
                        accounting['usage_verified'] = False
                    else:
                        accounting[name] = amount
                    if amount is not None and (type(amount) is not int or amount < 0):
                        with self.assertRaisesRegex(ValueError, name):
                            hg2_dossier.evaluate_compute_budget_compliance(accounting)
                    else:
                        issues = hg2_dossier.evaluate_compute_budget_compliance(accounting)
                        if amount is None:
                            self.assertIn('compute_budget_unverified', ' '.join(issues))
                        elif amount > limit:
                            self.assertEqual(issues, [f'compute_budget_exceeded:{axis} ({amount} > {limit})'])
                        else:
                            self.assertEqual(issues, [])
        self.assertIs(layer(spent_usd_cents=None)['all_can_tapeout'], False)
        self.assertIs(layer(spent_usd_cents=1)['all_can_tapeout'], False)  # subscription, zero cap
        # C05.A records r23's full-cap rule, even above stop_pct.
        stop = self.plan['compute_budget']['stop_pct']
        above = cap * stop // 100 + 1
        self.assertLess(above, cap)
        self.assertIs(layer(spent_cpu_minutes=above)['all_can_tapeout'], True)

    def test_p1_05_search_blocks_fifth_attempt_before_dispatch(self):
        self.freeze()
        ledger = self.base / 'usage.jsonl'
        cap = self.plan['subagent_tasks'][WORK]['max_attempts']
        self.assertEqual(cap, 4)

        def attempt():
            return oracle_runner.run_work_oracle(
                self.repo, self.head, self.head, WORK, repo_id=REPO_ID,
                freeze_attestation=self.att, trial_ledger=ledger)

        previous_ms = 0
        for index in range(1, cap + 1):
            work = attempt()
            self.assertEqual(work['trial_index'], index)
            self.assertEqual(work['gate']['result'], 'Pass')
            status = work['compute_budget_status']
            self.assertEqual(status['limits']['max_attempts'], cap)
            self.assertEqual(status['usage']['attempts_used'], index)
            self.assertIs(status['hard_stop'], False)
            self.assertEqual(status['status'], 'WARN' if index >= 3 else 'OK')
            self.assertGreaterEqual(status['usage']['spent_cpu_ms'], previous_ms)
            previous_ms = status['usage']['spent_cpu_ms']

        accounting = self.base / 'usage.jsonl.budget.json'
        before = ledger.read_bytes(), accounting.read_bytes()
        with patch.object(oracle_runner, '_exec_oracle', side_effect=AssertionError('fifth oracle dispatched')):
            with self.assertRaisesRegex(ValueError, r'compute_budget_exceeded:attempts \(5 > 4\)'):
                attempt()
        self.assertEqual((ledger.read_bytes(), accounting.read_bytes()), before)
        at_cap = self.layer_cli(self.run_dag(), '--artifacts-dir', self.archive, '--trial-ledger', ledger)
        self.assertEqual(at_cap['layer0']['budget_accounting']['attempts_used'], cap)

    def test_p2_01_doctor_traces_decimal_and_keeps_independent_checks(self):
        # Never start Pi, enter a user trust store or probe EDA on the host.
        self.enterContext(patch.object(doctor, '_pi_rpc', return_value=(set(), set())))
        self.enterContext(patch.object(doctor, '_check_pi_project_trust', return_value=(True, 'test', False)))
        self.enterContext(patch.object(doctor, '_toolchain', return_value=None))
        self.enterContext(patch.object(doctor.release, 'identity', side_effect=ValueError('isolated fixture')))

        def checks():
            report = doctor.doctor(self.repo, mode='chip')
            return {row['name']: row for row in report['checks']}

        self.assertEqual(checks()['chip']['status'], 'PASS')
        self.contract['must']['phases'] = [{'skew_ps': 122.4}]
        write_json(self.repo / 'governance/contract.json', self.contract)
        failed = checks()
        self.assertEqual(failed['chip']['status'], 'FAIL')
        for part in ('governance/contract.json', 'must.phases[0].skew_ps', 'expected integer',
                     'got float', 'scaled integer'):
            self.assertIn(part, failed['chip']['detail'])
        for key in ('pdk', 'eda'):
            self.assertEqual(failed[key]['status'], 'SKIPPED')
        self.assertEqual(failed['vendors']['status'], 'PASS')
        write_json(self.repo / 'governance/toolchain.json', {'schema': 'prism.toolchain/v1'})
        probe = {'pdk_ok': True, 'pdk': {'detail': 'fixture'}, 'eda_ok': False,
                 'tools': [{'id': 'f3-demo', 'detected': '', 'ok': False,
                            'detail': 'inconclusive synthetic check'}], 'containers': []}
        with patch('prism_runtime.toolchain_runner.check_toolchain', return_value=probe) as run:
            independent = checks()
        run.assert_called_once()
        self.assertIs(run.call_args.kwargs['skip_contract_crosscheck'], True)
        self.assertEqual(independent['pdk']['status'], 'PASS')
        self.assertIn('cross-check skipped', independent['pdk']['detail'])
        self.assertEqual(independent['eda']['status'], 'SKIPPED')
        self.assertIn('inconclusive synthetic check', independent['eda']['detail'])

    def test_reg_05_hg1_export_has_no_tapeout_authority(self):
        self.freeze()
        exported = self.base / 'exported.json'
        # The sandbox contains no installed engine release. Reuse the real
        # local freeze, exporter and Worker verifier from this synthetic repo.
        with patch.object(approval.release, 'verify_local', return_value=None) as release:
            report = self.invoke('hg1-decision', '--mode', 'chip', '--root', self.repo, '--repo-id', REPO_ID,
                                 '--engine-root', self.base, '--engine-sha', ENGINE, '--ci-sha', CI,
                                 '--commit', self.head, '--export-freeze-attestation', exported)
        release.assert_called_once_with(self.repo, self.base, ENGINE, CI)
        self.assertIs(report['can_tapeout'], False)
        self.assertEqual(report['status'], 'freeze_attestation_exported')
        self.assertEqual(report['merged_sha'], self.head)
        self.assertEqual(report['attestation_sha256'], digest(read_json(exported)))
        verified = approval.verify_freeze_attestation(
            self.repo, exported, repo_id=REPO_ID, merged=self.head, work_id=WORK)
        self.assertEqual(verified['epoch'], 1)

    def test_reg_05_oracle_cli_and_dag_status(self):
        self.freeze()
        args = ('--root', self.repo, '--frozen', self.head, '--repo-id', REPO_ID,
                '--freeze-attestation', self.att)
        for command, report in (
            ('oracle-l1', self.invoke('oracle-l1', '--root', self.repo)),
            ('oracle-work', self.invoke('oracle-work', *args, '--work', WORK)),
            ('oracle-dag', self.run_dag()),
        ):
            with self.subTest(command=command):
                self.assert_report_only(report)
                if command == 'oracle-dag':
                    self.assertIs(report['dag_status']['can_tapeout'], False)


class SubmissionAcceptance(OfflineCase):
    def setUp(self):
        super().setUp()
        git(self.repo, 'init', '-q', '-b', 'synthetic')
        for folder in ('docs', 'src', 'gds', 'lef'):
            (self.repo / folder).mkdir()
        pinout = {f'{bank}[{i}]': '' for bank in ('ui', 'uo', 'uio', 'ua') for i in range(8)}
        pinout['ua[0]'] = 'probe'
        project = {'title': 'Synthetic intake', 'author': 'F3', 'language': 'Analog', 'clock_hz': 0,
                   'top_module': TOP, 'tiles': '1x1', 'analog_pins': 1, 'uses_vapwr': False,
                   'source_files': ['project.v']}
        write_json(self.repo / 'info.yaml', {'yaml_version': 6, 'project': project, 'pinout': pinout})
        (self.repo / 'docs/info.md').write_text('# Offline test\n', encoding='utf-8')
        (self.repo / 'LICENSE').write_text('Apache-2.0\n', encoding='utf-8')
        (self.repo / 'src/project.v').write_text(
            f'module {TOP}(input [7:0] ui_in, output [7:0] uo_out, input [7:0] uio_in, '
            'output [7:0] uio_out, output [7:0] uio_oe, input ena, input rst_n, input clk, '
            'inout VGND, inout VDPWR, inout [7:0] ua);\nendmodule\n', encoding='utf-8')
        (self.repo / f'lef/{TOP}.lef').write_text(
            f'MACRO {TOP}\nPIN VGND\nEND VGND\nPIN VDPWR\nEND VDPWR\nPIN ua[0]\nEND ua[0]\nEND {TOP}\n',
            encoding='utf-8')
        self.mask = self.repo / f'gds/{TOP}.gds'
        self.good = gds(('leaf', ()), (TOP, ('leaf',)))
        self.mask.write_bytes(self.good)
        self.head = commit(self.repo, 'isolated binary and interface fixture')
        self.flags = ('--shuttle', 'ttsky26e', '--flow', 'custom_gds')

    def submission(self, data):
        path = self.base / 'submission.zip'
        url = 'https://github.com/f3-synthetic/tt-fixture'
        with ZipFile(path, 'w') as z:
            for name in ('info.yaml', 'LICENSE', 'docs/info.md'):
                z.write(self.repo / name, name)
            z.writestr('tt_submission/commit_id.json', json.dumps({
                'repo': url, 'workflow_url': url + '/actions/runs/723', 'commit': self.head, 'app': 'f3'}))
            z.writestr('tt_submission/pdk.json', '{"PDK":"sky130A"}')
            prefix = f'tt_submission/{TOP}'
            z.writestr(prefix + '.gds', data)
            z.writestr(prefix + '.oas', b'synthetic')
            z.write(self.repo / f'lef/{TOP}.lef', prefix + '.lef')
            z.write(self.repo / 'src/project.v', prefix + '.v')
        return path

    def test_p0_03_binding_and_actions_provenance(self):
        xml = self.base / 'results.xml'
        xml.write_text(junit(), encoding='utf-8')
        path = self.submission(self.good)
        args = ('tt-chip-verify', *self.flags, '--submission', path, '--repo', 'f3-synthetic/tt-fixture',
                '--design-sha', '4' * 40, '--submission-sha', self.head, '--run-id', 723, '--precheck-xml', xml)
        binding = ('--precheck-gds-sha256', sha256(self.good).hexdigest())
        artifact = ('--artifact-id', 317)
        checksum = ('--artifact-sha256', sha256(path.read_bytes()).hexdigest())
        for evidence in ((), artifact, checksum, artifact + checksum):
            with self.subTest(evidence=evidence):
                data = self.invoke(*args, *binding, *evidence)
                self.assertEqual(data['official_precheck']['status'], 'PASS')
                self.assertIs(data['official_precheck']['gds_binding_verified'], True)
                backed = evidence == artifact + checksum
                self.assertIs(data['official_actions_verified'], backed)
                self.assertEqual(data['state'], 'official_actions_artifact' if backed else 'unverified_local_archive')
                self.assertIs(data['can_tapeout'], False)
        self.assertIn('UNVERIFIED', self.invoke(*args, rc=2)['error'])
        other = gds(('different', ()), (TOP, ('different',)))
        self.submission(other)
        self.assertIn('FAIL: precheck input GDS SHA-256 differs', self.invoke(*args, *binding, rc=2)['error'])

    def test_p0_04_xml_must_match_order_and_outcomes(self):
        h = sha256(self.good).hexdigest()

        def validate(xml):
            return validate_precheck_xml(xml, shuttle='ttsky26e', tools_sha=TOOLS,
                                         input_gds_sha256=h, expected_gds_sha256=h, require_gds_binding=True)

        xml = junit()
        valid = validate(xml)
        self.assertEqual(valid['status'], 'PASS')
        self.assertEqual(valid['checks_found'], list(CHECKS))
        self.assertEqual(valid['xml_sha256'], digest({'xml': xml}))
        bad = [
            ('empty_precheck_xml', ''), ('malformed_precheck_xml', xml[:-1]),
            ('malformed_precheck_xml', xml.replace('</testsuite>', '</testcase>')),
            ('unsafe_xml_entity', '<!DOCTYPE testsuites>' + xml),
            ('unsafe_xml_entity', '<!ENTITY e "x">' + xml),
            ('missing_precheck_items', junit(CHECKS[1:])),
            ('unexpected_precheck_items', junit((*CHECKS, 'Electrical noise'))),
            ('duplicate_check', junit((*CHECKS, CHECKS[2]))),
            ('precheck_order_mismatch', junit((*CHECKS[:6], CHECKS[7], CHECKS[6], *CHECKS[8:]))),
            ('unnamed_testcase', xml.replace('name="Magic DRC"', 'name=""')),
            ('empty_testcases', junit(())),
        ]
        for tag in ('failure', 'error', 'skipped'):
            bad.append((f'precheck_{tag}', xml.replace('/>', f'><{tag}/></testcase>', 1)))
            attr = tag if tag == 'skipped' else tag + 's'
            for count in ('1', '-1', 'invalid'):
                reason = f'testsuite_{attr}_nonzero' if count == '1' else 'malformed_precheck_xml'
                bad.append((reason, xml.replace('failures="0"', f'{attr}="{count}"')))
        for index, (reason, payload) in enumerate(bad):
            with self.subTest(case=index, expected=reason):
                result = validate(payload)
                self.assertEqual(result['status'], 'FAIL')
                self.assertIs(result['ok'], False)
                self.assertIn(reason, [e['code'] for e in result['errors']])

    def test_p0_05_observed_top_and_missing_override(self):
        args = ('tt-chip-import', *self.flags, '--source', self.repo, '--gds-top', TOP)
        ok = self.invoke(*args)
        self.assertIs(ok['ready_for_submission'], True)
        self.assertEqual(ok['gds_inspection']['top_cells'], [TOP])
        self.assertEqual(ok['gds_inspection']['sha256'], sha256(self.good).hexdigest())
        self.assertEqual(ok['interface_check']['gds_verification_status'], 'VERIFIED')
        self.assertIs(ok['can_tapeout'], False)
        preview = self.invoke('tt-chip-stage', *self.flags, '--source', self.repo,
                              '--output', self.base / 'preview')
        self.assertEqual(preview['state'], 'preview_zip')
        self.assertIs(preview['can_tapeout'], False)
        self.mask.unlink()
        for flag, rc in [((), 1), (('--allow-missing-gds',), 0)]:
            report = self.invoke(*args, *flag, rc=rc)
            self.assertEqual(report['gds_inspection']['status'], 'MISSING')
            self.assertIs(report['interface_check']['gds_verified'], False)
            self.assertIs(report['ready_for_submission'], False)
        for label, binary, expected in [
            ('truncated', self.good[:-2], 'INVALID'), ('empty', b'', 'INVALID'),
            ('two roots', gds((TOP, ()), ('isolated', ())), 'AMBIGUOUS'),
            ('cycle', gds(('a', ('b',)), ('b', ('a',))), 'INVALID'),
            ('wrong cell', gds(('other', ())), 'MISMATCH'),
        ]:
            with self.subTest(case=label):
                self.mask.write_bytes(binary)
                failed = self.invoke(*args, '--allow-missing-gds', rc=1)
                self.assertEqual(failed['interface_check']['gds_verification_status'], expected)
                self.assertIs(failed['ready_for_submission'], False)
                self.assertIs(failed['interface_check']['gds_verified'], False)

    def test_p0_05_broken_library_framing_and_stray_reference(self):
        args = ('--source', self.repo, *self.flags)
        self.assertIs(self.invoke('tt-chip-import', *args)['ready_for_submission'], True)
        # A bare SNAME outside any structure cannot establish a parent-child
        # relationship. Both cells below are independent roots.
        roots = gds((TOP, ()), ('orphan', ()))
        self.mask.write_bytes(roots)
        control = self.invoke('tt-chip-import', *args, rc=1)
        self.assertCountEqual(control['gds_inspection']['top_cells'], [TOP, 'orphan'])
        self.assertEqual(self.good.count(BGNLIB), 1)
        for label, binary in [
            ('no BGNLIB', self.good.replace(BGNLIB, b'', 1)),
            ('SNAME outside structures', roots[:-4] + record(0x1206, b'orphan') + roots[-4:]),
        ]:
            self.mask.write_bytes(binary)
            with self.subTest(case=label, command='import'):
                out = StringIO()
                with redirect_stdout(out):
                    rc = cli.main(['tt-chip-import', *map(str, args), '--json'])
                report = json.loads(out.getvalue())
                self.assertIs(report['can_tapeout'], False)
                self.assertEqual((rc, report['gds_inspection']['status'],
                                  report['interface_check']['gds_verified'], report['ready_for_submission']),
                                 (1, 'INVALID', False, False))
            with self.subTest(case=label, command='stage'):
                result = self.invoke('tt-chip-stage', *args, '--output', self.base / f'preview-{len(binary)}', rc=2)
                self.assertIn('analog interface check failed', result['error'])

    def assert_invalid_library(self, binary):
        self.mask.write_bytes(binary)
        args = ('--source', self.repo, *self.flags)
        report = self.invoke('tt-chip-import', *args, '--allow-missing-gds', rc=1)
        self.assertEqual(report['gds_inspection']['status'], 'INVALID')
        self.assertIsNone(report['gds_inspection']['observed_top_cell'])
        self.assertIs(report['interface_check']['gds_verified'], False)
        self.assertIs(report['ready_for_submission'], False)
        preview = self.base / sha256(binary).hexdigest()
        result = self.invoke('tt-chip-stage', *args, '--output', preview, rc=2)
        self.assertIn('analog interface check failed', result['error'])

    def test_p0_05_library_and_reference_element_boundaries(self):
        # An array has COLROW and three XY points. First accept the intact
        # SREF and AREF, then delete just ENDEL while retaining ENDSTR.
        name = record(0x1206, b'leaf')
        end = record(0x1100)
        single = record(0x0A00) + name + record(0x1003, bytes(8)) + end
        array = (record(0x0B00) + name + record(0x1302, struct.pack('>hh', 2, 3))
                 + record(0x1003, struct.pack('>6i', 0, 0, 2000, 0, 0, 3000)) + end)
        self.assertEqual(self.good.count(single), 1)
        for label, element in [('SREF', single), ('AREF', array)]:
            with self.subTest(element=label):
                valid = self.good.replace(single, element, 1)
                self.mask.write_bytes(valid)
                result = self.invoke('tt-chip-import', '--source', self.repo, *self.flags)
                self.assertIs(result['ready_for_submission'], True)
                self.assertEqual(result['gds_inspection']['top_cells'], [TOP])
                self.assert_invalid_library(valid.replace(element, element[:-len(end)], 1))
        for label, replacement in [('duplicate', BGNLIB * 2), ('short', record(0x0102, STAMP[:-2]))]:
            with self.subTest(bgnlib=label):
                self.assert_invalid_library(self.good.replace(BGNLIB, replacement, 1))

    def test_p0_05_reference_graph_and_shared_leaf(self):
        # Forward and backward references to a common leaf are acyclic.
        diamond = gds((TOP, ('west', 'east')), ('east', ('shared',)),
                      ('shared', ()), ('west', ('shared',)))
        self.mask.write_bytes(diamond)
        valid = self.invoke('tt-chip-import', '--source', self.repo, *self.flags)
        self.assertIs(valid['ready_for_submission'], True)
        inspection = valid['gds_inspection']
        self.assertEqual(inspection['status'], 'VERIFIED')
        self.assertEqual(inspection['top_cells'], [TOP])
        self.assertCountEqual(inspection['defined_cells'], [TOP, 'west', 'east', 'shared'])
        self.assertEqual(inspection['sha256'], sha256(diamond).hexdigest())

        # A legitimate root remains beside the malformed component. The
        # unnamed case has no inbound reference that could mask the defect.
        root = (TOP, ())
        isolated = gds(root, ('aux', ()))
        name = record(0x0606, b'aux')
        self.assertEqual(isolated.count(name), 1)
        for label, binary in [
            ('self', gds(root, ('loop', ('loop',)))),
            ('isolated cycle', gds(root, ('a', ('b',)), ('b', ('c',)), ('c', ('a',)))),
            ('unnamed', isolated.replace(name, b'', 1)),
            ('two names', isolated.replace(name, name + record(0x0606, b'second'), 1)),
            ('duplicate definition', gds(root, root)),
            ('undefined', gds((TOP, ('absent',)))),
        ]:
            with self.subTest(case=label):
                self.assert_invalid_library(binary)

    def test_reg_01_synthetic_sky26e_names_and_reserved_prefix(self):
        formats = ('tt_um_F3_{:03}', 'SKY26e.io-{:03}', 'f3-Analog_v2.{:03}', 'A-{:03}_tT')
        names = [f'lab-{i % 143}/{formats[i % len(formats)].format(i)}' for i in range(207)]
        self.assertEqual(len(set(names)), 207)
        for full in names:
            for variant in (full, 'eleva4890/' + full.split('/')[1]):
                with self.subTest(repo=variant):
                    parsed = parse_origin_url(f'https://github.com/{variant}.git')
                    self.assertEqual(parsed['full_name'], variant)
                    self.assertIs(validate_repo_name(variant, mode='chip')['ok'], True)
        for reserved in ('eleva4890/prism-mock-reserved', 'lab-7/PRISM-MOCK-f3'):
            result = validate_repo_name(reserved, mode='chip')
            self.assertIs(result['ok'], False)
            self.assertEqual(result['code'], 'mock_prefix_reserved')


class SignoffAcceptance(OfflineCase):
    """Policy inputs are synthetic. No Work receipt or approval is constructed here."""

    def setUp(self):
        super().setUp()
        seed = _make_full_chip_repo(self.repo)
        self.plan = seed['plan']
        self.models = seed['prism']['models']
        self.head = seed['head']
        self.artifacts = {'final_gds': sha256(gds((TOP, ()))).hexdigest(),
                          'extracted_netlist': sha256(b'.subckt f3 p n\n.ends f3\n').hexdigest()}

    def signoff(self, works, kind, *, top=None, bound=(), artifacts=None, measured=True, budget_edge=None):
        # Compile edges instead of supplying the expected coverage to the policy.
        declarations = [{'id': G1, 'kind': 'Integration', 'ports': ['skeleton']}]
        edges = []
        plan = deepcopy(self.plan)
        plan['dag'] = {'work_nodes': list(works), 'integration_nodes': [top] if top else []}
        gate = plan['atomic_gates'].pop(WORK)
        task = plan['subagent_tasks'].pop(WORK)
        budget = {'allocations': {}}
        states, results, integrations = {}, {}, {}
        for wid in works:
            scope = [f'workspace/cells/{wid}/design.json']
            declarations.append({'id': wid, 'kind': 'Work', 'level': 'L2',
                                 'ports': ['out'], 'write_scope': scope})
            edges.append({'from': G1, 'to': wid, 'kind': 'unlock', 'requires': 'Frozen'})
            plan['atomic_gates'][wid] = dict(gate, required_checks=['drc_clean'], budget_axes=['area_um2'])
            plan['subagent_tasks'][wid] = dict(task, write_scope=scope)
            budget['allocations'][wid] = {'area_um2': 300}
            states[wid] = {'status': 'Valid'}
            results[wid] = {'measurement': {'checks': {'drc_clean': 'Pass'},
                                            'budget_usage': {'area_um2': 110}, 'artifacts': {}}}
        chip_artifacts = self.artifacts if artifacts is None else artifacts
        if top:
            declarations.append({'id': top, 'kind': 'Integration', 'ports': ['assembled']})
            edges.extend({'from': wid, 'to': top, 'kind': 'bind', 'port': 'out'} for wid in bound)
            if budget_edge:
                check = 'A_budget_check'
                declarations.append({'id': check, 'kind': 'Check', 'ports': ['verdict']})
                edges.extend({'from': wid, 'to': check, 'kind': 'bind', 'port': 'out'} for wid in works)
                detail = {'requires': 'Pass'} if budget_edge == 'unlock' else {'port': 'verdict'}
                edges.append({'from': check, 'to': top, 'kind': budget_edge, **detail})
                states[check] = {'status': 'Valid', 'verdict': 'Pass'}
            plan['integration_gate'].update(node=top, required_checks=['top_drc', 'top_lvs', 'top_pex'])
            states[top] = {'status': 'Valid'}
            if measured:
                integrations[top] = {
                    'gate': {'result': 'Pass'},
                    'measurement': {'checks': {'top_drc': 'Pass', 'top_lvs': 'Pass', 'top_pex': 'Pass'}, 'artifacts': chip_artifacts},
                }
        else:
            del plan['integration_gate']
            results[works[0]]['measurement']['artifacts'] = chip_artifacts
        nodes = compile_dag({'schema': 'prism.dag/v1', 'nodes': declarations, 'edges': edges})
        plan_sha = validate_plan(plan, nodes, budget, epoch=1)
        report = {'frozen_commit': self.head, 'candidate_commit': self.head, 'freeze_verified': True,
                  'plan_sha256': plan_sha, 'dag_status': {'nodes': states}, 'work_results': results,
                  'integration_results': integrations, 'executed_works': list(works)}
        manifest = {'schema': 'prism.hg1-manifest/v1', 'commit_sha': self.head, 'project': 'f3-policy',
                    'epoch': 1, 'plan_sha256': plan_sha}
        return hg2_dossier.build_chip_layer0_signoff(
            dag_report=report, hg1_manifest=manifest, plan=plan, budget=budget, candidate_id='demo',
            official_ci_run_id='local-f3', contract={'design_kind': kind}, dag_nodes_def=nodes,
            spent_usd_cents=0, spent_cpu_minutes=0)

    def audit(self, layer):
        return {
            'schema': 'prism.hg2-reviewer-audit/v1', 'candidate_id': layer['candidate_id'],
            'reviewer_model': self.models['prism-reviewer'],
            'verdict': 'PASS_TO_HUMAN' if layer['all_can_tapeout'] else 'BLOCK',
            'integrity_checks': dict.fromkeys(('hg1_oracle_intact', 'test_conditions_valid',
                                               'physical_sanity_ok', 'no_margin_cliff'), True),
            'findings': [], 'waivers': [], 'recommendation': 'ITERATE', 'rationale': 'synthetic policy input',
        }

    def test_p0_01_missing_artifacts_no_identifier_fallback(self):
        good = self.signoff((WORK,), 'digital_only')
        self.assertIs(good['all_can_tapeout'], True)
        for key, value in self.artifacts.items():
            self.assertEqual(good['tapeout_artifacts'][key + '_sha256'], value)
        for missing in [set(self.artifacts), {'final_gds'}, {'extracted_netlist'}]:
            with self.subTest(missing=missing):
                subset = {k: v for k, v in self.artifacts.items() if k not in missing}
                for mapping in (subset, dict(subset, work_id=digest(WORK), candidate=digest(self.head))):
                    layer = self.signoff((WORK,), 'digital_only', artifacts=mapping)
                    self.assertIs(layer['all_can_tapeout'], False)
                    self.assertEqual(set(layer['missing_artifacts']), missing)
                    for key in missing:
                        self.assertEqual(layer['tapeout_artifacts'][key + '_sha256'], 'MISSING')
                        self.assertIn(f'missing_required_artifact:{key}', ' '.join(layer['hard_blockers']))
                    with self.assertRaisesRegex(ValueError, 'disagrees'):
                        hg2_dossier.validate_layer0(dict(layer, all_can_tapeout=True))

    def test_p0_06_frozen_mixed_signal_coverage_and_digital_control(self):
        mixed = ('W_rx', 'W_mac')
        digital = ('W_fsm', 'W_mac')
        code = 'PND-TOP-MIXED-SIGNAL'
        for label, works, top, bound, status, ready in [
            ('digital', digital, None, (), None, True),
            ('full', mixed, 'I_join', mixed, 'Valid', True),
            ('none', mixed, None, (), None, False),
            ('partial', mixed, 'I_sub', ('W_rx',), 'Valid', False),
            ('stale', mixed, 'I_join', mixed, 'Stale', False),
            ('no measurement', mixed, 'I_join', mixed, 'Unverified', False),
        ]:
            with self.subTest(case=label):
                layer = self.signoff(works, 'mixed_signal' if works == mixed else 'digital_only',
                                     top=top, bound=bound, measured=status != 'Unverified')
                self.assertEqual(layer['integration_policy']['top_integration_covered_works'], sorted(bound))
                audit = self.audit(layer)
                manifest = hg2_dossier.build_manifest(layer, audit, self.models)
                states = {top: {'status': status}} if top else {}
                view = review_sheet.evaluate_signoff_ssot(manifest, audit, dag_states=states)
                self.assertIs(view['tapeout_allowed'], ready, view['headline_reason'])
                self.assertEqual(view['overall_status'], 'READY_FOR_SIGNOFF' if ready else 'TAPEOUT_BLOCKED')
                self.assertEqual(code in {p['id'] for p in view['pending_checks']}, not ready)
                self.assertNotIn(code, {w['id'] for w in view['waivable_risks']})

    def test_p0_06_budget_check_is_not_physical_coverage(self):
        works = ('W_rx', 'W_mac')
        for edge in ('unlock', 'bind'):
            for bound in ((), ('W_mac',), works):
                with self.subTest(edge=edge, physical=bound):
                    layer = self.signoff(works, 'mixed_signal', top='I_sub', bound=bound, budget_edge=edge)
                    policy = layer['integration_policy']
                    self.assertEqual(policy['required_work_ids'], sorted(works))
                    audit = self.audit(layer)
                    manifest = hg2_dossier.build_manifest(layer, audit, self.models)
                    view = review_sheet.evaluate_signoff_ssot(
                        manifest, audit, dag_states={'I_sub': {'status': 'Valid'}})
                    ready = bound == works
                    self.assertIs(view['tapeout_allowed'], ready, policy)
                    self.assertEqual(view['overall_status'], 'READY_FOR_SIGNOFF' if ready else 'TAPEOUT_BLOCKED')
                    self.assertEqual(policy['top_integration_covered_works'], sorted(bound))
                    code = 'PND-TOP-MIXED-SIGNAL'
                    self.assertEqual(code in {row['id'] for row in view['pending_checks']}, not ready)
                    self.assertNotIn(code, {row['id'] for row in view['waivable_risks']})

    def test_p0_06_declared_integration_without_any_work_dependency(self):
        works = ('W_rx', 'W_mac')
        layer = self.signoff(works, 'mixed_signal', top='I_sub', bound=())
        policy = layer['integration_policy']
        self.assertEqual(policy['required_work_ids'], sorted(works))
        self.assertEqual(policy['top_integration_covered_works'], [])
        audit = self.audit(layer)
        manifest = hg2_dossier.build_manifest(layer, audit, self.models)
        view = review_sheet.evaluate_signoff_ssot(manifest, audit, dag_states={'I_sub': {'status': 'Valid'}})
        self.assertEqual((view['overall_status'], view['tapeout_allowed'],
                          'PND-TOP-MIXED-SIGNAL' in {row['id'] for row in view['pending_checks']}),
                         ('TAPEOUT_BLOCKED', False, True), policy)

    def test_reg_05_hg2_dossier_is_report_only(self):
        layer = self.signoff((WORK,), 'digital_only')
        data = self.invoke('hg2-dossier', '--layer0', write_json(self.base / 'l0.json', layer),
                           '--audit', write_json(self.base / 'audit.json', self.audit(layer)),
                           '--models', write_json(self.base / 'models.json', self.models))
        self.assertIs(data['tapeout_allowed'], True)
        self.assert_report_only(data)

    def test_reg_05_runtime_explicit_authority_literals(self):
        # Check explicit writes, including indexed assignments. Key presence
        # and the difference between node readiness and top-level authority
        # are checked separately on actual CLI stdout.
        runtime = Path(cli.__file__).parent
        checked = set()
        for path in [*runtime.rglob('*.py'), runtime.parent / 'prism_core/chip_dag.py']:
            for node in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(node, ast.Dict):
                    pairs = [(k.value, v) for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant)]
                elif isinstance(node, ast.Call):
                    pairs = [(kw.arg, kw.value) for kw in node.keywords]
                elif isinstance(node, ast.Assign):
                    pairs = [(target.slice.value, node.value) for target in node.targets
                             if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant)]
                else:
                    continue
                for key, value in pairs:
                    if key == 'can_tapeout':
                        checked.add(path.name)
                        with self.subTest(module=path.name, line=value.lineno):
                            self.assertIsInstance(value, ast.Constant)
                            self.assertIs(value.value, False)
        self.assertLessEqual({'hg2_chip.py', 'oracle_runner.py', 'tt_chip.py', 'chip_dag.py'}, checked)
