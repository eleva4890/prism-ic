"""Bounded, in-memory reads of the DAC source and custom_gds archives."""
from hashlib import sha256
from io import BytesIO
import struct
from stat import S_IFMT, S_IFREG
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo
import zlib

from adapters.undine import dac
from prism_core import tt_origin
from prism_core.canonical import hex_digest
from prism_core.dac_submission import profile, source_paths, submission_paths, validate_origin
from .documents import parse_json, read_file
from .undine_phase0 import inputs


def pack(files):
    """No host paths, file times, user identities or nondeterministic compression settings."""
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        for name, data in sorted(files.items()):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data)
    return stream.getvalue()


def members(data, expected, names):
    if sha256(data).hexdigest() != hex_digest(expected, 'archive SHA-256'):
        raise ValueError('archive SHA-256 mismatch')
    try:
        with ZipFile(BytesIO(data)) as archive:
            items = archive.infolist()
            if sorted(archive.namelist()) != sorted(names) or archive.comment:
                raise ValueError('unexpected or duplicate archive entry')
            files = {}
            for item in items:
                if (item.orig_filename != item.filename or item.flag_bits & ~0x808
                        or S_IFMT(item.external_attr >> 16) not in (0, S_IFREG)
                        or item.external_attr & 0x10 or item.comment
                        or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                        or not 0 < item.file_size <= 2 * 1024**2):
                    raise ValueError('unexpected entry type, encoding or size')
                with archive.open(item) as stream:
                    payload = stream.read(item.file_size + 1)
                if len(payload) != item.file_size:
                    raise ValueError('incomplete archive member')
                files[item.filename] = payload
            return files
    except (BadZipFile, NotImplementedError, EOFError, zlib.error, struct.error) as exc:
        raise ValueError('invalid archive') from exc


def _protected_interface(sources, top, protected):
    paths = source_paths(top)
    if any(sources[paths[k]] != protected[k] for k in ('info.yaml', 'docs/info.md', 'src/project.v')):
        raise ValueError('different protected DAC interface or documentation')


def reference(path, expected):
    protected = inputs(dac)
    spec = parse_json(protected['governance/contract.json'])
    top = profile(spec)
    data = read_file(path)
    paths = source_paths(top)
    files = members(data, expected, paths)
    if data != pack(files):
        raise ValueError('noncanonical reference ZIP')
    sources = {dest: files[src] for src, dest in paths.items()}
    _protected_interface(sources, top, protected)
    return spec, sources


def artifact(data, pins, top):
    meta = 'tt_submission/commit_id.json'
    pdk = 'tt_submission/pdk.json'
    files = members(data, pins['artifact_sha256'], {*submission_paths(top).values(), meta, pdk})
    validate_origin(pins, parse_json(files[meta]), parse_json(files[pdk]), sha256(files['LICENSE']).hexdigest())
    if not files['LICENSE'].strip():
        raise ValueError('empty license')
    return files


def submission(path, pins, sources, top):
    return submission_bytes(read_file(path), pins, sources, top)


def submission_bytes(data, pins, sources, top):
    files = artifact(data, pins, top)
    if set(sources) != set(source_paths(top).values()) or any(files[k] != v for k, v in sources.items()):
        raise ValueError('submission differs from checked source')
    return files


def verify_payload(data, candidate, top):
    """Match immutable custom_gds bytes to the independently verified HG2 manifest."""
    if type(data) is not bytes or not data:
        raise ValueError('expected a nonempty immutable HG2 submission archive')
    hashes = candidate['files']
    files = artifact(data, tt_origin.pins(candidate), top)
    for key, path in submission_paths(top).items():
        if sha256(files[path]).hexdigest() != hashes[key]:
            raise ValueError(f'HG2 archive differs from the checked {key}')
    _protected_interface(files, top, inputs(dac))
    return files
