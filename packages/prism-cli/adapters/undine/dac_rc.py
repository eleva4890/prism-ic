"""Build the fixed external stimulus for the extracted DAC. Never read a chip deck."""
from . import dac

OBSERVED = [*(f'MID{i}' for i in range(4)), *(f'TAP{i}' for i in range(3)), 'TERM']
DIRECTIONS = {name: 'INPUT' for name in ('clk', 'ena', 'rst_n')}
DIRECTIONS.update(VDPWR='INOUT', VGND='INOUT')
for bus, direction in (('ua', 'INOUT'), ('ui_in', 'INPUT'), ('uio_in', 'INPUT'),
                       ('uio_oe', 'OUTPUT'), ('uio_out', 'OUTPUT'), ('uo_out', 'OUTPUT')):
    DIRECTIONS.update({f'{bus}[{i}]': direction for i in range(8)})


def testbench(width, case=None, *, tile=None):
    _, original = dac.work_inputs(width) if case is None else dac.pvt_inputs(case, width)
    deck = original.decode('ascii')
    # Replace just the DUT. Keep the 500 ohm path, both loads and the selected rail.
    source = '* extracted DAC core\n.include rc.spice\nXD d0 d1 d2 d3 ua0 vdd 0 '
    if tile is not None:
        if {name: pin[0] for name, pin in tile['pins'].items()} != DIRECTIONS:
            raise ValueError('unexpected DAC tile terminal map')
        # Unused inputs and disconnected analog pins are grounded at the bench so
        # capacitor-only pins have a DC reference. Grounded digital outputs stay
        # unloaded so each layout tie carries its own DC path.
        pins = {f'ui_in[{i}]': f'd{i}' for i in range(4)}
        pins.update({'ua[0]': 'ua0', 'VDPWR': 'vdd', 'VGND': '0', 'ena': 'vdd'})
        nodes = [pins.get(name, f'stub{i}' if spec[0] == 'OUTPUT' else '0')
                 for i, (name, spec) in enumerate(sorted(tile['pins'].items()))]
        source = '* extracted DAC tile\n.include rc.spice\nXD '+' '.join(nodes)+' '
    source += ' '.join(OBSERVED)+' '+('dac4' if tile is None else tile['name'])+'\n'
    lines = []
    device = False
    for line in deck.removesuffix('.end\n').splitlines():
        if not line.startswith('+'):
            device = line.startswith(('XM', 'XR'))
        if not device and not line.startswith('*'):
            lines.append(line)
    return source+'\n'.join(lines)+'\n.control\nrun\nwrite out.raw\nquit\n.endc\n.end\n'
