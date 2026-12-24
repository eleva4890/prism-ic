"""Validate the DAC interface and summarise previously checked full-tile observations."""
import re

from .canonical import digest, fields, hex_digest

INPUTS = ('VGND', 'VDPWR', 'ena', 'clk', 'rst_n')
BUSES = ('ui_in', 'uio_in')
OUTPUTS = ('uo_out', 'uio_out', 'uio_oe')


def interface(record, spec, files):
    fields(record, {'test_sha256', 'verilog_sha256', 'top', 'creator', 'ports', 'cells', 'proofs'}, 'DAC test')
    for key in ('test', 'verilog'):
        if hex_digest(record[key+'_sha256'], key) != files[key]:
            raise ValueError('unbound DAC interface test')
    if (record['top'] != spec['interface']['top'] or record['cells'] != {}
            or not isinstance(record['creator'], str)
            or not re.fullmatch(r'Yosys [0-9][ -~]{1,255}', record['creator'])
            or record['proofs'] != ['SAT proof finished - no model found: SUCCESS!']):
        raise ValueError('expected a single successful Yosys proof of the DAC stub')
    ports = record['ports']
    fields(ports, (*INPUTS, *BUSES, *OUTPUTS, 'ua'), 'DAC ports')
    used = set()
    for name, port in ports.items():
        fields(port, {'direction', 'bits'}, 'DAC port')
        expected = 'output' if name in OUTPUTS else 'inout' if name == 'ua' else 'input'
        bits = port['bits']
        if (port['direction'] != expected or not isinstance(bits, list)
                or len(bits) != (1 if name in INPUTS else 8)):
            raise ValueError('incorrect DAC port width or direction')
        if name in OUTPUTS:
            if bits != ['0']*8:
                raise ValueError('expected grounded DAC outputs')
        else:
            for bit in bits:
                if type(bit) is not int or not 2 <= bit < 2**53 or bit in used:
                    raise ValueError('driven or aliased DAC input or analog pin')
                used.add(bit)
    return {'verilog': 'Pass', 'grounded_bits': 8*len(OUTPUTS), 'creator': record['creator'],
            'interface_sha256': digest(record)}


def audit(digital, measured):
    analog = None
    if measured is not None:
        analog = {'electrical_screen': measured['pvt']['electrical_screen'],
                  'cases': len(measured['bindings']), 'bindings_sha256': digest(measured['bindings']),
                  'source_sha256': measured['source_sha256']}
    return {'digital': digital, 'full_tile': analog}
