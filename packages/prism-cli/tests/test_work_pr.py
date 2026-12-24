"""Exercise real Git branches and test merges. No outbound requests or real PRs."""
from hashlib import sha256
import json
from unittest.mock import patch

from adapters.mock import design
from prism_fixtures import FRONT, commit, git
from prism_core.canonical import canonical
from prism_runtime.ci import gate_ci
from prism_runtime.git_snapshot import Source
from prism_runtime.github import create_pr
from prism_runtime.work_pr import work_pr
from test_search import NODE, PIN, SearchFixture, audit

REPO = 'eleva4890/prism-mock-test'


class WorkPRTests(SearchFixture):
    def setUp(self):
        super().setUp()
        git(self.root, 'config', 'user.name', 'Local fixture')
        git(self.root, 'config', 'user.email', 'local@example.invalid')
        self.path = self.root.parent / 'external.txt'
        self.data = self.candidates()
        initial = self.run_cli('select-winner', self.data)
        self.data['audit'] = audit(initial['selection_sha256'])
        self.data['audit']['report']['assertion_candidate'] = '<script>private-agent-content</script>'
        self.save()

    def save(self):
        raw = json.dumps(self.data, ensure_ascii=False).encode()
        self.path.write_bytes(raw)
        self.pin = sha256(raw).hexdigest()

    def publish(self, **kwargs):
        return work_pr(self.root, NODE, self.base, PIN, self.path, self.pin, **kwargs)

    def test_local_branch_only_winner_remeasured_then_actual_merge_replayed(self):
        before = git(self.root, 'show-ref')
        with patch('prism_runtime.github._api', side_effect=AssertionError('no outbound action')):
            dry = self.publish()
            self.assertEqual(dry['status'], 'dry_run')
            self.assertEqual(git(self.root, 'show-ref'), before)
            git(self.root, 'gc', '--prune=now')
            report = self.publish(branch=True)
            self.assertEqual(report['status'], 'branch_created')
            self.assertEqual(report['trial_sha'], dry['trial_sha'])
            with self.assertRaises(ValueError):
                self.publish(branch=True)
        head = report['head_sha']
        self.assertNotIn(head, [self.base, self.head, report['trial_sha']])
        self.assertEqual(git(self.root, 'rev-parse', report['branch']), head)
        self.assertEqual(git(self.root, 'rev-parse', head + '^'), self.base)
        self.assertEqual(git(self.root, 'diff', '--name-only', self.base, head), FRONT)
        self.assertEqual(git(self.root, 'show', f'{head}:{FRONT}'), canonical(design(10, topology='split')).decode())
        self.assertEqual(git(self.root, 'rev-parse', 'HEAD'), self.head)
        self.assertEqual(git(self.root, 'status', '--porcelain'), '')
        self.assertEqual(report['gate']['commit_sha'], head)
        self.assertNotEqual(report['gate']['receipt_sha256'], dry['gate']['receipt_sha256'])
        self.assertEqual(report['brief'].count('## '), 5)
        self.assertNotIn('private-agent-content', report['brief'])
        self.assertFalse(report['can_checkpoint'] or report['can_promote'] or report['can_merge'])
        git(self.work, 'checkout', '-q', '--detach', self.base)
        git(self.work, 'merge', '--no-ff', '-q', '-m', 'local test merge', head)
        merge = git(self.work, 'rev-parse', 'HEAD')
        self.assertEqual(gate_ci(self.work, self.base, head, merge, mode='mock')['result'], 'Pass')

    def test_external_pin_veto_and_moved_snapshot_block_any_ref(self):
        before = git(self.root, 'show-ref')
        self.path.write_bytes(self.path.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            self.publish(branch=True)
        self.data['audit']['report']['verdict'] = 'VETO'
        self.save()
        with self.assertRaisesRegex(ValueError, 'no audited'):
            self.publish(branch=True)
        self.data.pop('audit')
        self.save()
        with self.assertRaisesRegex(ValueError, 'no audited'):
            self.publish(branch=True)
        self.assertEqual(git(self.root, 'show-ref'), before)
        (self.root / FRONT).write_bytes(canonical(design(27)))
        commit(self.root, 'other failing revision')
        with self.assertRaisesRegex(ValueError, 'same full failed'):
            self.publish(branch=True)

    def test_reject_wrong_remote_and_moved_local_branch_before_network(self):
        report = self.publish(branch=True)
        with patch('prism_runtime.github._api', side_effect=AssertionError('no network')):
            with self.assertRaisesRegex(ValueError, 'local Work branch moved'):
                self.publish(publish=REPO, head=self.head)
            with self.assertRaisesRegex(ValueError, 'dedicated'):
                self.publish(publish='eleva4890/prism-chip-template', head=report['head_sha'])
            git(self.root, 'remote', 'add', 'origin', 'https://github.com/wrong/project.git')
            with self.assertRaisesRegex(ValueError, 'origin'):
                self.publish(publish=REPO, head=report['head_sha'])

    def test_gh_error_contains_status_but_no_private_output(self):
        from prism_runtime.github import _api
        with patch('prism_runtime.github.subprocess.run') as run:
            run.return_value.returncode = 1
            run.return_value.stderr = b'gh: private message (HTTP 403)'
            with self.assertRaisesRegex(ValueError, 'POST failed .*HTTP 403') as error:
                _api('private-endpoint', {})
            self.assertNotIn('private', str(error.exception))

    def test_private_only_exact_ref_and_sha_and_draft(self):
        report = self.publish(branch=True)
        head, branch = report['head_sha'], report['branch']
        git(self.root, 'remote', 'add', 'origin', f'https://github.com/{REPO}.git')
        tree = git(self.root, 'rev-parse', head + '^{tree}')
        src = Source.open(self.root, self.base)
        content = canonical(design(10, topology='split'))
        payloads = []

        def ref(name, sha):
            return {'ref': 'refs/heads/' + name, 'object': {'type': 'commit', 'sha': sha}}

        def api(endpoint, payload=None):
            if endpoint == 'user':
                return {'login': 'eleva4890'}
            if endpoint == f'repos/{REPO}':
                return {'full_name': REPO, 'private': failure != 'public', 'visibility': 'private', 'fork': False,
                        'archived': False, 'default_branch': 'main', 'owner': {'type': 'User', 'login': 'eleva4890'}}
            if endpoint.endswith('/git/ref/heads/main'):
                moved = failure == 'stale' or (failure == 'after_ref' and len(payloads) == 3)
                return ref('main', self.head if moved else self.base)
            if '/matching-refs/' in endpoint:
                return [ref(branch, head)] if failure == 'exists' else []
            if endpoint.endswith('/git/ref/heads/' + branch):
                return ref(branch, head)
            payloads.append(payload)
            if endpoint.endswith('/trees'):
                self.assertEqual(payload['tree'], [{'path': FRONT, 'mode': '100644', 'type': 'blob', 'content': content.decode()}])
                return {'sha': 'f' * 40 if failure == 'tree' else tree}
            if endpoint.endswith('/commits'):
                self.assertEqual(payload['parents'], [self.base])
                self.assertEqual(payload['tree'], tree)
                return {'sha': self.head if failure == 'commit' else head}
            if endpoint.endswith('/refs'):
                self.assertEqual(payload, {'ref': f'refs/heads/{branch}', 'sha': head})
                return ref(branch, head)
            self.assertEqual(endpoint, f'repos/{REPO}/pulls')
            self.assertTrue(payload['draft'])
            self.assertNotIn('private-agent-content', str(payloads))
            return {'draft': True, 'state': 'open', 'number': 7,
                    'base': {'ref': 'main', 'sha': self.base, 'repo': {'full_name': REPO}},
                    'head': {'ref': branch, 'sha': head if failure != 'wrong_pr' else self.head, 'repo': {'full_name': REPO}}}

        with patch('prism_runtime.github._api', side_effect=api):
            for failure in ['public', 'stale', 'exists', 'tree', 'commit', 'after_ref', 'wrong_pr']:
                payloads.clear()
                with self.assertRaisesRegex(ValueError, 'GitHub check failed'):
                    create_pr(src, REPO, branch, head, FRONT, content, report['brief'])
                if failure == 'after_ref':
                    self.assertEqual(len(payloads), 3)  # No PR against a different base, no ref deletion.
                if failure in ('public', 'stale', 'exists'):
                    self.assertEqual(payloads, [])
            failure = None
            result = self.publish(publish=REPO, head=head)
            self.assertEqual(result['url'], f'https://github.com/{REPO}/pull/7')
            self.assertEqual(result['external_ci'], 'unverified')
            self.assertFalse(result['can_merge'])
