"""Exact, pre-reduction SKY130A DAC checks for two independently netlisted views."""
from collections import Counter
import re

from .canonical import digest, fields, hex_digest
from .dac_work import WIDTHS, validate_design

TOP = 'tt_um_eleva4890_dac4'
PDK = '8afc8346a57fe1ab7934ba5a6056ea8b43078e71'
SETUP = '7a33f3f54fab57a9d9b0887ac7b7b64ce6c454110e8b7f01f3cfb90a1282dc94'

PFET = 'sky130_fd_pr__pfet_01v8'
NFET = 'sky130_fd_pr__nfet_01v8'
UNIT = 'sky130_fd_pr__res_high_po_1p41'


def interface(tile):
    """Seven active pins. The other top ports must be present and electrically unused."""
    if not tile:
        return ['d0', 'd1', 'd2', 'd3', 'ua0', 'vdd', 'vss'], set()
    active = [f'ui_in[{i}]' for i in range(4)] + ['ua[0]', 'vdpwr', 'vgnd']
    unused = {'clk', 'ena', 'rst_n', *(f'ui_in[{i}]' for i in range(4, 8)),
              *(f'uio_in[{i}]' for i in range(8)), *(f'ua[{i}]' for i in range(1, 8))}
    return active, unused


def _cards(text, cell, source):
    lines = text.lower().replace('\n+ ', ' ').replace('\n*+ ', ' ').splitlines()
    rows = [line.split() for line in lines if line.strip() and not line.lstrip().startswith('*')]
    if source == 'magic' and len(rows) >= 2 and rows[0][:2] == ['.subckt', cell] and rows[-1] == ['.ends']:
        pins = rows[0][2:]
    elif source == 'xschem' and rows and rows[-1] == ['.end']:
        headers = [line.split()[1:] for line in lines if line.startswith('*.pininfo ')]
        if (not lines or lines[0] != f'** {cell} flat netlist' or len(headers) != (5 if cell == 'dac4' else 6)
                or headers[-4:] != [['d:i', 'y:o', 'vdd:b', 'vss:b']]*4):
            raise ValueError('unexpected flat Xschem hierarchy')
        if sorted(headers[-5]) != ['d0:i', 'd1:i', 'd2:i', 'd3:i', 'ua0:o', 'vdd:b', 'vss:b']:
            raise ValueError('unexpected DAC core pin directions')
        pins = [token.split(':')[0] for token in headers[0]]
        if cell != 'dac4' and headers[0] != [p+(':b' if p.startswith('ua[') or p in ('vdpwr', 'vgnd') else ':i')
                                             for p in pins]:
            raise ValueError('unexpected DAC tile pin directions')
        rows = [[]] + rows
    else:
        raise ValueError('unexpected flat DAC netlist envelope')
    if len(set(pins)) != len(pins) or len(rows) != 31:
        raise ValueError('wrong terminal or instance count')
    return set(pins), rows[1:-1]


def _properties(items, expected):
    values = {}
    for item in items:
        key, _, value = item.partition('=')
        if not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', value) or key in values:
            raise ValueError('ambiguous device property')
        values[key] = value
    if values.keys() != expected:
        raise ValueError('unexpected DAC device properties')
    for key in ('m', 'mult', 'nf'):
        if values.get(key, '1') != '1':
            raise ValueError('unexpected DAC multiplicity')
    return values


def verify_flat(text, cell, width, source):
    """Follow each complementary pair from its input and each 2R branch to its tap.

    Internal node IDs are local to each tool. Counting the entire reachable circuit
    also excludes dangling devices, substituted ports and accidental shared nodes.
    """
    pins, cards = _cards(text, cell, source)
    return _verify_devices(pins, cards, cell, width, source)


