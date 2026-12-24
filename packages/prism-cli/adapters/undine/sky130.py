"""Fresh locked SKY130A processes shared by reference diagnostics and independent replay."""
from contextlib import contextmanager
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryDirectory

from prism_core.canonical import canonical
from . import dac

READ = 'gds read probe.gds\nload {cell}\nselect top cell\nexpand\n'


def run_tool(folder, env, argv, commands=''):
    p = subprocess.run(argv, input=commands, cwd=folder, env=env, capture_output=True, text=True, timeout=60)
    if p.returncode:
        raise ValueError(f'{argv[0]} exited {p.returncode} in {folder.name}')
    return p.stdout + '\n' + p.stderr


def run_magic(folder, pdk, env, commands):
    return run_tool(folder, env, ['magic', '-dnull', '-noconsole', '-rcfile', str(pdk/'libs.tech/magic/sky130A.magicrc')],
                    commands+'quit -noprompt\n')


def fixed_dates(data):
    """Stamp a newly streamed, single-cell Magic output before its first readback."""
    raw = bytearray(data)
    cursor = 0
    seen = []
    while cursor < len(data):
        if cursor + 4 > len(data):
            raise ValueError('truncated Magic stream')
        size, tag = struct.unpack_from('>HH', raw, cursor)
        if size < 4 or size % 2 or cursor + size > len(data):
            raise ValueError('invalid Magic record length')
        if tag in (0x0102, 0x0502):  # BGNLIB and BGNSTR include two timestamps each.
            if size != 28:
                raise ValueError('invalid GDS timestamp')
            seen.append(tag)
            struct.pack_into('>12H', raw, cursor+4, *((100, 1, 1, 0, 0, 0)*2))
        cursor += size
    if seen != [0x0102, 0x0502] or not data.endswith(b'\x00\x04\x04\x00'):
        raise ValueError('expected one GDS library and structure')
    return bytes(raw)


@contextmanager
def environment(probe_input=None):
    with TemporaryDirectory(prefix='prism-sky130-') as tmp:
        root = Path(tmp)
        # Verify the installed tool versions and PDK tree with the existing native preflight.
        dac.execute(root, Path(__file__).resolve().parents[2], probe_input)
        lock = json.loads((dac.VIEWS/'undine.lock').read_bytes())
        pin = lock['pdk_pin']
        pdk = Path(os.environ['PRISM_PDK_ROOT']).resolve()/'ciel'/pin['family']/'versions'/pin['commit']/pin['variant']
        if not re.fullmatch(r'/[A-Za-z0-9_./-]+', str(pdk)):
            raise ValueError('unsafe model path')
        tools = Path(os.environ['PRISM_UNDINE_ROOT']).resolve()/'.pixi/envs/default/bin'
        env = dict(PATH=f'{tools}:/usr/bin:/bin', PDK_ROOT=str(pdk.parent), PDK=pdk.name, PDKPATH=str(pdk),
                   HOME=tmp, TMPDIR=tmp, LC_ALL='C.UTF-8')
        yield root, pdk, env, lock


def stream_gds(folder, pdk, env, layout):
    stream = run_magic(folder, pdk, env, layout+'feedback save stream-feedback.txt\n')
    if (folder/'stream-feedback.txt').stat().st_size or 'problems occurred' in stream:
        raise ValueError('Magic reported GDS generation errors')
    gds = folder/'probe.gds'
    # Magic still emits a wall-clock timestamp even with nodatestamp.
    mask = fixed_dates(gds.read_bytes())
    gds.write_bytes(mask)
    return mask


def netgen(folder, pdk, env, cell, filename):
    report = filename+'.lvs'
    run_tool(folder, env, ['netgen', '-batch', 'lvs', f'ref.spice {cell}', f'{filename} {cell}',
                           str(pdk/'libs.tech/netgen/sky130A_setup.tcl'), report])
    return folder/report


# Use the pinned waveform reader in its native Python. Only the scalar projection crosses back.
PROJECT = """
from hashlib import sha256
from pathlib import Path
import json, sys
sys.path.insert(0, sys.argv[1])
from adapters.undine import dac
from undine.simulation.sim import read_raw
raw = Path('out.raw')
fingerprint = sha256(raw.read_bytes()).hexdigest()
traces = read_raw(raw)
metrics, _ = dac.project_run(Path.cwd(), Path(sys.argv[2]), 'dac4', fingerprint, traces,
                             Path('log.txt').read_bytes(), vdd_mv=int(sys.argv[3]))
if len(sys.argv) == 5:
    from adapters.undine import dac_bias
    times = traces['data']['time']
    metrics = {'metrics': metrics, 'bias': dac_bias.observe(traces, json.loads(sys.argv[4])),
               'max_step_ps': round(float(max(b-a for a, b in zip(times, times[1:]))) * 1e12)}
if sha256(raw.read_bytes()).hexdigest() != fingerprint:
    raise ValueError('changed waveform during projection')
from prism_core.canonical import canonical
print(canonical(metrics).decode())
"""


