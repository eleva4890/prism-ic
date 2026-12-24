"""One-way Gm-C -> ideal 10-bit sampler -> synchronous RTL reference."""
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

MODEL = Path(__file__).with_name('fixtures') / 'skeleton'
TIMES_NS = list(range(250, 5000, 500))
ANALYSIS = '.tran 5n 5u\n' + '\n'.join(f'.meas tran s{i} FIND v(OUT) AT={t}n' for i, t in enumerate(TIMES_NS))
DECK = f'''Vin IN 0 PULSE(0 1 10n 1n 1n 2.5u 10u)
G1 OUT 0 OUT IN 1m
C1 OUT 0 1n m=1
{ANALYSIS}
.save IN i(Vin) OUT v(OUT)
.control
run
write out.raw
quit
.endc
.end
'''.encode()


def digital(samples_uv, files):
    if len(samples_uv) != len(TIMES_NS) or not all(0 <= v <= 1_000_000 for v in samples_uv):
        raise ValueError('expected ten samples in the 0–1 V range')
    mv = [(v + 500) // 1000 for v in samples_uv]
    with TemporaryDirectory(prefix='prism-rtl-') as tmp:
        work = Path(tmp)
        (work / 'samples.hex').write_text(''.join(f'{v:03x}\n' for v in mv), encoding='ascii')
        for name in ('qualifier.sv', 'tb_qualifier.sv'):
            (work / name).write_bytes(files[name])
        subprocess.run(['iverilog', '-g2012', '-s', 'tb_qualifier', '-o', 'sim', 'qualifier.sv', 'tb_qualifier.sv'],
                       cwd=work, timeout=10, check=True)
        output = subprocess.run(['vvp', 'sim'], cwd=work, timeout=10, check=True, capture_output=True).stdout
    rows = re.findall(r'^sample (\d+) (\d+) ([01]) ([01])$', output.decode(), re.MULTILINE)
    if [(int(i), int(v)) for i, v, _, _ in rows] != list(enumerate(mv)):
        raise ValueError('missing, reordered or inconsistent RTL samples')
    above = ''.join(r[2] for r in rows)
    ready = ''.join(r[3] for r in rows)
    if (above != ''.join(str(int(v >= 750)) for v in mv)
            or ready != ''.join(str(int(a == b == '1')) for a, b in zip('0' + above, above))):
        raise ValueError('RTL failed the two-consecutive-highs contract')
    return {'times_ns': TIMES_NS, 'samples_mv': mv, 'above': above, 'ready': ready}, output
