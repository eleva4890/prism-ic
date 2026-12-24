"""Conservative same-GDS comparisons for the DAC diagnostic. No gate authority."""
from collections import Counter
import hashlib
import re

from .canonical import digest, fields
from .dac import electrical

EXTRACTIONS = range(2, 9)


def flat_gds_content(data: bytes) -> str:
    """Fingerprint a checked, flat Magic stream, masking only the two date payloads."""
    # HEADER, BGNLIB, LIBNAME, UNITS, BGNSTR, STRNAME. Never search for byte
    # patterns inside the body or write the masked copy back to a GDS file.
    view = bytearray(data)
    offset = 0
    for tag, size in ((0x0002, 6), (0x0102, 28), (0x0206, None), (0x0305, 20), (0x0502, 28), (0x0606, None)):
        if offset+4 > len(data):
            raise ValueError('truncated flat GDS header')
        length = int.from_bytes(data[offset:offset+2], 'big')
        actual = int.from_bytes(data[offset+2:offset+4], 'big')
        if (tag != actual or (size is not None and length != size)
                or length < 6 or length % 2 or offset+length > len(data)):
            raise ValueError('unexpected flat GDS header')
        if tag in (0x0102, 0x0502):
            view[offset+4:offset+length] = bytes(24)
        offset += length
    return hashlib.sha256(view).hexdigest()


def rc_cards(text, ports, *, cell='dac4'):
    """The flat Magic dialect used for both connectivity and replay checks."""
    lines = [line.split() for line in text.splitlines() if line.strip() and not line.startswith('*')]
    if not lines or lines[0] != ['.subckt', cell, *ports] or lines[-1] != ['.ends']:
        raise ValueError('unexpected RC terminal list')
    seen = set()
    cards = lines[1:-1]
    for row in cards:
        name = row[0]
        if not re.fullmatch('[XRC][0-9]+', name) or name in seen:
            raise ValueError('unknown or duplicate RC card')
        seen.add(name)
        if name.startswith('X'):
            if len(row) < 5:
                raise ValueError('malformed device card')
            continue
        if len(row) != 4:
            raise ValueError('malformed RC card')
        _, a, b, number = row
        # Pinned Magic emits ohms and femtofarads, but writes a rounded zero as bare "0".
        unit = 'f' if name.startswith('C') and number != '0' else ''
        if not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?'+unit, number):
            raise ValueError('invalid extracted parasitic units')
        if a == b:
            raise ValueError('invalid extracted parasitic')
    if {name[0] for name in seen} != {'X', 'R', 'C'}:
        raise ValueError('missing RC card class')
    return cards


def _signature(data, ports, cell):
    # Compare only after full extraction and LVS. Never feed sorted cards to the simulator.
    # Internal node names, X terminal order, literal values, units and multiplicities all matter.
    cards = []
    values: Counter[tuple[str, str]] = Counter()
    text = data.decode('ascii')
    if cell != 'dac4':
        text = text.replace('\n+ ', ' ')
    for name, *args in rc_cards(text, ports, cell=cell):
        kind = name[0]
        if kind in 'RC':
            args[:2] = sorted(args[:2])
            values[kind, args[2]] += 1
        cards.append([kind, *args])
    return digest([ports, sorted(cards)]), values


def _observation(build, first, record):
    fields(record, {'samples', 'meas_uv', 'path_abs_peak_na', 'supply_abs_peak_na'}, 'DAC metrics')
    facts = electrical(build, record)
    pairs = list(zip(first['samples'], record['samples'], strict=True))
    return {'sha256': digest(record), 'blockers': facts['blockers'],
            'max_abs_out_uv_delta': max(abs(a['out_uv']-b['out_uv']) for a, b in pairs),
            'max_abs_idd_na_delta': max(abs(a['idd_na']-b['idd_na']) for a, b in pairs),
            'max_abs_meas_uv_delta': max(abs(a-b) for a, b in zip(first['meas_uv'], record['meas_uv'], strict=True)),
            'path_peak_na_delta': record['path_abs_peak_na']-first['path_abs_peak_na'],
            'supply_peak_na_delta': record['supply_abs_peak_na']-first['supply_abs_peak_na']}


def compare_networks(ports, decks, *, cell):
    """Each original must come from a fresh connectivity-checked extraction of the same mask."""
    if len(decks) not in EXTRACTIONS:
        raise ValueError('invalid DAC extraction count')
    runs: list[dict] = []
    reference: Counter[tuple[str, str]] = Counter()
    for deck in decks:
        signature, values = _signature(deck, ports, cell)
        if not runs:
            reference = values
        added, removed = values-reference, reference-values
        runs.append({'rc_sha256': hashlib.sha256(deck).hexdigest(), 'cards_sha256': signature,
                     'values_added': dict(Counter(k for k, _ in added.elements())),
                     'values_removed': dict(Counter(k for k, _ in removed.elements()))})
    baseline = runs[0]
    matches = {'rc_bytes': all(r['rc_sha256'] == baseline['rc_sha256'] for r in runs),
               'rc_cards': all(r['cards_sha256'] == baseline['cards_sha256'] for r in runs)}
    return {'consistent': all(matches.values()), 'matches': matches, 'extractions': runs}


def compare_replay(build, ports, extractions, frozen, *, original_gds, rebuilt_gds):
    """Compare observations on a byte-for-byte replay separately from fresh extractions."""
    if len(extractions) not in EXTRACTIONS:
        raise ValueError('invalid DAC extraction count')
    data, first = extractions[0]
    if frozen[0] != data:
        raise ValueError('changed frozen RC deck')
    network = compare_networks(ports, [deck for deck, _ in extractions], cell='dac4')
    runs = network['extractions']
    for row, (_, record) in zip(runs, extractions, strict=True):
        row['observation'] = _observation(build, first, record)
    replay = _observation(build, first, frozen[1])
    baseline = runs[0]
    content, rebuilt = flat_gds_content(original_gds), flat_gds_content(rebuilt_gds)
    checks = {'gds_records': content == rebuilt,
              **network['matches'],
              'reextracted_observations': all(r['observation'] == baseline['observation'] for r in runs),
              'frozen_observations': replay == baseline['observation']}
    return {'consistent': all(checks.values()), 'matches': checks, 'extractions': runs, 'frozen_replay': replay,
            'regeneration': {'byte_identical': original_gds == rebuilt_gds, 'content_sha256': content,
                             'rebuilt_sha256': hashlib.sha256(rebuilt_gds).hexdigest(), 'rebuilt_content_sha256': rebuilt}}
