"""Read only the explicitly nominated cells from a verified measurement archive."""
from hashlib import sha256
from prism_core.design_contract import inspection_targets
from .documents import safe_path


def verify_view(archive, plan, manifest):
    """Parse GDSII and a self-contained, flat Xschem bundle, never execute EDA scripts."""
    import re
    from adapters.gds_reader import inspect_gds_top_cells
    view = plan['design_contract']['inspection']
    node = view['node']
    paths = {}
    for kind, name in inspection_targets(view):
        if name not in manifest.get('nodes', {}).get(node, {}).get('files', {}):
            raise ValueError(f'missing inspection file {node}/{name}')
        path = safe_path(archive, f'{node}/{name}')
        meta = manifest['nodes'][node]['files'][name]
        raw = path.read_bytes()
        if path.is_symlink() or meta['relpath'] != f'{node}/{name}' or sha256(raw).hexdigest() != meta['sha256']:
            raise ValueError('inspection identity changed')
        if kind == 'gds':
            info = inspect_gds_top_cells(path)
            if info['status'] != 'VERIFIED' or info['sha256'] != meta['sha256']:
                raise ValueError('invalid GDS or missing hierarchy')
        else:
            paths[name] = raw
    for name, raw in paths.items():
        text = raw.decode('utf-8')
        if (not name.lower().endswith(('.sch', '.sym')) or not text.lstrip().startswith('v {xschem ')
                or not re.search(r'(?m)^[ \t]*[CLNBAPT] ', text)):
            raise ValueError('unsupported or empty schematic/symbol, provide a self-contained Xschem bundle')
        if re.search(r'(?i)tcleval|tclcommand|tclscript|@tcl|\.include\b|\.lib\b|\.control\b', text):
            raise ValueError('active schematic content is not supported')
        for line in text.splitlines():
            if line.lstrip().startswith('C '):
                match = re.match(r'\s*C\s+\{([^{}]+\.sym)\}\s+', line)
                if not match or match.group(1) not in paths:
                    raise ValueError('unresolved schematic symbol')
        if name.endswith('.sym') and re.search(r'\btype\s*=\s*subcircuit\b', text):
            if name[:-4]+'.sch' not in paths:
                raise ValueError('missing subcircuit schematic')
    return paths