def _verify_devices(pins, cards, cell, width, source):
    if type(width) is not int or width not in WIDTHS:
        raise ValueError('unsupported DAC width')
    active, unused = interface(cell != 'dac4')
    if pins != set(active) | unused:
        raise ValueError('wrong electrical ports')
    *inputs, out, vdd, vss = active
    names: set[str] = set()
    nets: set[str] = set()
    fets, resistors = {}, []
    for row in cards:
        if len(row) < 6 or not row[0].startswith('x') or row[0] in names:
            raise ValueError('expected unique SKY130A device instances')
        names.add(row[0])
        if row[4] == UNIT:
            a, b, bulk = row[1:4]
            p = _properties(row[5:], {'l'} if source == 'magic' else {'l', 'mult', 'm'})
            if a == b or bulk != vss or p['l'] != '40':
                raise ValueError('wrong unit resistor or substrate')
            resistors.append(frozenset((a, b)))
            nets.update((a, b, bulk))
        elif row[5] in (PFET, NFET):
            a, gate, b, bulk, kind = row[1:6]
            p = _properties(row[6:], {'l', 'w', 'ad', 'as', 'pd', 'ps'} if source == 'magic'
                            else {'l', 'w', 'nf', 'm'})
            rail = vdd if kind == PFET else vss
            if (p['l'] != '0.15' or bulk != rail or a == b or rail not in (a, b) or (gate, kind) in fets):
                raise ValueError('wrong inverter gate, rail, length or substrate')
            fets[gate, kind] = (b if a == rail else a, p['w'])
            nets.update((a, gate, b, bulk))
        else:
            raise ValueError('non-primitive or unknown DAC cell')
    if (len(nets) != 23 or len(fets) != 16 or len(resistors) != 13
            or nets & pins != set(active) or '0' in nets):
        raise ValueError('incomplete DAC, unexpected global or unused pin connection')

    occupied = set(active)
    taps = []
    for bit, gate in enumerate(inputs):
        for size in (1, width):
            drain, w = fets.pop((gate, NFET), (None, None))
            if w != str(size) or fets.pop((gate, PFET), None) != (drain, str(2*size)) or drain in occupied:
                raise ValueError('wrong inverter pairing or channel width')
            occupied.add(drain)
            gate = drain
        for step in range(2):
            options = [pair for pair in resistors if gate in pair]
            if len(options) != 1:
                raise ValueError('open or branched 2R leg')
            pair, = options
            resistors.remove(pair)
            other, = pair - {gate}
            if other in occupied and not (bit == 3 and step == 1 and other == out):
                raise ValueError('shorted DAC branch')
            occupied.add(other)
            gate = other
        taps.append(gate)
    if fets or taps[-1] != out or len(nets - occupied) != 1:
        raise ValueError('wrong DAC output or termination')
    term, = nets - occupied
    chain = [vss, term, *taps]
    if Counter(resistors) != Counter(frozenset((a, b)) for a, b in zip(chain, chain[1:])):
        raise ValueError('wrong ladder order or termination')
    return {'devices': len(cards), 'active_nets': len(nets), 'terminals': len(pins), 'unused': sorted(unused)}


def verify_reduction(report, cell):
    """Pin the official Netgen reduction. Only PDK primitive models can be placeholders."""
    verify_pins(report, cell)
    if report.count('Subcircuit summary:') != 1 or report.count('Netlists match uniquely.') != 1:
        raise ValueError('missing or ambiguous Netgen summary')
    primitives = {PFET, NFET, UNIT}
    boxes = [line for line in report.splitlines() if re.search(r'black box|placeholder', line, re.I)]
    expected = [f'Circuit 1 cell {k} and Circuit 2 cell {k} are black boxes.' for k in primitives]
    expected += [f'Warning: Equate pins:  cell {k} is a placeholder, treated as a black box.'
                 for k in primitives for _ in range(2)]
    if Counter(boxes) != Counter(expected):
        raise ValueError('unexpected black box or unverified hierarchy')
    summary = report.split('Subcircuit summary:')[1].split('Netlists match uniquely.')[0]
    rows = [tuple(item.strip() for item in line.split('|')) for line in summary.splitlines()
            if '|' in line and not line.startswith('-')]
    totals = [f'{UNIT} (13->8)', f'{PFET} (8)', f'{NFET} (8)', 'Number of devices: 24', 'Number of nets: 18']
    if Counter(rows) != Counter([(f'Circuit 1: {cell}', f'Circuit 2: {cell}'), *((s, s) for s in totals)]):
        raise ValueError('unverified Netgen reduction')
    return {'devices': 24, 'active_nets': 18, 'primitive_models': sorted(primitives)}


