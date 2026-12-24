"""SKY130A full-tile rule checks on the mask used for connectivity extraction."""
import hashlib
import re

from .canonical import canonical, digest, fields, hex_digest
from .dac_lvs import PDK, TOP, verify_flat
from .dac_submission import ACTION_PDK
from .dac_test import OUTPUTS
from .dac_work import WIDTHS

CHECKS = ('DRC', 'antenna')
MAGIC = '8.3.678'
DECK = {PDK: '1.0.530-0-g8afc834', ACTION_PDK: '1.0.547-2-g0536d02'}
TIES = {f'{name}[{i}]' for name in OUTPUTS for i in range(8)}


def _messages(stdout, stderr, feedback, pdk):
    if not isinstance(pdk, str) or pdk not in DECK:
        raise ValueError('unsupported Magic deck')
    lines = stdout.splitlines()
    if ([s for s in lines if s.startswith('DRC=')] != ['DRC=']
            or lines.count('No errors found.') != 1 or lines.count('DRC style is now "drc(full)"') != 1):
        raise ValueError('full DRC violations or missing result')
    if type(feedback) is not bytes or feedback or [s for s in lines if s.startswith('ANTENNA=')] != ['ANTENNA=0']:
        raise ValueError('antenna violations or missing antenna feedback count')
    # Match all output after the PDK startup, including the actual cell selected,
    # both check completions and the extraction between them. Magic can exit 0 on failure.
    expected = [f'Using technology "sky130A", version {DECK[pdk]}', 'TECH=sky130A',
                "Warning: Calma reading is not undoable!  I hope that's OK.",
                'Library written using GDS-II Release 6.0', 'Library name: LIB',
                f'Reading "{TOP}".', 'TOP='+TOP, 'DRC style is now "drc(full)"',
                'Loading DRC CIF style.', 'No errors found.', 'DRC=',
                f'Extracting {TOP} into {TOP}.ext:', 'Processing '+TOP, 'exttospice finished.',
                'Reading extract file.', 'Building flattened netlist.', 'Running antenna checks.',
                'antennacheck finished.', 'ANTENNA=0']
    start = lines[:-len(expected)]
    versions = re.findall(r'^Magic ([0-9]+\.[0-9]+) revision ([0-9]+) - Compiled on .+$', stdout, re.M)
    if (len(versions) != 1 or '.'.join(versions[0]) != MAGIC or lines[-len(expected):] != expected
            or any(re.search(r'error|fail|warning|not found|unknown|^Using technology|^TECH=|^TOP=', s, re.I)
                   and not re.fullmatch(r'WARNING: RLIMIT_NOFILE is above 1024 and Tcl_Version<9 this may cause '
                                        r'runtime issues \[rlim_cur=[0-9]+\]', s) for s in start)):
        raise ValueError('unexpected Magic version, technology, diagnostics or incomplete mask checks')
    # Extraction and antenna readback each enumerate the same 25 names on the ground net.
    aliases = TIES | {'VGND'}
    warnings = stderr.splitlines()
    groups = [set(warnings[:len(TIES)]), set(warnings[len(TIES):])]
    if len(warnings) != 2*len(TIES) or groups[0] != groups[1] or not any(
            groups[0] == {f'Warning:  Ports "{anchor}" and "{p}" are electrically shorted.'
                          for p in aliases - {anchor}} for anchor in aliases):
        raise ValueError('missing ground ties or unexpected short in Magic diagnostics')


def _facts(width, pdk, gds, extraction):
    return {'top': TOP, 'magic': MAGIC, 'pdk': pdk, 'technology': DECK[pdk],
            'driver_n_um': width, 'gds_sha256': gds, 'extract_sha256': extraction,
            'drc_style': 'drc(full)', 'drc_errors': 0, 'antenna_errors': 0,
            'grounded_outputs': len(TIES), 'devices': 29, 'active_nets': 23, 'terminals': 29}


def observe(stdout, stderr, feedback, pdk, gds_sha256, extraction):
    """Determine the width from actual devices. An empty layout cannot pass on a zero count."""
    _messages(stdout, stderr, feedback, pdk)
    text = extraction.decode('ascii')
    matches = []
    for width in WIDTHS:
        try:
            stats = verify_flat(text, TOP, width, 'magic')
        except ValueError:
            continue
        if (stats['devices'], stats['active_nets'], stats['terminals']) == (29, 23, 29):
            matches.append(width)
    if len(matches) != 1:
        raise ValueError('missing or ambiguous full-tile DAC extraction')
    return _facts(matches[0], pdk, hex_digest(gds_sha256, 'tile GDS'), hashlib.sha256(extraction).hexdigest())


def bind(facts, gds_sha256, pdk, *, lvs=None, candidate=None):
    """Only a verified producer may supply facts. Bind them to the final mask and LVS view."""
    if not isinstance(pdk, str) or pdk not in DECK or not isinstance(facts, dict):
        raise ValueError('missing physical measurement or unsupported PDK')
    width = facts.get('driver_n_um')
    extraction = hex_digest(facts.get('extract_sha256'), 'Magic extraction')
    expected = _facts(width, pdk, hex_digest(gds_sha256, 'tile GDS'), extraction)
    fields(facts, expected, 'physical measurement')
    if type(width) is not int or width not in WIDTHS or canonical(facts) != canonical(expected):
        raise ValueError('different mask, deck or failed physical measurement')
    if lvs is not None and any(facts[k] != lvs[k] for k in ('gds_sha256', 'driver_n_um', 'extract_sha256')):
        raise ValueError('fresh Magic extraction differs from independent LVS')
    if candidate is not None:
        design = {'schema': 'prism.dac-design/v1', 'work': 'W_dac', 'driver_n_um': width}
        if digest(design) != candidate['design_sha256']:
            raise ValueError('physical measurement from a different DAC design')
    return facts


def evidence(name, facts):
    if name not in CHECKS:
        raise ValueError('unexpected physical check')
    return digest({'check': name, 'mask': facts})
