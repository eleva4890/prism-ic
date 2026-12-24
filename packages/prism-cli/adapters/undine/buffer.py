"""Fixed SKY130A buffer test vehicle. All netlists and tool scripts originate in this installation."""
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import struct
from tempfile import TemporaryDirectory

from . import dac, sky130


def toolchain():
    lock = json.loads((dac.VIEWS/'undine.lock').read_bytes())
    pin = lock['pdk_pin']
    pdk = Path(os.environ['PRISM_PDK_ROOT']).resolve()/'ciel'/pin['family']/'versions'/pin['commit']/pin['variant']
    tools = Path(os.environ['PRISM_UNDINE_ROOT']).resolve()/'.pixi/envs/default/bin'
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+', str(pdk)) or not (pdk/dac.LIB).is_file():
        raise ValueError('missing locked SKY130A')
    return pdk, tools, lock


def _env(root, pdk, tools):
    return dict(PATH=f'{tools}:/usr/bin:/bin', PDK_ROOT=str(pdk.parent), PDK=pdk.name, PDKPATH=str(pdk),
                HOME=str(root), TMPDIR=str(root), LC_ALL='C.UTF-8', OMP_NUM_THREADS='1',
                OPENBLAS_NUM_THREADS='1', OMP_WAIT_POLICY='PASSIVE')


def schematic(width, stages):
    nets = ['A', *(f'n{i}' for i in range(1, stages)), 'Y']
    lines = [f'* buffer\n.subckt driver_{width} A Y VDD VSS']
    for i, (src, dst) in enumerate(zip(nets, nets[1:])):
        w = width if dst == 'Y' else 1
        for device, rail, size in (('n', 'VSS', w), ('p', 'VDD', 2*w)):
            lines.append(f'X{device}{i} {dst} {src} {rail} {rail} sky130_fd_pr__{device}fet_01v8 L=0.15 W={size}')
    return '\n'.join(lines)+f'\n.ends driver_{width}\n'


def _li_area(data):
    """Exact shoelace sum of the nonoverlapping LI1 boundary tiles emitted by this flat Magic recipe."""
    offset = area = 0
    layer = purpose = None
    while offset < len(data):
        size, tag = struct.unpack_from('>HH', data, offset)
        if size < 4 or offset + size > len(data):
            raise ValueError('malformed GDS')
        if tag == 0x0800:
            layer = purpose = None
        if tag == 0x0D02:
            layer, = struct.unpack_from('>H', data, offset+4)
        if tag == 0x0E02:
            purpose, = struct.unpack_from('>H', data, offset+4)
        if tag == 0x1003 and (layer, purpose) == (67, 20):
            pts = list(struct.iter_unpack('>ii', data[offset+4:offset+size]))
            if len(pts) < 5 or pts[0] != pts[-1]:
                raise ValueError('invalid LI boundary')
            area += abs(sum(x*v-y*u for ((x, y), (u, v)) in zip(pts, pts[1:])))//2
        if tag == 0x1100:
            layer = purpose = None
        offset += size
    if not area:
        raise ValueError('empty LI mask')
    return area


def ordered_deck(deck):
    """Only local instance IDs and serialization order are immaterial in this flat cell."""
    lines = deck.splitlines()
    begin, = [line for line in lines if line.startswith('.subckt ')]
    if (len(set(line.split()[0] for line in lines if line.startswith(('C', 'X'))))
            != sum(line.startswith(('C', 'X')) for line in lines)
            or [line for line in lines if line and not line.startswith(('*', 'C', 'X'))] != [begin, '.ends']):
        raise ValueError('unexpected flat extraction')
    cards: list[str] = []
    for tag in ('X', 'C'):
        bodies = []
        for line in lines:
            if not re.fullmatch(tag+r'[0-9]+ .*', line):
                if line.startswith(tag):
                    raise ValueError('unknown extracted device')
                continue
            row = line.split()[1:]
            if tag == 'C':
                a, b, value = row
                row = [*sorted((a, b)), value]
            bodies.append(' '.join(row))
        cards.extend(f'{tag}{i} {body}' for i, body in enumerate(sorted(bodies)))
    return '\n'.join([begin, *cards, '.ends', ''])


def masks(root, width, stages, layout):
    pdk, tools, _ = toolchain()
    env = _env(root, pdk, tools)
    cell = f'driver_{width}'
    ref = schematic(width, stages)
    pin = sky130.extract_cell(root, pdk, env, cell, layout, ref+'.end\n')
    circuit = (root/'extract.spice').read_text()
    pex = (root/'pex.spice').read_text()
    facts = sky130.inspect_cell(cell, ref, circuit, pex)
    pex = ordered_deck(pex)
    check = sky130.run_magic(root, pdk, env, sky130.READ.format(cell=cell) +
                             'extract all\nantennacheck\nfeedback save antenna.txt\n'
                             'puts "ANT=[feedback count]"\nputs "BOX=[box values]"\n')
    if ('antennacheck finished.' not in check or (root/'antenna.txt').read_bytes()
            or re.findall(r'^ANT=(.*)$', check, re.M) != ['0']):
        raise ValueError('antenna failure')
    box, = re.findall(r'^BOX=([0-9 -]+)$', check, re.M)
    x, y, u, v = map(int, box.split())
    gds = (root/'probe.gds').read_bytes()
    if sha256(gds).hexdigest() != pin or u <= x or v <= y:
        raise ValueError('different buffer geometry')
    caps = [line.split() for line in pex.splitlines() if re.match(r'C[0-9]+ ', line)]
    def zf(value):
        return int(Decimal(value[:-1])*1000000) if value.endswith('f') else int(Decimal(value)*10**21)
    return {**facts, 'gds_sha256': pin, 'area_nm2': (u-x)*(v-y)*25, 'li_nm2': _li_area(gds),
            'pex_sha256': sha256(pex.encode()).hexdigest(), 'netlist_sha256': sha256(ref.encode()).hexdigest(),
            'cap_zf': sum(zf(c[3]) for c in caps),
            'coupling_zf': sum(zf(c[3]) for c in caps if not {'VDD', 'VSS'}.intersection(c[1:3]))}, pex