def transient(folder, pdk, env, bench, mv, *, bias_probe=None):
    source = bench.replace(dac.LIB_TOKEN, str(pdk/dac.LIB))
    (folder/'bench.cir').write_text(source)
    result = subprocess.run(['ngspice', '-n', '-b', 'bench.cir'], cwd=folder, env=env, timeout=180,
                            capture_output=True, check=True)
    log = result.stdout+b'\n'+result.stderr
    if re.search(rb'(?im)^\s*(error|fatal|warning)', log):
        raise ValueError('unexpected RC simulation diagnostic')
    (folder/'log.txt').write_bytes(log)
    args = [] if bias_probe is None else [canonical(bias_probe).decode()]
    data = run_tool(folder, env, ['python', '-IB', '-c', PROJECT, str(Path(__file__).resolve().parents[2]),
                                  str(pdk), str(mv), *args])
    if (folder/'bench.cir').read_text() != source:
        raise ValueError('changed DAC transient deck')
    result_data = json.loads(data)
    if canonical(result_data) != data.strip().encode():
        raise ValueError('ambiguous projected DAC metrics')
    return result_data


DRC = READ + 'drc style drc(full)\ndrc on\ndrc check\ndrc catchup\nputs "DRC=[drc listall why]"\n'
EXTRACT = READ + """extract all
ext2spice lvs
ext2spice subcircuit top on
ext2spice -o extract.spice
ext2spice cthresh 0
ext2spice -o pex.spice
"""


def check_lvs(report, case):
    # Netgen exits zero even on mismatches. Match this fixture's complete final section.
    if report.count('Final result:') != 1:
        raise ValueError('missing or ambiguous Netgen result')
    before, final = report.split('Final result:')
    final = ' '.join(final.split())
    match = 'Circuits match uniquely.'
    expected = {'nominal': match+' .',
                'width': match+' Property errors were found. The following cells had property errors: probe',
                'open': 'Top level cell failed pin matching.', 'pins': 'Top level cell failed pin matching.'}
    if final != expected[case] or (case == 'nominal' and 'Cell pin lists are equivalent.' not in before):
        raise ValueError(f'unexpected Netgen result for {case}')


def compare_lvs(folder, pdk, env, cell, filename, expected='nominal'):
    check_lvs(netgen(folder, pdk, env, cell, filename).read_text(), expected)


def extract_cell(folder, pdk, env, cell, layout, reference, expected='nominal'):
    magic = partial(run_magic, folder, pdk, env)
    fingerprint = sha256(stream_gds(folder, pdk, env, layout)).hexdigest()
    gds = folder/'probe.gds'
    # Run DRC and extraction in distinct processes. The two must reread the same GDS.
    check = magic(DRC.replace('{cell}', cell))
    if ('DRC style is now "drc(full)"' not in check or 'No errors found.' not in check
            or re.findall(r'^DRC=(.*)$', check, re.M) != ['']):
        raise ValueError(f'unexpected DRC result for {cell}')
    magic(EXTRACT.replace('{cell}', cell))
    (folder/'ref.spice').write_text(reference)
    compare_lvs(folder, pdk, env, cell, 'extract.spice', expected)
    if fingerprint != sha256(gds.read_bytes()).hexdigest():
        raise ValueError('GDS changed during inspection')
    return fingerprint


def terminals(card):
    return 3 if card[4] == 'sky130_fd_pr__res_high_po_1p41' else 4


def devices(text):
    cards = [line.split() for line in text.splitlines() if line.startswith('X')]
    signature = []
    nets = set()
    for card in cards:
        n = terminals(card)
        nets.update(card[1:n+1])
        params = dict(item.lower().split('=') for item in card[n+2:])
        signature.append((card[n+1], params['l'], params.get('w')))
    return sorted(signature), len(nets)


def inspect_cell(cell, reference_text, circuit, pex):
    """Check exact dimensions independently of the PDK's LVS tolerance."""
    pins, = [line for line in reference_text.splitlines() if line.startswith('.subckt ')]
    models, nets = devices(circuit)
    caps = re.findall(r'^C\d+ .*$', pex, re.M)
    if (not models or (models, nets) != devices(reference_text) or pins not in circuit.splitlines()
            or not caps or re.sub(r'^C\d+ .*\n', '', pex, flags=re.M) != circuit):
        raise ValueError(f'unexpected {cell} devices, dimensions, pins or parasitic extraction')
    return {'devices': len(models), 'nets': nets, 'pins': pins.split()[2:], 'capacitors': len(caps)}
