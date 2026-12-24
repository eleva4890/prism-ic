"""Run a new full-mask DRC, extraction and antenna check in one locked Magic process."""
from hashlib import sha256

from adapters import sky130_physical
from prism_core.dac_lvs import TOP
from prism_core.dac_physical import observe
from .documents import read_file, safe_path
from .tt_assets import pinned_files, stage, unchanged

MAGIC_DIR = 'sky130A/libs.tech/magic/'


def measure(folder, magic, root, pin, gds):
    if (not magic.is_absolute() or magic.name != 'magic' or not magic.is_file()
            or type(gds) is not bytes or not 0 < len(gds) <= 2 * 1024**2):
        raise ValueError('expected trusted Magic and bounded immutable GDS')
    decks = pinned_files(root, pin, prefix=MAGIC_DIR)
    if set(decks) != {MAGIC_DIR+'sky130A.'+s for s in ('tech', 'magicrc', 'tcl')}:
        raise ValueError('incomplete or unexpected Magic deck')
    folder.mkdir(mode=0o700)
    folder = folder.resolve(strict=True)
    pdk = folder/'pdk'
    stage(pdk, decks)
    inputs = {'probe.gds': gds}
    stage(folder, inputs)
    stdout, stderr = sky130_physical.run(folder, magic, pdk, pdk/MAGIC_DIR/'sky130A.magicrc', TOP)
    unchanged(pdk, decks)
    unchanged(folder, inputs)
    feedback = read_file(safe_path(folder, 'antenna.txt'))
    extraction = read_file(safe_path(folder, 'extract.spice'))
    return observe(stdout, stderr, feedback, pin, sha256(gds).hexdigest(), extraction)
