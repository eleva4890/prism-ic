"""Isolated budget timeline. Only the fixture accepts a simulated sibling receipt."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from prism_core.canonical import canonical
from prism_runtime.audit import audit_project
from prism_runtime.gate import HISTORY, gate_check
from adapters.mock import design
from prism_fixtures import FRONT, commit, create_chip


def demo(folder):
    root = folder / 'chip'
    base = create_chip(root)

    def measure(key, output, label):
        attempt = gate_check(root, base, key, output=output)
        pin = attempt['evidence_sha256']
        (folder / f'{label}.pin').write_text(pin + '\n')
        return pin

    def show(label, **event):
        report = audit_project(root, **event)
        (folder / f'{label}.json').write_bytes(canonical(report))
        used = {m: values['used_ceil'] for m, values in report['forecast'].items()}
        print(f'{label}: {report["check"]} · {used}')
        for alert in report['eco']:
            print(f'  {alert["receiver"]}: {alert["route"]}, deficit={alert["deficit"]}, '
                  f'possible_donors={alert["possible_donors"]}')

    show('estimates')
    sibling = folder / 'qualifier'
    show('mixed', gate=sibling, evidence_sha=measure('W_qualifier', sibling, 'mixed'))
    (root / HISTORY).write_bytes((sibling / 'passes.json').read_bytes())
    base = commit(root, 'Accept simulated sibling measurement in demo fixture')
    (root / FRONT).write_bytes(canonical(design(25)))
    failed = commit(root, 'Budget-only unsuccessful trial')
    show('exhausted', exhausted=folder / 'over', evidence_sha=measure('W_frontend', folder / 'over', 'exhausted'))
    (root / FRONT).write_bytes(canonical(design(20)))
    commit(root, 'Meet original allocation without an ECO')
    show('measured', gate=folder / 'pass', evidence_sha=measure('W_frontend', folder / 'pass', 'measured'))
    print(f'base: {base} · exhausted HEAD: {failed}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='new directory on a Linux filesystem')
    folder = parser.parse_args().output
    if folder:
        folder.mkdir(parents=True, exist_ok=False)
        demo(folder)
    else:
        with TemporaryDirectory(prefix='prism-budget-') as tmp:
            demo(Path(tmp))


if __name__ == '__main__':
    main()
