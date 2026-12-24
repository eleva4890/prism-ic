"""Portable independent DAC LVS evidence. Offline inspection never grants a Work pass."""
from hashlib import sha256
from pathlib import Path
import re

from adapters.undine import dac
from adapters.undine.sky130 import READ, netgen, run_magic, run_tool, transient
from prism_core.canonical import canonical, digest
from prism_core.dac_lvs import SETUP, TOP, binding, verify_flat, verify_hierarchy, verify_reduction
from prism_core.dac_work import WIDTHS, screen
from .documents import file_hashes, load_json, parse_json, read_file
from .tt_archive import members, pack

SCHEMATIC = Path(__file__).with_name('dac_schematic')
SOURCES = ('dac4.sch', 'dac4.sym', 'drv.sch', 'drv.sym', TOP+'.sch', 'lvs.rc')


def drawings(width):
    if type(width) is not int or width not in WIDTHS:
        raise ValueError('unsupported DAC driver width')
    files = {name: read_file(SCHEMATIC/name) for name in SOURCES}
    driver = files['drv.sch']
    for kind, scale in (('p', 2), ('n', 1)):
        # Reuse the exact junction geometry of the same width in this drawing.
        key = f'name=M{kind}1 model={kind}fet_01v8 spiceprefix=X L=0.15 '.encode()
        line, = [line for line in driver.splitlines() if key in line]
        if not line.split(key)[1].startswith(f'W={4*scale} '.encode()):
            raise ValueError('wrong driver geometry')
        suffix, = [row.split(b' W=')[1] for row in files['drv.sch'].splitlines()
                   if f' W={width*scale} '.encode() in row]
        driver = driver.replace(line, line.split(key)[0]+key+b'W='+suffix)
    files['drv.sch'] = driver
    return files


def bench_files(width):
    """A separate inspectable testbench instantiates the exact LVS macro with the locked stimulus."""
    _, oracle = dac.work_inputs(width)
    text = oracle.decode('ascii')
    sources = []
    for bit in range(4):
        line, = [row for row in text.splitlines() if row.startswith(f'Vin{bit} d{bit} 0 ')]
        wave = line.split(' ', 3)[3]
        x = -510 + bit*170
        sources.extend([f'C {{devices/vsource.sym}} {x} 360 0 0 {{name=Vin{bit} value="{wave}" hide_texts=true}}',
                        f'C {{devices/lab_pin.sym}} {x} 330 0 0 {{name=high{bit} lab=d{bit}}}',
                        f'C {{devices/lab_pin.sym}} {x} 390 0 0 {{name=low{bit} lab=0}}',
                        f'T {{Vin{bit}}} {x+30} 350 0 0 0.34 0.34 {{layer=8}}'])
    block = text[text.index('.lib '):].removesuffix('.end\n').replace(dac.LIB_TOKEN, '$PDKPATH/'+dac.LIB)
    block += '.control\nrun\nwrite out.raw\nquit\n.endc'
    bench = read_file(SCHEMATIC/'tb_dac4.sch.in').decode('ascii')
    if bench.count('@SOURCES@') != 1 or bench.count('@COMMANDS@') != 1:
        raise ValueError('incomplete DAC review bench')
    bench = bench.replace('@SOURCES@', '\n'.join(sources)).replace('@COMMANDS@', block)
    return {'bench.rc': read_file(SCHEMATIC/'bench.rc'), 'tb_dac4.sch': bench.encode('ascii')}


CELLS = ('dac4', TOP)
VIEWS = ('probe.gds', 'ref.spice', 'flat.spice', 'extract.spice', 'netgen.lvs')


def cell_report(files, cell, width):
    def text(name):
        return files[cell+'/'+name].decode('ascii')

    core = verify_hierarchy(text('ref.spice'), cell, width)
    stats = verify_flat(text('flat.spice'), cell, width, 'xschem')
    if (core['devices'] != stats['devices'] or core['active_nets'] != stats['active_nets']
            or verify_flat(text('extract.spice'), cell, width, 'magic') != stats):
        raise ValueError('inconsistent independent extraction')
    return {'cell': cell, 'gds_sha256': sha256(files[cell+'/probe.gds']).hexdigest(),
            'unreduced': stats, 'reduced': verify_reduction(text('netgen.lvs'), cell),
            'result': 'matched', 'property_errors': 0}


