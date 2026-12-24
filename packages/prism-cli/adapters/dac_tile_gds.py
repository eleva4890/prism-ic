"""KLayout batch script. Read core labels before moving, then re-extract nets from final metal."""
from hashlib import sha256
import json
from pathlib import Path

import pya


def single(layout, name):
    cell, = layout.top_cells()
    if layout.dbu != 0.001 or layout.cells() != 1 or cell.name != name:
        raise ValueError('expected a flat 1 nm layout')
    return cell


def stream(plan):
    layout = pya.Layout()
    layout.read('core.gds')
    cell = single(layout, 'dac4')
    cell.transform(pya.Trans(pya.Trans.R180, *plan['origin']))
    observed = {}
    for layer in (68, 69):
        labels = cell.shapes(layout.layer(layer, 5))
        for shape in labels.each():
            text = shape.text
            if text.string in observed or layer != (69 if text.string.startswith('D') else 68):
                raise ValueError('unexpected DAC port or layer')
            observed[text.string] = [text.x, text.y]
        labels.clear()
        cell.shapes(layout.layer(layer, 16)).clear()
    if observed != plan['anchors']:
        raise ValueError('core pins moved')
    cell.name = plan['name']
    for layer, datatype, *rect in plan['routes']:
        cell.shapes(layout.layer(layer, datatype)).insert(pya.Box(*rect))
    for pin, (_, _, rect) in plan['pins'].items():
        box = pya.Box(*rect)
        for datatype in (16, 20):
            cell.shapes(layout.layer(71, datatype)).insert(box)
        cell.shapes(layout.layer(71, 5)).insert(pya.Text(pin, pya.Trans(box.center())))
    cell.shapes(layout.layer(235, 4)).insert(pya.Box(0, 0, *plan['die']))
    options = pya.SaveLayoutOptions()
    options.gds2_write_timestamps = False
    layout.write('probe.gds', options)


def inspect(plan):
    layout = pya.Layout()
    layout.read('probe.gds')
    cell = single(layout, plan['name'])

    def region(layer, datatype):
        return pya.Region(cell.begin_shapes_rec(layout.layer(layer, datatype)))

    die = pya.Box(0, 0, *plan['die'])
    if (cell.bbox() != die or not (region(235, 4) ^ pya.Region(die)).is_empty()
            or any(layout.get_info(i).layer == 72 and not cell.shapes(i).is_empty() for i in layout.layer_indices())):
        raise ValueError('invalid die boundary or forbidden metal')
    pins = plan['pins']
    expected = pya.Region()
    for _, _, rect in pins.values():
        expected.insert(pya.Box(*rect))
    if not (expected ^ region(71, 16)).is_empty() or not (expected - region(71, 20)).is_empty():
        raise ValueError('GDS pin markers or metal differ from DEF')
    labels = sorted((s.text.string, s.text.x, s.text.y) for s in cell.shapes(layout.layer(71, 5)).each())
    centers = {k: pya.Box(*v[2]).center() for k, v in pins.items()}
    if labels != sorted((k, p.x, p.y) for k, p in centers.items()):
        raise ValueError('wrong tile port label or position')

    # Derive components from drawn M1..4 and contact cuts, independently of route commands.
    metal = {i: list(region(i, 20).each_merged()) for i in range(68, 72)}
    parent = {(i, k): (i, k) for i, polys in metal.items() for k in range(len(polys))}

    def root(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    def at(layer, point):
        hit, = [j for j, poly in enumerate(metal[layer]) if poly.inside(point)]
        return root((layer, hit))

    for layer in range(68, 71):
        for cut in region(layer, 44).each():
            point = cut.bbox().center()
            parent[at(layer, point)] = at(layer+1, point)
    groups: dict[tuple[int, int], set[str]] = {}
    for name, point in centers.items():
        groups.setdefault(at(71, point), set()).add(name)
    for name, xy in plan['anchors'].items():
        groups.setdefault(at(69 if name.startswith('D') else 68, pya.Point(*xy)), set()).add(name)
    expected_groups = [{f'D{i}', f'ui_in[{i}]'} for i in range(4)]
    expected_groups.extend([{'VSS', 'VGND'} | {f'{bus}[{i}]' for bus in ('uio_oe', 'uio_out', 'uo_out')
                                               for i in range(8)}, {'VDD', 'VDPWR'}, {'UA0', 'ua[0]'}])
    used = set.union(*expected_groups)
    expected_groups.extend([{k} for k in pins if k not in used])
    if sorted(sorted(g) for g in groups.values()) != sorted(sorted(g) for g in expected_groups):
        raise ValueError('unconnected or shorted tile ports')
    for n in range(1, 8):
        rect = pya.Region(pya.Box(*pins[f'ua[{n}]'][2]))
        if not ((rect.sized(10) - rect) & region(71, 20)).is_empty() or not (rect & region(70, 44)).is_empty():
            raise ValueError('unexpected metal or via on unused analog port')
    # Measure the actual core reservation once. Only count routing outside that box
    # once across all metal layers. Keep top-level overhead outside the Work separate.
    original = pya.Layout()
    original.read('core.gds')
    core = single(original, 'dac4').bbox().transformed(pya.Trans(pya.Trans.R180, *plan['origin']))
    x, y, w, h = [n*1000 for n in plan['floor']]
    work = pya.Region(pya.Box(x, y, x+w, y+h))
    if not (pya.Region(core) - work).is_empty():
        raise ValueError('core outside W_dac floorplan')
    used = pya.Region(core)
    coverage = {}
    for layer in range(68, 72):
        shapes = region(layer, 20)
        coverage[f'met{layer-67}'] = shapes.merged().area()
        used += shapes
    used.merge()
    areas = {'core_nm2': core.width()*core.height(), 'work_nm2': (used & work).area(), 'overhead_nm2': (used - work).area(),
             'union_nm2': used.area(), 'metal_nm2': coverage}
    return {'areas': areas, 'gds_sha256': sha256(Path('probe.gds').read_bytes()).hexdigest(), 'pins': len(centers),
            'grounded_outputs': 24, 'boundary_nm': [die.width(), die.height()], 'metal_connectivity': 'matched'}


if __name__ == '__main__':
    config = json.loads(Path('plan.json').read_bytes())
    stream(config)
    Path('readback.json').write_text(json.dumps(inspect(config)))
