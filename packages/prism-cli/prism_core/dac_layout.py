"""Deterministic SKY130A DAC cell, core and pinned site geometry in the installed release."""
import hashlib
import re

from .dac_micro import ROUTES
from .dac_work import WIDTHS

PITCH = 900
ORIGIN = (120000, 157000)


def driver(width):
    if type(width) is not int or width not in WIDTHS:
        raise ValueError('expected a 2 or 4 um output driver')
    return buffer_cell(width, 2, 0)


def buffer_cell(width, stages, extension):
    """A fixed inverter chain. The separate test profile also exercises a longer output route."""
    if (type(width) is not int or width not in (1, *WIDTHS) or type(stages) is not int or stages not in (2, 4)
            or type(extension) is not int or extension not in (0, 8000)):
        raise ValueError('unsupported buffer geometry')
    last = 900 * (stages-1)
    lines = [f'load driver_{width} -silent', 'units internal', 'snap internal', 'drc off']

    def paint(layer, x0, y0, x1, y1, pin=None):
        lines.extend((f'box {x0} {y0} {x1} {y1}', 'paint '+layer))
        if pin:
            name, port = pin
            lines.extend((f'label {name} center li', f'port make {port}'))

    # 5 nm grid. Both p-channel sources share one n-well, with a tap in each stage.
    py = 200*width + 400
    top = py + 400*width
    gap = py-200
    paint('nwell', -430, py-160, last+520, top+150)
    for x in range(0, last+1, 900):
        n = width*200 if x == last else 200
        paint('ndiff', x, 0, x+400, n)
        paint('pdiff', x, py, x+400, py+2*n)
        paint('poly', x+185, -100, x+215, py+2*n+100)
        for left in (30, 270):
            paint('ndc', x+left, 50, x+left+100, n-50)
            paint('pdc', x+left, py+50, x+left+100, py+2*n-50)
        paint('psubdiff', x-310, 0, x-110, n)
        paint('psc', x-275, 50, x-145, n-50)
        paint('nsubdiff', x-310, py, x-110, py+2*n)
        paint('nsc', x-275, py+50, x-145, py+2*n-50)
        paint('li', x-200, 70, x+80, 130)
        paint('li', x-200, py+70, x+80, py+130)
        paint('li', x+50, -200, x+110, 120)
        paint('li', x+50, py+110, x+110, top+230)
        paint('li', x+290, 110, x+350, py+120, ('Y', 2) if x == last else None)
        paint('poly', x+140, gap-60, x+260, gap+60)
        paint('pc', x+160, gap-40, x+240, gap+40, None if x else ('A', 1))
    for x in range(0, last, 900):
        paint('li', x+300, gap-30, x+1100, gap+30)
    if extension:
        paint('li', last+320, gap-30, last+320+extension, gap+30)
    paint('li', 50, -230, last+110, -170, ('VSS', 4))
    paint('li', 50, top+200, last+110, top+260, ('VDD', 3))
    return '\n'.join(lines)+'\nselect top cell\nexpand\ngds write probe.gds\n'


def resistor():
    # Use the PDK generator for the 1.41 x 40 um body and guard ring. Explicit LI
    # labels preserve all three terminals when GDS is loaded into a fresh process.
    return """load unit_r -silent
drc off
box 0 0 0 0
set p [sky130::sky130_fd_pr__res_high_po_1p41_defaults]
dict set p l 40
dict set p doports 0
sky130::sky130_fd_pr__res_high_po_1p41_draw $p
units internal
snap internal
box -10 -4539 10 -4519
label B center li
port make 1
box -20 4361 20 4401
label R1 center li
port make 2
box -20 -4401 20 -4361
label R2 center li
port make 3
select top cell
expand
gds write probe.gds
"""