def inspection(entries, build, width, points, measured, lock, setup):
    if type(points) is not int or points < 1801:
        raise ValueError('incomplete Xschem waveform readback')
    test = {'scope': 'nominal_schematic', 'waveform_points': points,
            'measurement': measured, 'screen': screen(build, measured)}
    return {'nominal_test': test, 'schema': 'prism.dac-independent-lvs/v1', 'status': 'diagnostic_only',
            'driver_n_um': width, 'pdk': lock['pdk_pin']['commit'], 'netgen_setup_sha256': setup,
            'tools': lock['tools'], 'pins': 53, 'grounded_outputs': 24,
            'cells': {cell: cell_report(entries, cell, width) for cell in CELLS},
            'files': file_hashes(entries), 'can_promote': False, 'can_tapeout': False}


def verify(data, expected, build, gds_sha256):
    """Recompute an integrity audit. Never source scripts or invoke EDA from archive members."""
    if type(data) is not bytes or not 0 < len(data) <= 4 * 1024**2:
        raise ValueError('expected bounded immutable LVS ZIP')
    names = {*SOURCES, 'bench.rc', 'tb_dac4.sch', 'inspection.json',
             *(cell+'/'+name for cell in CELLS for name in VIEWS)}
    entries = members(data, expected, names)
    if pack(entries) != data:
        raise ValueError('noncanonical LVS ZIP')
    raw = entries.pop('inspection.json')
    report = parse_json(raw)
    if not isinstance(report, dict) or not isinstance(report.get('nominal_test'), dict):
        raise ValueError('invalid LVS report')
    width, test = report.get('driver_n_um'), report['nominal_test']
    sheets = drawings(width) | bench_files(width)
    if any(entries[name] != payload for name, payload in sheets.items()):
        raise ValueError('LVS schematic or bench differs from installed DAC')
    lock = load_json(dac.VIEWS/'undine.lock')
    try:
        rebuilt = inspection(entries, build, width, test['waveform_points'], test['measurement'], lock, SETUP)
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError('invalid LVS measurement or netlist') from exc
    if raw != canonical(rebuilt):
        raise ValueError('LVS report differs from recomputed evidence')
    cells = rebuilt['cells']
    return binding({'archive_sha256': expected, 'core_sha256': cells['dac4']['gds_sha256'],
                    'gds_sha256': cells[TOP]['gds_sha256'], 'lock_sha256': digest(lock), 'driver_n_um': width,
                    'extract_sha256': rebuilt['files'][TOP+'/extract.spice'],
                    'pdk': rebuilt['pdk'], 'netgen_setup_sha256': SETUP}, gds_sha256)


def simulate(folder, pdk, env, sheets):
    folder.mkdir()
    files = sheets
    for name, data in files.items():
        (folder/name).write_bytes(data)
    log = run_tool(folder, env, ['xschem', '-x', '-q', '-n', '-s', '--rcfile', 'bench.rc',
                                 '-o', '.', '-N', 'tb_dac4.spice', 'tb_dac4.sch'])
    if re.search(r'(?i)warning|error|not found|missing|failed|listening to TCP', log):
        raise ValueError('Xschem reported a bench diagnostic')
    deck = read_file(folder/'tb_dac4.spice').decode('ascii')
    if (deck.splitlines().count('Xdut d0 d1 d2 d3 ua0 vdd 0 dac4') != 1
            or deck.count('.subckt dac4 ') != 1 or deck.count('.subckt drv ') != 1):
        raise ValueError('simulation did not instantiate the LVS reference hierarchy')
    record = transient(folder, pdk, env, deck, 1800)
    if any(read_file(folder/k) != v for k, v in files.items()):
        raise ValueError('changed reference during nominal transient')
    # Confirm the data can also be opened by the schematic viewer.
    readback = 'puts "PRISM=[xschem raw_read [pwd]/out.raw tran],[xschem raw datasets],' \
               '[xschem raw points],[xschem raw index v(ua0)],[xschem raw index v(out)]"'
    log = run_tool(folder, env, ['xschem', '-x', '-q', '--rcfile', 'bench.rc', '--command', readback, 'tb_dac4.sch'])
    match, = re.findall(r'^PRISM=1,1,([0-9]+),([0-9]+),([0-9]+)$', log, re.M)
    points, ua, out = map(int, match)
    if points < 1801 or ua == out:
        raise ValueError('incomplete Xschem waveform readback')
    return record, points


