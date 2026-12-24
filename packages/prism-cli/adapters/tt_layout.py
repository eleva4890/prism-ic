"""Run only inside the trusted precheck Python environment, on the two staged streams."""
from collections import Counter
import json
import sys


def measure(gds, oas):
    import klayout.db as db

    layouts = [db.Layout(), db.Layout()]
    for layout, path in zip(layouts, (gds, oas)):
        layout.read(path)
        if layout.cells() != 1 or layout.dbu != 0.001:
            raise ValueError('expected a flat DAC tile on a nanometre grid')
    a, b = layouts
    top = a.top_cell()
    box = top.bbox()
    if box.left != 0 or box.bottom != 0:
        raise ValueError('unexpected origin')

    def labels(layout):
        return Counter((str(layout.get_info(i)), shape.text.string, str(shape.text.trans))
                       for i in layout.layer_indexes() for shape in layout.top_cell().shapes(i).each()
                       if shape.is_text())

    def coverage_matches(layer):
        j = b.find_layer(a.get_info(layer))
        return j is not None and (db.Region(top.shapes(layer)) ^ db.Region(b.top_cell().shapes(j))).is_empty()

    texts = labels(a)
    # OASIS compacts coincident polygons. Text multiplicity is still significant.
    return {'top': top.name, 'die_nm': [box.right, box.top], 'dbu_nm': 1, 'layers': a.layers(),
            'labels': sum(texts.values()), 'same_labels': texts == labels(b),
            'same_layout': db.LayoutDiff().compare(a, b, db.LayoutDiff.IgnoreDuplicates),
            'same_coverage': a.layers() == b.layers() and all(coverage_matches(i) for i in a.layer_indexes()),
            'shape_counts': [sum(x.top_cell().shapes(i).size() for i in x.layer_indexes()) for x in layouts],
            'klayout_db': db.__version__}


if __name__ == '__main__':
    print(json.dumps(measure(*sys.argv[1:])))