def geometry(width, route='direct'):
    """Place four buffers below a vertical strip of thirteen high-poly units, on a 5 nm grid."""
    if route not in ROUTES:
        raise ValueError('unknown MSB route')
    # The PDK resistor generator draws at its cell origin. Place instances by origin,
    # flatten, and create only the core's external ports before streaming GDS.
    lines = []
    for cell, body in [('unit_r', resistor()), (f'driver_{width}', driver(width))]:
        for line in body.splitlines():
            if line.startswith(('label ', 'port ', 'gds write')):
                continue
            lines.append(line)
        lines.append('save '+cell)
    lines.extend(['load array -silent', 'units internal', 'snap internal', 'drc off'])
    pitch = PITCH
    gap = 200*width+200
    vdd = -5100
    base = vdd - (600*width+630)
    vss = base-200
    for i in range(13):
        lines.append(f'getcell unit_r child 0 0 parent {pitch*i} 0')
    for i in range(4):
        lines.append(f'getcell driver_{width} child 0 0 parent {3*pitch*i-1220} {base}')
    lines.extend(['select top cell', 'expand', 'flatten dac4', 'load dac4', 'units internal', 'snap internal'])

    def box(x, y, w, h):
        lines.append(f'box {x} {y} {x+w} {y+h}')

    def paint(layer, x, y, w, h):
        box(x, y, w, h)
        lines.append('paint '+layer)

    def pad(layer, x, y, half=40):
        paint(layer, x-half, y-half, 2*half, 2*half)

    def pin(name, layer, x, y, number):
        box(x-15, y-15, 30, 30)
        lines.extend((f'label {name} center {layer}', f'port make {number}'))

    def contact(x, y):
        pad('li', x, y)
        pad('metal1', x, y)
        pad('mcon', x, y, 23)

    def via(x, y):
        pad('metal1', x, y)
        pad('metal2', x, y)
        pad('via1', x, y, 30)

    def vertical(x, y1, y2):
        paint('metal2', x-30, min(y1, y2)-30, 60, abs(y1-y2)+60)

    def tap(x, y, bit):
        rail = 4900+180*bit
        via(x, y)
        vertical(x, y, rail)
        via(x, rail)

    for bit in range(4):
        # Each switched 2R leg has two adjacent units, joined at the lower end.
        x = 3*pitch*bit
        paint('metal1', x-30, -4230, pitch+60, 60)
        via(x, 4200)
        vertical(x, 4200, base+180)
        contact(x, base+180)
        via(x, base+180)
        if bit == 3 and route == 'detour':
            # Isolated stress case. A 0.20 um wide LI return path above the
            # ladder connects the MSB leg to the same output rail.
            sx = x+pitch
            via(sx, 4200)
            vertical(sx, 4200, 5650)
            via(sx, 5650)
            contact(sx, 5650)
            paint('li', -20, 5630, sx+40, 40)
            paint('li', -20, 5630, 40, 140)
            paint('li', -20, 5730, sx+290, 40)
            paint('li', sx+230, 5420, 40, 350)
            contact(sx+250, 5440)
        else:
            tap(x+pitch, 4200, bit)
        if bit < 3:
            tap(x+2*pitch-60, -4200, bit)
            tap(x+2*pitch+60, 4200, bit+1)
        contact(x-1020, base+gap)
        via(x-1020, base+gap)
        vertical(x-1020, base+gap, vss-220)
        pin('D'+str(bit), 'metal2', x-1020, vss-210, bit+1)
        for supply in (vss, vdd):
            contact(x-730, supply)

    # Termination: tap0 -> R -> R -> VSS. Bring every guard to the common ground.
    tap(11*pitch, 4200, 0)
    paint('metal1', 11*pitch-30, -4230, pitch+60, 60)
    via(12*pitch, 4200)
    vertical(12*pitch, 4200, vss)
    via(12*pitch, vss)
    paint('li', -40, -4559, 12*pitch+80, 60)
    contact(12*pitch, -4529)
    via(12*pitch, -4529)
    paint('metal1', -860, vss-40, 12*pitch+900, 80)
    paint('metal1', -860, vdd-40, 9*pitch+900, 80)
    pin('VSS', 'metal1', 500, vss, 7)
    pin('VDD', 'metal1', 500, vdd, 6)
    for bit in range(4):
        first = pitch if bit == 0 else (3*bit-1)*pitch+60
        last = [11*pitch, 5*pitch-60, 8*pitch-60, 12*pitch][bit]
        paint('metal1', first-30, 4870+180*bit, last-first+60, 60)
    pin('UA0', 'metal1', 12*pitch-40, 5440, 5)
    return '\n'.join(lines)+'\nselect top cell\nexpand\ngds write probe.gds\n'