def netlist(folder, env, cell):
    args = ['xschem', '-x', '-q', '-n', '-s', '--rcfile', 'lvs.rc', '-o', '.']
    for filename, variant in (('ref.spice', []), ('flat.spice', ['-f'])):
        log = run_tool(folder, env, [*args, *variant, '-N', filename, cell+'.sch'])
        if re.search(r'(?i)warning|error|not found|missing|failed|listening to TCP', log):
            raise ValueError('Xschem reported a diagnostic')
    hier = read_file(folder/'ref.spice')
    return hier, read_file(folder/'flat.spice')


def check_cell(folder, pdk, env, cell, width, mask, sheets):
    folder.mkdir()
    for name, data in sheets.items():
        (folder/name).write_bytes(data)
    # Finish the independent netlists before the mask or extraction is in this directory.
    hier, flat = netlist(folder, env, cell)
    verify_hierarchy(hier.decode('ascii'), cell, width)
    stats = verify_flat(flat.decode('ascii'), cell, width, 'xschem')
    (folder/'probe.gds').write_bytes(mask)
    run_magic(folder, pdk, env, READ.format(cell=cell)+'extract all\next2spice lvs\n'
              'ext2spice subcircuit top on\next2spice -o extract.spice\n')
    circuit = read_file(folder/'extract.spice')
    if verify_flat(circuit.decode('ascii'), cell, width, 'magic') != stats:
        raise ValueError('inconsistent independent extraction')
    # Netgen consumes the original hierarchical reference, not our flattened audit view.
    report = read_file(netgen(folder, pdk, env, cell, 'extract.spice'))
    verify_reduction(report.decode('ascii'), cell)
    inputs = {'probe.gds': mask, 'ref.spice': hier, 'flat.spice': flat, 'extract.spice': circuit}
    if any(read_file(folder/k) != v for k, v in (inputs | sheets).items()):
        raise ValueError('changed schematic, netlist or GDS during independent LVS')
    # Remove only private temporary paths from Xschem comment lines in the review copy.
    def portable(raw):
        for name in sheets:
            for key in ('sch_path', 'sym_path'):
                raw = raw.replace(f'** {key}: {folder/name}\n'.encode(), f'** {key}: {name}\n'.encode())
        if str(folder).encode() in raw:
            raise ValueError('unexpected private path in Xschem output')
        return raw
    files = {cell+'/'+name: portable(data) if name == 'ref.spice' else data for name, data in inputs.items()}
    files[cell+'/netgen.lvs'] = report
    return files


def check_masks(folder, pdk, env, width, core, tile, readback, lock, build, nominal):
    if (readback['pins'] != 53 or readback['grounded_outputs'] != 24 or readback['metal_connectivity'] != 'matched'
            or readback['gds_sha256'] != sha256(tile).hexdigest()):
        raise ValueError('unverified tile aliases or changed mask')
    folder.mkdir()
    sheets = drawings(width) | bench_files(width)
    setup = pdk/'libs.tech/netgen/sky130A_setup.tcl'
    pin = sha256(read_file(setup)).hexdigest()
    entries = dict(sheets)
    for cell, mask in (('dac4', core), (TOP, tile)):
        files = check_cell(folder/cell, pdk, env, cell, width, mask, sheets)
        entries.update(files)
    measured, points = simulate(folder/'bench', pdk, env, sheets)
    if canonical(measured) != canonical(nominal):
        raise ValueError('hierarchical DAC differs from the independent nominal run')
    if sha256(read_file(setup)).hexdigest() != pin or sheets != (drawings(width) | bench_files(width)):
        raise ValueError('changed PDK setup or Xschem source')
    data = inspection(entries, build, width, points, measured, lock, pin)
    archive = pack({**entries, 'inspection.json': canonical(data)})
    checksum = sha256(archive).hexdigest()
    verify(archive, checksum, build, readback['gds_sha256'])
    return {**data, 'archive_sha256': checksum}, archive
