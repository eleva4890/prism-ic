"""Isolated reference measurement. No chip, approval, or manufacturing authority."""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from adapters.undine import buffer
from prism_core import buffer_bank as bank
from prism_core.canonical import canonical, digest, fields
from .documents import parse_json


def environment():
    pdk, tools, lock = buffer.toolchain()
    files = [pdk/buffer.dac.LIB, *(p for c in ('tt', 'ss', 'ff') for p in buffer.models(pdk, c)), pdk/'libs.tech/magic/sky130A.magicrc',
             pdk/'libs.tech/netgen/sky130A_setup.tcl', *(tools/name for name in ('magic', 'ngspice', 'netgen')),
             Path(buffer.__file__), Path(buffer.sky130.__file__), Path(bank.__file__), Path(__file__)]
    return digest([lock, [sha256(p.read_bytes().replace(b'\r\n', b'\n') if p.suffix == '.py'
                                 else p.read_bytes()).hexdigest() for p in files]])


def point(job):
    fields(job, ('source', 'environment', 'mask', 'stage', 'case', 'deck'), 'measurement job')
    source, stage, case = job['source'], job['stage'], job['case']
    key = bank.batch_key(source, job['environment'], job['mask'])
    if (stage not in bank.STAGES or case not in bank.CASES or environment() != job['environment']
            or sha256(job['deck'].encode()).hexdigest()
            != job['mask']['pex_sha256' if stage == 'extracted' else 'netlist_sha256']):
        raise ValueError('different bench or extraction')
    sample = buffer.sample(job['deck'], source['width_um'], case[0], case[1], case[2], bank.LOADS[source['work']])
    return {'binding': digest([key, stage, case]), 'values': sample}


def dispatch(jobs, width, bridge):
    if type(width) is not int or not 1 <= width <= 8:
        raise ValueError('unsupported lane count')
    if width == 1:
        return [point(job) for job in jobs]
    if bridge is None:
        raise ValueError('missing pinned Pi host')
    output = subprocess.run(['node', '--experimental-strip-types', str(bridge.resolve(strict=True)),
                             sys.executable, str(width)], input=canonical(jobs), stdout=subprocess.PIPE,
                            timeout=3600, check=True).stdout
    items = {}
    for line in output.splitlines():
        row = parse_json(line)
        fields(row, ('index', 'item'), 'batch lane')
        i, item = row['index'], row['item']
        if type(i) is not int or i not in range(len(jobs)) or i in items:
            raise ValueError('unexpected batch member')
        items[i] = item
    if len(items) != len(jobs):
        raise ValueError('incomplete measurement batch')
    return [items[i] for i in range(len(jobs))]


def measure(source, width=1, bridge=None):
    layout = bank.geometry(source)
    env = environment()
    with TemporaryDirectory(prefix='prism-cell-') as root:
        mask, deck = buffer.masks(Path(root), source['width_um'], source['stages'], layout)
    base = {'environment': env, 'source': source, 'mask': mask}
    decks = {'extracted': deck, 'schematic': buffer.schematic(source['width_um'], source['stages'])}
    jobs = [{**base, 'stage': stage, 'case': case, 'deck': decks[stage]}
            for stage in bank.STAGES for case in bank.CASES]
    results = dispatch(jobs, width, bridge)
    n = len(bank.CASES)
    record = {**base, 'samples': {stage: results[i*n:(i+1)*n] for i, stage in enumerate(bank.STAGES)}}
    if environment() != env:
        raise ValueError('environment changed during measurement')
    bank.evaluate(record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--point', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--work', choices=bank.LOADS, default='W_clock')
    parser.add_argument('--width', type=int, choices=(1, 2, 4), default=2)
    parser.add_argument('--stages', type=int, choices=(2, 4), default=2)
    parser.add_argument('--extension', type=int, choices=(0, 8000), default=0)
    parser.add_argument('--lanes', type=int, default=1)
    parser.add_argument('--bridge', type=Path)
    args = parser.parse_args()
    if args.point:
        result = point(parse_json(sys.stdin.buffer.read(16384)))
    else:
        result = measure(bank.design(args.work, args.width, args.stages, args.extension), args.lanes, args.bridge)
    print(canonical(result).decode())


if __name__ == '__main__':
    main()
