"""Exercise the local gate in a NEW, isolated fixture. No remote or real HG1."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from adapters.mock import design
from prism_core.canonical import canonical
from prism_core.review import HG1
from prism_fixtures import FRONT, PIN, commit, create_chip
from prism_runtime.documents import publish
from prism_runtime.gate import gate_check
from prism_runtime.reviews import review_project
from prism_runtime.scaffold import MODELS, initialize, outside_git


def walking_skeleton(output=None):
    """Start before any declaration. No fixture authority, vote, or saved Git history."""
    if output is not None:
        output, _ = outside_git(output)
    with TemporaryDirectory(prefix='prism-walking-') as tmp:
        root = Path(tmp) / 'chip'
        initialize(root, 'mock', PIN, MODELS)
        commit(root, 'Isolated Mock L1 inputs')
        report = review_project(root, HG1, 1, ci_sha=PIN, include_brief=True)
    facts = report['facts']
    stop = ', '.join(facts['blockers'] + facts['official_blockers'])
    brief = report['brief']['markdown']
    print(brief)
    print(f'Mock / {report["status"]} — ここで停止。AI 審査・本人承認・Work 解放は未実施。')
    print(f'停止理由: {stop}')
    if output is not None:
        publish(output, {'MachineFacts.json': canonical(facts), 'review_manifest.md': brief.encode(),
                         'WalkingSkeleton.html': report['visuals']['WalkingSkeleton.html'].encode()})
        print(f'資料: {output.resolve()}')


def demo(folder):
    root = folder / 'chip'
    base = create_chip(root)
    print(f'chip: {root}\nbase: {base}')
    for label, fingers, fast in [('fast', 25, True), ('over', 25, False), ('pass', 20, False)]:
        (root / FRONT).write_bytes(canonical(design(fingers)))
        if not fast:
            commit(root, f'Mock candidate: {fingers} fingers')
        result = gate_check(root, base, 'W_frontend', fast=fast, output=folder / label)
        print(f'{label}: {result["result"]}, {result["budget"]}, failures={result["failures"]}, '
              f'mock_receipt={bool(result["receipt_sha256"])}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--walking-skeleton', action='store_true',
                        help='preview the Mock HG1 waveform and Decision Brief, without a decision')
    parser.add_argument('--output', type=Path, help='new directory on a Linux filesystem, e.g. /tmp/prism-demo')
    args = parser.parse_args()
    folder = args.output
    if args.walking_skeleton:
        walking_skeleton(folder)
        return
    if folder:
        folder, _ = outside_git(folder)
        folder.mkdir(parents=True, exist_ok=False)
        demo(folder)
    else:
        with TemporaryDirectory(prefix='prism-mock-') as tmp:
            demo(Path(tmp))


if __name__ == '__main__':
    main()
