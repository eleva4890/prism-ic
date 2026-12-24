"""Extract observations from the single-top Yosys interface run."""
from prism_core.canonical import fields


def observe(log, netlist, top):
    lines = log.decode('utf-8').splitlines()
    proofs = [line for line in lines if line.startswith('SAT proof finished')]
    fields(netlist, {'creator', 'modules'}, 'Yosys netlist')
    fields(netlist['modules'], {top}, 'Yosys modules')
    module = netlist['modules'][top]
    fields(module, {'attributes', 'ports', 'cells', 'netnames'}, 'Yosys module')
    return {'creator': netlist['creator'], 'top': top, 'ports': module['ports'],
            'cells': module['cells'], 'proofs': proofs}
