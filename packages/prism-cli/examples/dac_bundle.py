"""Rebuild and independently unpack reference sources. Never create CI or license records."""
import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

from adapters.undine import dac
from examples import dac_tile
from prism_core.canonical import canonical, digest
from prism_core.dac_work import WIDTHS
from prism_runtime.documents import file_hashes, publish, read_file, safe_path
from prism_runtime.scaffold import outside_git
from prism_runtime.tt_archive import pack
from prism_runtime.undine_phase0 import inputs


def unpack(data, files, target):
    """Use only caller-owned names. Archive metadata can never nominate a filesystem path."""
    verified = {}
    with ZipFile(BytesIO(data)) as archive:
        if archive.namelist() != sorted(files) or archive.comment:
            raise ValueError('unexpected or duplicate reference archive entry')
        for name, expected in files.items():
            item = archive.getinfo(name)
            if (item.orig_filename != name or item.external_attr != 0o100644 << 16
                    or item.compress_type != ZIP_STORED or item.flag_bits or item.extra or item.comment
                    or item.file_size != len(expected) or item.compress_size != len(expected)):
                raise ValueError('changed archive member type, encoding or size')
            verified[name] = archive.read(item)
            if verified[name] != expected:
                raise ValueError('reference file differs from inspected input')
    if data != pack(files):
        raise ValueError('noncanonical reference archive')
    target.mkdir(mode=0o700)
    for name in sorted(files):
        out = safe_path(target, name)
        out.parent.mkdir(mode=0o700, exist_ok=True)
        with out.open('xb') as stream:
            stream.write(verified[name])
    return file_hashes({name: read_file(safe_path(target, name)) for name in files})


def generate(width, template, output):
    output, _ = outside_git(output)
    if output.exists():
        raise FileExistsError(output)
    protected = inputs(dac)
    layout = dac_tile.tile_inputs(width, read_file(template))
    name = layout['name']
    with TemporaryDirectory(prefix='prism-reference-') as tmp:
        folder = Path(tmp)/'tile'
        report = dac_tile.generate(width, template, folder)
        gds = read_file(folder/(name+'.gds'))
        lef = read_file(folder/(name+'.lef'))
        verification = read_file(folder/'independent-lvs.zip')
        lvs = report['independent_lvs']
        if (sha256(verification).hexdigest() != lvs['archive_sha256']
                or lvs['cells'][name]['gds_sha256'] != report['gds_sha256']
                or lvs['cells']['dac4']['gds_sha256'] != report['core_sha256']
                or digest(layout) != report['plan_sha256'] or report['reference_only'] is not True
                or sha256(gds).hexdigest() != report['gds_sha256']
                or sha256(lef).hexdigest() != report['lef_sha256']
                or lef != dac_tile.lef(name, layout['pins'], layout['die'])
                or protected != inputs(dac)):
            raise ValueError('unbound reference tile or changed protected sources')
        files = {k: protected[k] for k in ('info.yaml', 'docs/info.md', 'src/project.v')}
        files.update({f'gds/{name}.gds': gds, f'lef/{name}.lef': lef})
        archive = pack(files)
        hashes = unpack(archive, files, Path(tmp)/'independent')
        if hashes != file_hashes(files) or hashes[f'gds/{name}.gds'] != report['gds_sha256']:
            raise ValueError('unpacked tile mismatch')
        result = {'schema': 'prism.dac-reference-sources/v1', 'status': 'diagnostic_only', 'tile': report,
                  'sha256': sha256(archive).hexdigest(), 'files': hashes, 'can_tapeout': False,
                  'custom_gds': 'Unverified', 'precheck': 'Unverified', 'license_included': False}
        publish(output, {'reference.zip': archive, 'independent-lvs.zip': verification,
                         'inspection.json': canonical(result)})
        return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--width', type=int, required=True, choices=WIDTHS)
    parser.add_argument('--template', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(canonical(generate(args.width, args.template, args.output)).decode())
