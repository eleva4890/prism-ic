"""KLayout batch measurement of the six masks in met_min_ca_density.lydrc."""
from hashlib import sha256
import json
from math import nextafter
from pathlib import Path


def coverage(db, layout, kind):
    cell, = layout.top_cells()
    # KLayout CLI 0.28 reads the exact OASIS integer 1000 as one ULP below
    # 0.001 um. The caller checks the START record before this measurement.
    grid = layout.dbu == 0.001 or (kind == '.oas' and layout.dbu == nextafter(0.001, 0.0))
    if layout.cells() != 1 or not grid:
        raise ValueError('expected one flat tile with 1 nm database units')
    box = cell.bbox()
    boundary = layout.find_layer(235, 4)
    if (boundary is None or box.left or box.bottom or box.empty()
            or not (db.Region(cell.shapes(boundary)) ^ db.Region(box)).is_empty()):
        raise ValueError('missing or incomplete tile footprint')

    # Follow the fixed layer wildcards, including fill and overlapping pin shapes.
    # Areas are exact on this rectilinear grid. Reject fractional-grid ambiguities.
    occupied = {}
    for i, fill in enumerate((56, 36, 41, 34, 51, 59)):
        shapes = db.Region()
        for index in layout.layer_indexes():
            info = layout.get_info(index)
            if ((info.layer == 67+i and info.datatype not in (5, 10, 44))
                    or (info.layer, info.datatype) == (fill, 28)):
                shapes += db.Region(cell.shapes(index))
        shapes.merge()
        if any(not p.is_rectilinear() for p in shapes.each()):
            raise ValueError('non-rectilinear DAC metal')
        occupied[f'm{i}' if i else 'li1'] = shapes.area()
    return {'top': cell.name, 'die_nm': [box.width(), box.height()], 'occupied_nm2': occupied}


if __name__ == '__main__':
    import pya

    path = Path(globals()['mask_path'])
    data = path.read_bytes()
    layout = pya.Layout()
    layout.read(str(path))
    facts = coverage(pya, layout, path.suffix)
    facts['stream_sha256'] = sha256(data).hexdigest()
    Path('coverage.json').write_text(json.dumps(facts))
