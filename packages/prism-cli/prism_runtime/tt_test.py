"""Separate reproducible test companion for a DAC custom_gds archive."""
from hashlib import sha256

from prism_core.canonical import canonical, digest, hex_digest
from .dac_tile import decks, verify_spec
from .documents import file_hashes, read_file
from .scaffold import TEMPLATES
from .tt_archive import pack

GUIDE = b"""# Four-bit DAC tests

Keep this ZIP separate from the shuttle artifact. In a fresh directory, check
the ZIP digest against the review and the six input hashes in manifest.json
against the exact candidate. The files in this ZIP contain no test results.

## Digital interface

Run `yowasp-yosys -Q -T -s ports.ys` from the extracted directory. Expect a
single successful SAT proof and inspect ports.json for the 11 port groups.
All 24 digital output bits must be zero. UA is an undriven inout in this stub.
This test cannot predict or verify any analog voltage or a physical tie.

## Full-tile simulation inputs

The analog directory contains 27 frozen ngspice templates, one per manifest
case. They require the matched extracted tile rc.spice and the locked SKY130A
models. Neither is included. Use a separate clean directory for each case.
The PRISM tile pin order followed by MID0..MID3, TAP0..TAP2 and TERM is
required. Keep the original template hash and replace @SKY@ in a working
copy with the locked libs.tech/ngspice/sky130.lib.spice path. Run ngspice
in batch mode with rc.spice in that directory. Each run writes out.raw.
Use the PRISM measurement and full-tile checks on one extraction for all
cases. Do not substitute a schematic or infer signoff from a process exit.

## Board worksheet

Select the powered design. Use a voltmeter at UA0 relative to ground
(at least 1 megohm, at most 50 pF). Never drive UA0 or attach an LED or
50 ohm termination. Hold unused inputs low. Apply UI3..UI0 in board.csv
order and wait at least the indicated time after every change. Record
readings in a separate copy. Use the first three rows for a spot check,
then check for increasing output across the 16-code sweep. Ideal values
assume a local 1.8 V supply and are not silicon acceptance limits.
"""


def digital_files(spec):
    verify_spec(spec)
    top = spec['interface']['top']
    script = (f'read_verilog -sv project.v\nhierarchy -check -top {top}\nproc\nwrite_json ports.json\n'
              'sat -verify -prove uo_out 0 -prove uio_out 0 -prove uio_oe 0 -show-ports\n')
    return {'project.v': read_file(TEMPLATES/'dac'/'project.v'), 'ports.ys': script.encode('ascii')}


def prepare(spec, files):
    digital = digital_files(spec)
    contents = dict(digital)
    inputs = {key: hex_digest(files[key], key) for key in ('gds', 'oas', 'lef', 'verilog', 'info', 'docs')}
    if sha256(contents['project.v']).hexdigest() != inputs['verilog']:
        raise ValueError('test requires the installed DAC interface')
    uv = spec['l1']['vdd_mv']*1000
    rows = ['step,code,ui3_ui2_ui1_ui0,min_wait_us,ideal_uv,reading_uv']
    for step, code in enumerate((0, 8, 15, *range(16)), 1):
        rows.append(f'{step},{code},{code:04b},1000,{uv*code//16},')
    contents.update({'README.md': GUIDE, 'board.csv': ('\n'.join(rows)+'\n').encode('ascii')})
    cases = []
    for number, (case, deck) in enumerate(decks(spec), 1):
        path = f'analog/{number:02d}.spice'
        contents[path] = deck
        cases.append({'case': case, 'path': path})
    manifest = {'schema': 'prism.dac-tests/v1', 'contract_sha256': digest(spec), 'inputs': inputs,
                'cases': cases, 'entries': file_hashes(contents)}
    return pack({**contents, 'manifest.json': canonical(manifest)}), digital


def kit(spec, files):
    return prepare(spec, files)[0]


def verify_kit(data, spec, files):
    if (type(data) is not bytes or not data or sha256(data).hexdigest() != files['test']
            or data != kit(spec, files)):
        raise ValueError('expected the exact immutable DAC test ZIP for this candidate')
