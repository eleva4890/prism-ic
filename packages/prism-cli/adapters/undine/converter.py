"""L1 behavioral charge model and fixed TEMP_DATA RTL projection, not a full ADC or bus."""
from pathlib import Path
import re
import shutil
import subprocess

N = 4096
WEIGHTS = tuple(min(k+1, N-1-k) for k in range(N))


def convert(low_uv, high_uv, *, stress=False):
    """3:1 x 4 samples. Residual in µV·Cs. Stress is a deterministic input error, not PDK mismatch."""
    positive = 3 * 4 * (high_uv - low_uv)
    if positive <= 0 or low_uv <= 0:
        raise ValueError('expected positive charge increments')
    residual = weighted = 0
    bits = bytearray()
    for k, weight in enumerate(WEIGHTS):
        bit = int(residual >= low_uv)
        residual += -low_uv if bit else positive
        if stress:
            # Nine cyclic input-referred errors, plus offset reversed at the half-conversion boundary.
            residual += (k % 9 - 4)*10 + (100 if k < N//2 else -100)
        weighted += weight * bit
        bits.append(bit)
    return min(65535, weighted >> 6), bytes(bits), residual


def sweep(rows):
    result = {}
    streams = []
    for model, prefix in [('pnpMPA', 'p'), ('npn13G2', 'n')]:
        codes, gaps, bands, residuals, errors = [], [], [], [], []
        for row in rows:
            lo, hi = (row['vbe_uv'][prefix+s] for s in ('l', 'h'))
            ptat = 12*(hi-lo)
            code, bits, residual = convert(lo, hi)
            codes.append(code)
            bands.append(lo+ptat)
            residuals.append(abs(residual))
            gaps.append(abs(convert(lo, hi, stress=True)[0]-code))
            errors.append(abs(round(65536*ptat/(lo+ptat))-code))
            if prefix == 'p' and row['temp_c'] in (-40, 27, 125):
                streams.append(bits)
        span = codes[-1]-codes[0]
        if span <= 0:
            raise ValueError('nonpositive code span')
        result[model] = {'codes': codes, 'vbg_uv': bands, 'max_residual_uv_cs': max(residuals),
                         'max_ideal_error_codes': max(errors), 'max_stress_delta_codes': max(gaps),
                         'mean_code_step_uc': round(165_000_000/span),
                         'endpoint_inl_mc': max(abs(round(165000*(c-codes[0])/span)-i*1000)
                                                for i, c in enumerate(codes)),
                         'vbg_bow_uv': max(abs(v-bands[0]-round(i*(bands[-1]-bands[0])/165))
                                           for i, v in enumerate(bands))}
    return result, streams


def digital(path, source, streams, pdk):
    def run(*args):
        result = subprocess.run(args, cwd=path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=30, stdin=subprocess.DEVNULL)
        if result.returncode:
            raise ValueError('L1 digital tool failed: '+args[0])
        return result.stdout

    for name in ('sensor.sv', 'tb_sensor.sv'):
        shutil.copyfile(source / name, path / name)
    (path / 'bits.txt').write_bytes(b''.join(b'1\n' if b else b'0\n' for b in b''.join(streams)))
    run('iverilog', '-g2012', '-s', 'tb', '-o', 'sim', 'sensor.sv', 'tb_sensor.sv')
    log = run('vvp', 'sim')
    reads = re.findall(rb'^READ (\d+) (\d+)$', log, re.M)
    if [int(k) for k, _ in reads] != [0, 1, 2]:
        raise ValueError('missing RTL readback')
    lib = Path('libs.ref/sg13g2_stdcell/lib/sg13g2_stdcell_typ_1p20V_25C.lib')
    shutil.copyfile(pdk / lib, path / 'cells.lib')
    mapped = run('yosys', '-Q', '-T', '-p', 'read_verilog -sv sensor.sv; synth -top sensor -noabc; '
                 'dfflibmap -liberty cells.lib; abc -liberty cells.lib; clean; stat -liberty cells.lib')
    area = re.findall(rb'Chip area for module .*?:\s*([0-9.]+)', mapped)
    if len(area) != 1 or b'unknown area' in mapped.lower() or b'Area for cell type' in mapped:
        raise ValueError('incomplete SG13G2 mapping')
    return {'read_q16': [int(c) for _, c in reads], 'mapped_proxy_area_nm2': round(float(area[0])*1_000_000),
            'liberty': lib.name}, {'bits.txt': (path / 'bits.txt').read_bytes(), 'rtl.log': log, 'mapping.log': mapped}
