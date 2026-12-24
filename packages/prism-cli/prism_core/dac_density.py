"""Exact reference tile checks. A tile cannot demonstrate post-fill chip coverage."""
import re

from .canonical import canonical, fields, hex_digest

DECK_SHA256 = '4e4a63809f597bdf9bbf69901fe0df1e8edaf67ad39d659637db7c953e0289b6'
MIN_CLEAR_PERCENT = {'li1': 40, 'm1': 40, 'm2': 40, 'm3': 40, 'm4': 40, 'm5': 24}


def assess(facts, top, die_nm, stream_sha256):
    """Cross-check the PDK's printed clear fractions against the measured mask unions."""
    fields(facts, {'top', 'die_nm', 'stream_sha256', 'deck_sha256', 'occupied_nm2', 'clear_fraction'}, 'density inputs')
    if (facts['top'] != top or canonical(facts['die_nm']) != canonical(die_nm)
            or facts['stream_sha256'] != hex_digest(stream_sha256, 'mask') or facts['deck_sha256'] != DECK_SHA256
            or len(die_nm) != 2 or any(type(n) is not int or n <= 0 for n in die_nm)):
        raise ValueError('density inputs do not match the tile or rule deck')
    total = die_nm[0]*die_nm[1]
    if total >= 2**53:
        raise ValueError('invalid tile area')
    occupied, fractions = facts['occupied_nm2'], facts['clear_fraction']
    fields(occupied, MIN_CLEAR_PERCENT, 'mask areas')
    fields(fractions, MIN_CLEAR_PERCENT, 'clear fractions')
    layers = {}
    for name, percent in MIN_CLEAR_PERCENT.items():
        area, text = occupied[name], fractions[name]
        if (type(area) is not int or not 0 <= area <= total or not isinstance(text, str)
                or not re.fullmatch(r'0(?:\.[0-9]{1,24})?|1(?:\.0{1,24})?', text)):
            raise ValueError('invalid tile density measurement')
        clear = total-area
        # The logged decimal must identify the same integer nm² unambiguously.
        whole, _, decimals = text.partition('.')
        numerator = int(whole+decimals)
        scale = 10**len(decimals)
        if 2*abs(numerator*total-clear*scale) >= scale:
            raise ValueError(f'{name} density differs from measured polygons')
        required = (total*percent+99)//100
        if clear < required or numerator*100 < percent*scale:
            raise ValueError(f'{name} minimum clear area violated')
        layers[name] = {'occupied_nm2': area, 'clear_nm2': clear, 'required_clear_nm2': required,
                        'remaining_nm2': clear-required}
    return {'tile_nm2': total, 'layers': layers, 'limiting_layer': min(layers, key=lambda k: layers[k]['remaining_nm2']),
            'density': 'Incomplete', 'pending': ['assembled_die', 'post_fill_density']}


def compare(streams, top, die_nm):
    """Both encodings must independently reproduce the same six clear-area margins."""
    fields(streams, {'gds', 'oas'}, 'density streams')
    if (any(not isinstance(s, dict) or not {'clear_area', 'sha256'} <= s.keys() for s in streams.values())
            or streams['gds']['sha256'] == streams['oas']['sha256']):
        raise ValueError('missing or duplicated density stream')
    gds, oas = (assess(streams[k]['clear_area'], top, die_nm, streams[k]['sha256']) for k in ('gds', 'oas'))
    if gds != oas:
        raise ValueError('GDS and OASIS density differ')
    return gds


def match_routing(clear, metal_nm2):
    """The Work area accounting and both unfilled submission streams must use the same metals."""
    expected = {f'met{i}': clear['layers'][f'm{i}']['occupied_nm2'] for i in range(1, 5)}
    if canonical(metal_nm2) != canonical(expected):
        raise ValueError('unexpected metal outside the unfilled DAC routing or different Work area')
