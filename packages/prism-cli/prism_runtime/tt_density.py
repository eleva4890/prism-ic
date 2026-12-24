"""Recompute the SKY130A clear-area check on private copies of a reference mask."""
from hashlib import sha256
import re
import subprocess
from xml.etree import ElementTree

from adapters import sky130_density
from prism_core.dac_density import DECK_SHA256
from .documents import load_json, read_file, safe_path

DECK = 'libs.tech/klayout/drc/met_min_ca_density.lydrc'


def clear_fractions(log, xml, top):
    try:
        report = ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise ValueError('malformed density report') from exc
    items = report.findall('items')
    if (report.tag != 'report-database' or [e.text for e in report.findall('top-cell')] != [top]
            or [e.text for e in report.findall('description')] != ['Density Checks']
            or len(items) != 1 or len(items[0]) or report.findall('.//item')):
        raise ValueError('missing or failed PDK clear-area check')
    values = {}
    for line in log.splitlines():
        if '_ca_density is' in line:
            match = re.fullmatch(r'(li1|m[1-5])_ca_density is (\S+)', line)
            if not match or match[1] in values:
                raise ValueError('ambiguous PDK clear-area measurement')
            values[match[1]] = match[2]
    return values


def measure(folder, pdk, env, top, kind, mask):
    if kind not in ('gds', 'oas'):
        raise ValueError('expected GDS or OASIS')
    deck = read_file(safe_path(pdk, DECK))
    pin = sha256(deck).hexdigest()
    if pin != DECK_SHA256:
        raise ValueError('unexpected SKY130A density deck')
    # strm2oas writes START, version 1.0, positive integer unit 1000 DBU/um.
    # Only this deterministic converter output is supported for the reference tile.
    header = b'%SEMI-OASIS\r\n\x01\x031.0\x00\xe8\x07' if kind == 'oas' else b'\x00\x06\x00\x02'
    if not mask.startswith(header):
        raise ValueError('wrong layout format or OASIS unit')
    folder.mkdir()
    source = folder/f'mask.{kind}'
    script = folder/'clear.lydrc'
    source.write_bytes(mask)
    script.write_bytes(deck)

    def run(path, *args):
        result = subprocess.run(['klayout', '-b', '-r', path, *args], cwd=folder,
                                env={**env, 'QT_QPA_PLATFORM': 'offscreen'}, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=120)
        log = result.stdout+'\n'+result.stderr
        if (result.returncode or re.search(r'(?im)^\s*(?:error|fatal)\b', log)
                or read_file(source) != mask or read_file(script) != deck):
            raise ValueError('failed KLayout density run or changed input')
        return log

    run(sky130_density.__file__, '-rd', 'mask_path='+source.name)
    facts = load_json(safe_path(folder, 'coverage.json'))
    log = run(script.name, '-rd', 'input='+source.name, '-rd', 'top_cell='+top, '-rd', 'report=density.xml')
    fractions = clear_fractions(log, read_file(safe_path(folder, 'density.xml')), top)
    return {**facts, 'clear_fraction': fractions, 'deck_sha256': pin}
