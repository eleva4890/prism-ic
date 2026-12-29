"""Disposable coupled-resonator AC example. Uses ngspice only, never a chip project or a PDK."""
import json
from math import pi
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory


def secondary_volts(freq_hz, cap_ff, resistance_ohm, coupling, duplicate_edge):
    """Solve (I + s Z C) V = Z Iexc independently of the SPICE netlist."""
    s = 2j * pi * freq_hz
    za = (2 + resistance_ohm) + s * 3e-9
    zb = 2 + s * 3e-9
    zm = s * (coupling * 3e-9)
    ca = 1.4e-12 + (cap_ff + (80 if duplicate_edge else 0)) * 1e-15
    cb = 1.5e-12
    determinant = (1 + s * za * ca) * (1 + s * zb * cb) - s**2 * zm**2 * ca * cb
    return abs(1e-6 * zm / determinant)


def characterize(cap_ff, resistance_ohm, coupling, duplicate_edge=False):
    # Magnetic coupling splits the resonance. AC voltage is sampled on the secondary.
    # Split the series loss between the coil and interconnect to avoid an ideal short.
    with TemporaryDirectory(prefix="prism-coupled-") as temp:
        root = Path(temp)
        deck = f"""Two coupled tanks, small-signal AC
Iexc 0 a AC 1u
Ra a aa {2 + resistance_ohm}
La aa 0 3n
Ca a 0 1.4p
Cp a 0 {cap_ff + (80 if duplicate_edge else 0)}f
Rb b bb 2
Lb bb 0 3n
Cb b 0 1.5p
Kpair La Lb {coupling}
.control
set wr_singlescale
ac lin 12001 1.6G 3.4G
wrdata sweep.txt vm(b)
quit
.endc
.end
"""
        (root / 'tanks.cir').write_text(deck)
        run(['ngspice', '-n', '-b', 'tanks.cir'], cwd=root, check=True, capture_output=True)
        trace = [tuple(map(float, line.split())) for line in (root / 'sweep.txt').read_text().splitlines()]
        peaks = [round(x[0] / 1e6, 3) for prev, x, nxt in zip(trace, trace[1:], trace[2:])
                 if prev[1] < x[1] > nxt[1]]
        if len(trace) != 12001 or len(peaks) != 2:
            raise ValueError('expected both resonance peaks in the sweep')
        calculated = [secondary_volts(f, cap_ff, resistance_ohm, coupling, duplicate_edge) for f, _ in trace]
        deviation = max(abs(value / ref - 1) for (_, value), ref in zip(trace, calculated))
        # The text export has nine significant digits. This check concerns
        # numerical agreement only. Both methods share the lumped model.
        if not deviation < 1e-6:
            raise ValueError(f'coupled circuit differs from impedance solution: {deviation}')
        return dict(cap_ff=cap_ff, extra_series_ohm=resistance_ohm, coupling=coupling,
                    points=len(trace), max_relative_difference=deviation,
                    duplicate_edge=duplicate_edge, peaks_MHz=peaks)


def reverify():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'packages/prism-cli'))
    from prism_core.assumptions import ASSUMPTIONS_SCHEMA, evaluate_assumptions_against_measurements
    doc = dict(schema=ASSUMPTIONS_SCHEMA, epoch=1, assumptions=[
        dict(id='PEX_CAP', work='W_tank', parameter='cap', assumed_value=73900, bound='max', unit='aF',
             rationale='pre-layout wire estimate', verified_by_node='I_rf', verified_metric='wire_aF')])
    actual = characterize(161, 1.49, .23)
    result = evaluate_assumptions_against_measurements(
        doc, work_results={}, integration_results={'I_rf': {'measurement': {'metrics': {
            'wire_aF': round(actual['cap_ff'] * 1000)}}}})
    if result['ok'] or result['stale_works'] != ['W_tank']:
        raise ValueError('parasitic excursion failed to invalidate the tank')
    repeat = characterize(actual['cap_ff'], actual['extra_series_ohm'], actual['coupling'])
    if repeat['peaks_MHz'] != actual['peaks_MHz']:
        raise ValueError('unexpected repeat measurement')
    return dict(stale=result['stale_works'], remeasured=repeat, assumption_satisfied=result['ok'])


if __name__ == '__main__':
    print(json.dumps([characterize(73.9, 0, .23), characterize(161, 1.49, .23),
                      characterize(161, 1.49, .23, True), characterize(161, 1.49, .16), reverify()], indent=2))
