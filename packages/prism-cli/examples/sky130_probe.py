"""Offline SKY130A toolchain self-test on a single NMOS. No chip inputs or signoff."""
import json
import re
import sys

from adapters.undine import dac
from adapters.undine.sky130 import environment, extract_cell, run_tool

REFERENCE = """* independent single-device reference
.subckt probe D G S B
X1 D G S B sky130_fd_pr__nfet_01v8 W=2 L=0.15 nf=1 mult=1
.ends probe
.end
"""


def geometry(case):
    # Magic SKY130A internal grid = 5 nm. Each mutation changes the GDS before extraction.
    h = 300 if case == 'width' else 400
    drain, gate = ('G', 'D') if case == 'pins' else ('D', 'G')
    contact = 'li' if case == 'open' else 'ndc'
    return f"""load probe -silent
units internal
snap internal
drc off
box 0 0 400 {h}
paint ndiff
box 185 -100 215 500
paint poly
box 30 50 130 {h-50}
paint ndc
label S center li
port make 3
box 270 50 370 {h-50}
paint {contact}
label {drain} center li
port make 1
box 190 420 210 465
label {gate} center poly
port make 2
box -310 0 -110 400
paint psubdiff
box -275 50 -145 350
paint psc
label B center li
port make 4
select top cell
expand
gds write probe.gds
"""


def run_case(folder, pdk, env, case):
    fingerprint = extract_cell(folder, pdk, env, 'probe', geometry(case), REFERENCE, case)
    result = {'case': case, 'gds_sha256': fingerprint, 'drc_errors': 0,
              'lvs': {'nominal': 'matched', 'width': 'property_error'}.get(case, 'pin_mismatch')}
    if case != 'nominal':
        return result

    pex = (folder/'pex.spice').read_text()
    circuit = (folder/'extract.spice').read_text()
    caps = re.findall(r'^C\d+ .*$', pex, re.M)
    if (len(caps) != 5 or re.sub(r'^C\d+ .*\n', '', pex, flags=re.M) != circuit
            or '.subckt probe D G S B\n' not in circuit):
        raise ValueError('unexpected extracted device, terminals or parasitic capacitors')
    (folder/'test.cir').write_text(f"""* TT, 27 C, extracted NMOS with a resistive load
.lib "{pdk/dac.LIB}" tt
.include pex.spice
.temp 27
Vs vdd 0 1.8
R vdd out 10k
C out 0 10f
Vg gate 0 PULSE(0 1.8 1n 100p 100p 2n 5n)
Xt out gate 0 0 probe
.tran 10p 5n
.meas tran high_v find v(out) at=0.8n
.meas tran low_v find v(out) at=2n
.end
""")
    log = run_tool(folder, env, ['ngspice', '-n', '-b', 'test.cir'])
    high, low = [float(v) for v in re.findall(r'^(?:high|low)_v\s*=\s*(\S+)', log, re.M)]
    if not (1.7 < high <= 1.81 and 0 <= low < 0.1) or re.search(r'(?im)^\s*(error|fatal|warning)', log):
        raise ValueError('unexpected extracted transient')
    return {**result, 'capacitors': len(caps), 'high_uv': round(high*1e6), 'low_uv': round(low*1e6)}


def probe():
    with environment() as (root, pdk, env, lock):
        rows: list[dict] = []
        for case in ('nominal', 'width', 'open', 'pins'):
            folder = root/case
            folder.mkdir()
            rows.append(run_case(folder, pdk, env, case))
        return {'status': 'diagnostic_only', 'source': 'single_nmos', 'pdk': lock['pdk_pin']['commit'],
                'tools': lock['tools'], 'cases': rows, 'can_promote': False, 'can_tapeout': False}


if __name__ == '__main__':
    if len(sys.argv) != 1:
        raise SystemExit('usage: python -m examples.sky130_probe')
    print(json.dumps(probe(), sort_keys=True))