def models(pdk, corner):
    # This bench instantiates only these two primitives and ideal passives.
    # Preserve the foundry include order, including the mismatch definitions.
    folder = (pdk/dac.LIB).parent/'corners'
    lines = (folder/f'{corner}.spice').read_text().splitlines()
    paths = [folder/line.split('"')[1] for line in lines if line.startswith('.include "')
             and re.search(r'/sky130_fd_pr__[np]fet_01v8__', line)]
    if (len(paths) != 4 or any(not p.resolve().is_relative_to(pdk.resolve()) for p in paths)
            or not all(sum(f'__{d}fet_01v8__' in p.name for p in paths) == 2 for d in 'np')):
        raise ValueError('unexpected SKY130A model inventory')
    return [*paths, folder.parent/'all.spice']


def sample(deck, width, corner, mv, temp, load_ff, *, full=False):
    pdk, tools, _ = toolchain()
    if not (type(width) is int and width in (1, 2, 4) and corner in ('tt', 'ss', 'ff')
            and type(mv) is int and mv in (1710, 1800, 1890) and type(temp) is int and temp in (0, 27, 70)
            and type(load_ff) is int and 1 <= load_ff <= 100):
        raise ValueError('unexpected buffer stimulation')
    if (not isinstance(deck, str) or len(deck) > 8192 or not deck.isascii() or not deck.endswith('\n')
            or not all(re.fullmatch(r'(?:\* |\.subckt |\.ends|[XC][A-Za-z0-9]+ )[A-Za-z0-9_#=: .-]*', line)
                       for line in deck.split('\n') if line)):
        raise ValueError('unexpected SPICE command')
    # Capture both rails and all internal nodes, not just the observed output.
    internal = sorted({net for s in deck.splitlines() if s.startswith('X') for net in s.split()[1:5]}
                      - {'A', 'Y', 'VDD', 'VSS'})
    measures = []
    for i, signal in enumerate(['y', *(f'xb.{n}' for n in internal)]):
        measures.extend([f'.meas tran hi{i} max v({signal})', f'.meas tran lo{i} min v({signal})'])
    library = (f'.lib "{pdk/dac.LIB}" {corner}' if full else
               '.param mc_mm_switch=0 mc_pr_switch=0\n' +
               '\n'.join(f'.include "{path.resolve()}"' for path in models(pdk, corner)))
    text = f"""* frozen capacitive buffer transient
{library}
{deck}
.temp {temp}
Vs vdd 0 {mv/1000}
Vin a 0 dc 0 ac 1 PULSE(0 {mv/1000} 1n 100p 100p 4n 10n)
Xb a y vdd 0 driver_{width}
Cload y 0 {load_ff}f
Rload y 0 1meg
.tran 5p 9n 0 5p
.meas tran rising trig v(a) val={mv/2000} rise=1 targ v(y) val={mv/2000} rise=1
.meas tran falling trig v(a) val={mv/2000} fall=1 targ v(y) val={mv/2000} fall=1
.meas tran high find v(y) at=4.9n
.meas tran low find v(y) at=8.9n
.meas tran idle avg i(Vs) from=4.4n to=4.9n
.meas tran peak min i(Vs)
.meas tran back max i(Vs)
{chr(10).join(measures)}
.control
run
echo BEGIN_NOISE
noise V(y) Vin dec 10 1k 100meg
print onoise_total
quit
.endc
.end
"""
    with TemporaryDirectory(prefix='prism-buffer-') as d:
        root = Path(d)
        (root/'bench.cir').write_text(text)
        log = sky130.run_tool(root, _env(root, pdk, tools), ['ngspice', '-n', '-b', 'bench.cir'])
    # The fixed primitive has no explicit source/drain series resistor. ngspice
    # reports its 1 mOhm model default in .noise, once per terminal. Record the
    # count; never filter a transient diagnostic or a different noise warning.
    transient, noise = log.split('BEGIN_NOISE\n')
    noise, resets = re.subn(r'(?m)^Warning: (Source|Drain) conductance reset to 1\.0e3 mho\.$', '', noise)
    if resets not in (0, 4*(len(internal)+1)):
        raise ValueError('unexpected model conductance diagnostics')
    log = transient + noise
    if re.search(r'(?im)^\s*(error|fatal|warning)|measurement .*failed|timestep too small', log):
        raise ValueError('ngspice did not complete the buffer bench')

    def quantity(key, scale):
        value, = re.findall(rf'^{key}\s*=\s*(\S+)', log, re.M)
        return int((Decimal(value)*scale).to_integral_value(rounding=ROUND_CEILING))

    peak = max(quantity('peak', -10**9), quantity('back', 10**9))
    hi = max([mv*1000, *(quantity(f'hi{i}', 10**6) for i in range(len(internal)+1))])
    lo = min([0, *(quantity(f'lo{i}', -10**6)*-1 for i in range(len(internal)+1))])
    return {'rise_ps': quantity('rising', 10**12), 'fall_ps': quantity('falling', 10**12),
            'high_uv': -quantity('high', -10**6), 'low_uv': quantity('low', 10**6),
            'noise_nv': quantity('onoise_total', 10**9), 'conductance_defaults': resets,
            'static_na': quantity('idle', -10**9), 'peak_na': peak, 'span_uv': hi-lo}
