"""Bounded Pi reference trials in detached, disposable Git worktrees."""
import os
from pathlib import Path
import subprocess

from prism_core import buffer_bank as bank
from prism_core.canonical import canonical, commit_sha, digest, fields
from .buffer_bank import measure
from .documents import parse_json

FILE = 'workspace/cells/W_clock/design.json'
LANES = {'compact': [2, 2], 'redundant': [4, 4]}


def git(*argv):
    return subprocess.run(['git', *argv], check=True, stdout=subprocess.PIPE).stdout


def check(base):
    if (git('rev-parse', 'HEAD').decode().strip() != commit_sha(base) or git('remote')
            or git('status', '--porcelain', '--untracked-files=all')
            or git('show', f'{base}:{FILE}') != canonical(bank.design('W_clock', 1, 2))):
        raise ValueError('expected pristine isolated trial')


def candidates(lane, proposals):
    if lane not in LANES or not isinstance(proposals, list) or not 1 <= len(proposals) <= 2:
        raise ValueError('invalid strategy or turn count')
    sources = []
    for index, proposal in enumerate(proposals):
        fields(proposal, ('topology_class', 'width_um', 'stages', 'risk'), 'proposal')
        width, stages = proposal['width_um'], proposal['stages']
        if (lane != proposal['topology_class'] or width not in ([2, 4] if lane == 'redundant' and not index else [LANES[lane][0]])
                or stages not in ([LANES[lane][1]] if not index else [2])
                or not isinstance(proposal['risk'], str) or not proposal['risk'].strip()
                or len(proposal['risk']) > 1024):
            raise ValueError('strategy drift')
        sources.append(bank.design('W_clock', width, stages))
    return sources


def run(request, measure_one):
    fields(request, ('base', 'lane', 'proposals'), 'trial')
    base, lane = request['base'], request['lane']
    check(base)
    if lane == 'baseline':
        if request['proposals']:
            raise ValueError('unexpected baseline change')
        records = [measure_one(parse_json(Path(FILE).read_bytes()))]
    else:
        sources = candidates(lane, request['proposals'])
        records = []
        target = Path(FILE)
        if target.is_symlink() or target.resolve() != Path.cwd()/FILE or target.stat().st_nlink != 1:
            raise ValueError('unsafe design file')
        original = target.read_bytes()
        try:
            for source in sources:
                if records and not bank.search(records, remaining=1, veto=False)['infer']:
                    raise ValueError('trial after stop')
                data = canonical(source)
                target.write_bytes(data)
                record = measure_one(parse_json(target.read_bytes()))
                if (target.read_bytes() != data or git('diff', '--name-only', 'HEAD').decode().splitlines() != [FILE]
                        or git('rev-parse', 'HEAD').decode().strip() != base):
                    raise ValueError('trial scope changed')
                records.append(record)
        finally:
            target.write_bytes(original)
    check(base)
    remaining = 2 if lane == 'baseline' else 2-len(records)
    route = bank.search(records, remaining=remaining, veto=False)
    return {'status': 'retry' if route['infer'] else 'done', 'report': route,
            'trajectory': [digest(r) for r in records]}


def main():
    request = parse_json(os.environ['PRISM_TRIAL'].encode())
    bridge = Path(__file__).resolve().parents[2]/'pi-extension/functions/buffer-batch.mjs'

    def one(source):
        return measure(source, 4, bridge)

    if request.get('lane') != 'select':
        response = run(request, one)
    else:
        fields(request, ('base', 'lane', 'choices', 'verdict'), 'selection')
        fields(request['choices'], LANES, 'trial lanes')
        check(request['base'])
        if request['verdict'] not in ('PASS', 'WARN', 'VETO'):
            raise ValueError('unreviewed')
        records = []
        for lane, choice in request['choices'].items():
            fields(choice, ('proposals', 'trajectory'), 'replay')
            sources = candidates(lane, choice['proposals'])
            replay = [one(src) for src in sources]
            if (choice['trajectory'] != [digest(r) for r in replay]
                    or any(not bank.search(replay[:i], remaining=1, veto=False)['infer']
                           for i in range(1, len(replay)))):
                raise ValueError('nonreproducible trial')
            records.append(replay[-1])
        check(request['base'])
        verdict = 'VETO' if request['verdict'] == 'VETO' else 'ALLOW'
        response = bank.select(records, planned=[r['source'] for r in records],
                               verdicts={digest(r): verdict for r in records}, remaining=2)
    print(canonical(response).decode())


if __name__ == '__main__':
    main()