def tile_pins(data, spec):
    """Only data with the signed profile's exact digest can supply port coordinates."""
    if hashlib.sha256(data).hexdigest() != spec['def_sha256']:
        raise ValueError('unexpected DAC template DEF')
    text = data.decode('ascii')
    if ('UNITS DISTANCE MICRONS 1000 ;' not in text or 'PINS 51 ;' not in text
            or 'DIEAREA ( 0 0 ) ( 161000 225760 ) ;' not in text or spec['die_nm'] != [161000, 225760]):
        raise ValueError('unexpected DAC site')
    pins = {}
    pattern = (r'- (\S+) \+ NET \1 \+ DIRECTION (INOUT|INPUT|OUTPUT) \+ USE SIGNAL\s+\+ PORT\s+'
               r'\+ LAYER met4 \( (-?\d+) (-?\d+) \) \( (\d+) (\d+) \)\s+'
               r'\+ PLACED \( (\d+) (\d+) \) N ;')
    for name, direction, *numbers in re.findall(pattern, text):
        left, b, r, t, x, y = map(int, numbers)
        pins[name] = [direction, 'SIGNAL', [x+left, y+b, x+r, y+t]]
    if len(pins) != 51:
        raise ValueError('missing DAC signal terminals')
    for name, use, x in [('VGND', 'GROUND', 24000), ('VDPWR', 'POWER', 27000)]:
        pins[name] = ['INOUT', use, [x-1000, 5000, x+1000, 220760]]
    return pins


def lef(top_name, pins, die):
    def um(nm):
        return f'{nm//1000}.{nm%1000:03}'

    lines = ['VERSION 5.8 ;', 'BUSBITCHARS "[]" ;', 'DIVIDERCHAR "/" ;', f'MACRO {top_name}',
             '  CLASS BLOCK ;', '  ORIGIN 0 0 ;', f'  SIZE {um(die[0])} BY {um(die[1])} ;']
    for name, (direction, use, rect) in sorted(pins.items()):
        lines.extend([f'  PIN {name}', f'    DIRECTION {direction} ;', f'    USE {use} ;',
                      '    PORT', '      LAYER met4 ;', '      RECT '+' '.join(map(um, rect))+' ;',
                      '    END', f'  END {name}'])
    lines += [f'END {top_name}', 'END LIBRARY']
    return ('\n'.join(lines)+'\n').encode('ascii')


def interconnect(pins, anchors):
    """Dimensions in nm. Horizontal M3 buses cross vertical M4 on different layers."""
    shapes = []

    def box(layer, left, b, r, t, datatype=20):
        if left >= r or b >= t or any(x % 5 for x in (left, b, r, t)):
            raise ValueError('invalid route or grid')
        shapes.append([layer, datatype, left, b, r, t])

    def via(layer, x, y):
        a = 75 if layer == 68 else 100
        box(layer, x-a, y-a, x+a, y+a, 44)
        for metal in (layer, layer+1):
            box(metal, x-200, y-200, x+200, y+200)

    def center(name):
        left, _, r, _ = pins[name][2]
        return (left+r)//2

    for bit in range(4):
        x, y = anchors['D'+str(bit)]
        tx = center(f'ui_in[{bit}]')
        track = 204000+2000*bit
        box(69, x-150, y-100, x+150, track)
        via(69, x, track)
        box(70, x, track-200, tx, track+200)
        via(70, tx, track)
        box(71, tx-150, track, tx+150, 225260)
    for src, dst in [('VSS', 'VGND'), ('VDD', 'VDPWR'), ('UA0', 'ua[0]')]:
        x, y = anchors[src]
        tx = center(dst)
        via(68, x, y)
        via(69, x, y)
        box(70, min(tx, x), y-300, max(tx, x), y+300)
        via(70, tx, y)
        if src == 'UA0':
            box(71, tx-300, 500, tx+300, y)
    zero = [center(name) for name, pin in pins.items() if pin[0] == 'OUTPUT']
    gnd = center('VGND')
    box(70, gnd, 218700, max(zero), 219300)
    via(70, gnd, 219000)
    for x in zero:
        box(71, x-150, 219000, x+150, 225260)
        via(70, x, 219000)
    return shapes


def anchors(width):
    if type(width) is not int or width not in WIDTHS:
        raise ValueError('invalid DAC driver')
    vss = -5100-(600*width+630)-200
    x, y = ORIGIN
    ports = {f'D{i}': [x-5*(3*PITCH*i-1020), y-5*(vss-210)] for i in range(4)}
    return {**ports, 'VSS': [x-2500, y-5*vss], 'VDD': [x-2500, y+25500], 'UA0': [x-53800, y-27200]}


def placement(width, data, spec, floor):
    pins = tile_pins(data, spec)
    ports = anchors(width)
    return {'name': spec['interface']['top'], 'die': spec['die_nm'], 'pins': pins, 'origin': list(ORIGIN),
            'floor': floor['regions_um']['W_dac'], 'anchors': ports, 'routes': interconnect(pins, ports),
            'def_sha256': spec['def_sha256']}
