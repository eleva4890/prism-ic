"""Report only mechanically comparable deltas as tightenings or relaxations."""
from .canonical import digest


def classify(before, after):
    def visit(path, a, b, parent=None):
        if digest(a) == digest(b):
            return
        key = path.rsplit('.', 1)[-1]
        if path == 'obligations' and isinstance(a, list) and isinstance(b, list):
            if all(isinstance(o, dict) and isinstance(o.get('id'), str) for o in a+b):
                a, b = ({x['id']: x for x in seq} for seq in (a, b))
        if isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(a.keys() | b.keys()):
                sub = path + '.' + k if path else k
                if k not in a:
                    yield sub, ('relaxed' if k == 'exclusions' and b[k] else 'extended' if key in ('conditions', 'cases', 'requirements', 'obligations')
                                else 'review'), '<absent>', b[k]
                elif k not in b:
                    yield sub, ('relaxed' if key in ('conditions', 'cases', 'requirements', 'obligations',
                                                       'qualification', 'probes') or k in ('mc', 'independent_method') or key == 'domain'
                                else 'review'), a[k], '<removed>'
                else:
                    yield from visit(sub, a[k], b[k], (a, b))
            return
        kind = 'review'
        if key == 'mode' and a == 'mc' and b != 'mc':
            kind = 'relaxed'
        elif key == 'exclusions' and isinstance(a, list) and isinstance(b, list):
            if {digest(x['point']) for x in b} - {digest(x['point']) for x in a}:
                kind = 'relaxed'
        elif '.domain.' in path and isinstance(a, list) and isinstance(b, list):
            kind = 'relaxed' if set(a)-set(b) else 'extended'
        elif '.domain.' in path and key in ('min', 'max') and type(a) is type(b) is int:
            kind = 'relaxed' if (b > a) == (key == 'min') else 'extended'
        elif key in ('owner', 'description', 'summary'):
            kind = 'editorial'
        elif key in ('qualification_cmd', 'independent_cmd', 'oracle_cmd'):
            kind = 'verifier'
        elif key in ('max_violations', 'samples') and type(a) is type(b) is int:
            if (b > a) == (key == 'max_violations'):
                kind = 'relaxed'
            elif key == 'max_violations':
                kind = 'tightened'
        elif key == 'idealizations' and isinstance(a, list) and isinstance(b, list):
            old, new = set(map(digest, a)), set(map(digest, b))
            if old == new:
                return
            kind = 'relaxed' if new-old else 'tightened'
        elif parent and key in ('limit_scaled', 'min_scaled', 'max_scaled') and type(a) is type(b) is int:
            first, second = parent
            axes = ('direction', 'scale', 'unit', 'metric', 'calculation', 'node', 'check', 'window',
                    'stimulus', 'conditions', 'domain', 'mode', 'rounding')
            same = all(digest(first.get(k)) == digest(second.get(k)) for k in axes)
            if same or all(first.get(k) == second.get(k) for k in ('direction', 'scale', 'unit', 'metric')):
                direction = first.get('direction')
                if direction == 'range':
                    direction = 'max' if key == 'max_scaled' else 'min'
                if direction in ('min', 'max'):
                    kind = 'relaxed' if (b > a) == (direction == 'max') else ('tightened' if same else 'review')
        yield path, kind, a, b

    yield from visit('', {'obligations': [], **before}, {'obligations': [], **after})
