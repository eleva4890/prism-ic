"""Non-interactive Magic invocation on a single engine-selected cell."""
import re
import subprocess

COMMANDS = """puts "TECH=[tech name]"
gds read probe.gds
load {TOP}
select top cell
expand
puts "TOP=[cellname list self]"
drc style drc(full)
drc on
drc check
drc catchup
puts "DRC=[drc listall why]"
extract all
ext2spice lvs
ext2spice subcircuit top on
ext2spice -o extract.spice
antennacheck
feedback save antenna.txt
puts "ANTENNA=[feedback count]"
quit -noprompt
"""


def run(folder, magic, pdk, rcfile, top):
    if not re.fullmatch(r'[a-z][a-z0-9_]+', top):
        raise ValueError('invalid Magic cell name')
    env = {'HOME': str(folder), 'LANG': 'C.UTF-8', 'TMPDIR': str(folder), 'PDK_ROOT': str(pdk),
           'PDK': 'sky130A', 'PDKPATH': str(pdk/'sky130A'), 'PATH': f'{magic.parent}:/usr/bin:/bin'}
    result = subprocess.run([magic, '-dnull', '-noconsole', '-rcfile', rcfile],
                            input=COMMANDS.format(TOP=top).encode('ascii'), capture_output=True, cwd=folder, env=env, timeout=90)
    if result.returncode:
        raise ValueError('Magic failed during physical checks')
    return result.stdout.decode('ascii'), result.stderr.decode('ascii')