def verify_hierarchy(text, cell, width):
    """Expand just the installed three-level DAC grammar. No general SPICE evaluation."""
    rows = [line.split() for line in text.lower().replace('\n+ ', ' ').splitlines()
            if line.strip() and not line.lstrip().startswith('*')]
    if not rows or rows.pop() != ['.end']:
        raise ValueError('incomplete hierarchical DAC')

    def block(name, pins):
        if not rows or rows[0][:2] != ['.subckt', name] or rows[0][2:] != pins:
            raise ValueError('wrong DAC hierarchy or port order')
        end = rows.index(['.ends'])
        body = rows[1:end]
        del rows[:end+1]
        return body

    active, unused = interface(True)
    if cell == TOP:
        if (not rows or sorted(rows[0][2:]) != sorted([*active, *unused])
                or block(TOP, rows[0][2:]) != [['xcore', *active, 'dac4']]):
            raise ValueError('changed DAC wrapper')
    elif cell != 'dac4':
        raise ValueError('unknown DAC cell')
    pins = interface(False)[0]
    macro = block('dac4', pins)
    driver = block('drv', ['d', 'y', 'vdd', 'vss'])
    if rows or len(driver) != 4 or len(macro) != 17:
        raise ValueError('unexpected DAC instance count')
    devices = [r for r in macro if len(r) > 4 and r[4] == UNIT]
    if len(devices) != 13:
        raise ValueError('missing DAC ladder')
    # Keep each instance's private nets separate from all user-chosen SPICE names.
    for bit in range(4):
        inst, = [r for r in macro if r[0] == f'xbit{bit}']
        if len(inst) != 6 or inst[1] != pins[bit] or inst[3:] != ['vdd', 'vss', 'drv']:
            raise ValueError('wrong driver instance')
        ports = dict(zip(('d', 'y', 'vdd', 'vss'), inst[1:5], strict=True))
        for row in driver:
            if (len(row) < 6 or not row[0].startswith('x') or row[5] not in (PFET, NFET)
                    or any(not re.fullmatch('[a-z][a-z0-9_]*', n) for n in row[1:5])):
                raise ValueError('unexpected driver device')
            nets = [ports.get(n, (bit, n)) for n in row[1:5]]
            devices.append([f'xbit{bit}.{row[0]}', *nets, *row[5:]])
    return _verify_devices(set(pins), devices, 'dac4', width, 'xschem')


def verify_pins(report, cell):
    """A unique device match alone can still have property or I/O failures."""
    if (report.count('Final result:') != 1 or report.count('Netlists match uniquely.') != 1
            or re.search(r'\b(?:mismatch(?:es)?|errors?|failed)\b', report, re.I)):
        raise ValueError('missing, ambiguous or failed Netgen result')
    _, tail = report.split('Netlists match uniquely.')
    expected = (f'Cell pin lists are equivalent. Device classes {cell} and {cell} are equivalent. '
                'Final result: Circuits match uniquely. .')
    pins, marker, rest = tail.partition('Cell pin lists are equivalent.')
    if ' '.join((marker+rest).split()) != expected:
        raise ValueError('missing or inconsistent Netgen final section')
    active, unused = interface(cell != 'dac4')
    lines = [line.strip() for line in pins.splitlines() if line.strip() and not line.startswith('-')]
    labels = [tuple(col.strip().lower() for col in line.split('|')) for line in lines[1:]]
    if (lines[:1] != ['Subcircuit pins:'] or not labels or labels[0] != (f'circuit 1: {cell}', f'circuit 2: {cell}')
            or sorted(labels[1:]) != sorted((p, p) for p in [*active, *unused])):
        raise ValueError('changed Netgen pin mapping')


def binding(audit, gds_sha256, *, candidate=None):
    """Bind both checked masks and the locked extraction recipe. No CI or promotion claim."""
    fields(audit, {'archive_sha256', 'core_sha256', 'gds_sha256', 'lock_sha256', 'driver_n_um',
                   'pdk', 'netgen_setup_sha256', 'extract_sha256'}, 'DAC LVS audit')
    for key in ('archive_sha256', 'core_sha256', 'gds_sha256', 'lock_sha256', 'extract_sha256'):
        hex_digest(audit[key], key)
    design = {'schema': 'prism.dac-design/v1', 'work': 'W_dac', 'driver_n_um': audit['driver_n_um']}
    validate_design(design)
    if (audit['pdk'] != PDK or audit['netgen_setup_sha256'] != SETUP
            or audit['gds_sha256'] != gds_sha256 or audit['core_sha256'] == gds_sha256
            or (candidate is not None and (candidate['design_sha256'] != digest(design)
                                           or candidate['lock_sha256'] != audit['lock_sha256']))):
        raise ValueError('unbound independent LVS evidence')
    return audit
