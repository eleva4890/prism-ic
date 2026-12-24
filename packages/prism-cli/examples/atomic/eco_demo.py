"""One isolated Level 1 transaction, including a real Git test merge. No remote or inference."""
from pathlib import Path
from tempfile import TemporaryDirectory

from prism_core.canonical import digest
from prism_fixtures import PIN, exhaust, git, request_for, setup
from prism_runtime.ci import gate_ci
from prism_runtime.eco import eco


def demo():
    with TemporaryDirectory(prefix='prism-eco-') as folder:
        root = Path(folder) / 'chip'
        base, launch = setup(root)
        event = exhaust(root, base)['eco_event']
        request = request_for(event)
        report = eco(root, launch, PIN, request, branch=True, sha256_pin=digest(request))
        for gate in report['stage1']:
            key = gate['node']
            print(key, report['before'][key], '→', report['after'][key], gate['run'], gate['result'])
        head = report['head_sha']
        git(root, 'switch', '-q', '--detach', launch)
        git(root, 'merge', '--no-ff', '--no-edit', '-q', head)
        check = gate_ci(root, launch, head, git(root, 'rev-parse', 'HEAD'), mode='mock')
        print('Mock test merge:', check['result'], 'history:', check['history'], 'limits:', check['limits'])
        print('Local replay only. No external CI, approval or promotion.')


if __name__ == '__main__':
    demo()
