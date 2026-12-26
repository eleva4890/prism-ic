"""Read-only GDSII stream reader: file framing, structure references and the observed top cell."""
from __future__ import annotations

from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from pathlib import Path
import struct
from typing import Any

_MAX_GDS_BYTES = 4 * 1024**2
_GDS_REF_ELEMENTS = (0x0A00, 0x0B00)  # SREF, AREF
_GDS_ELEMENTS = (*_GDS_REF_ELEMENTS, 0x0800, 0x0900, 0x0C00, 0x1500, 0x2D00)  # + BOUNDARY, PATH, TEXT, NODE, BOX


def _read_gds_file(path: Path) -> bytes:
    """Same limits and message as `prism_runtime.documents.read_file`, which adapters may not import."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_GDS_BYTES:
        raise ValueError(f'expected a regular file of at most 4 MiB: {path}')
    return path.read_bytes()


def inspect_gds_top_cells(gds_path: Path) -> dict[str, Any]:
    """Inspect a real GDSII binary stream file to extract its actual top-level cell name(s) (P0-05).

    Pure-Python GDSII record parser: validates HEADER/BGNLIB/BGNSTR/STRNAME/SNAME/ENDSTR/ENDLIB
    framing and never falls back to a declared or CLI-supplied name. Only an SNAME inside an
    SREF/AREF element of a structure counts as a reference; any other SNAME is a corrupt stream.
    Every structure needs one unique STRNAME, and references must resolve inside the file without cycles.
    """
    def _invalid(detail: str) -> dict[str, Any]:
        return {
            'status': 'INVALID',
            'path': str(gds_path),
            'top_cells': [],
            'defined_cells': [],
            'observed_top_cell': None,
            'detail': detail,
        }

    if not gds_path.is_file():
        return {
            'status': 'MISSING',
            'path': str(gds_path),
            'top_cells': [],
            'defined_cells': [],
            'observed_top_cell': None,
            'detail': f'GDS file does not exist: {gds_path.name}',
        }
    try:
        data = _read_gds_file(gds_path)
    except (OSError, ValueError) as exc:
        return {
            'status': 'INVALID',
            'path': str(gds_path),
            'top_cells': [],
            'defined_cells': [],
            'observed_top_cell': None,
            'detail': f'cannot read GDS file: {exc}',
        }
    if len(data) < 12:
        return {
            'status': 'INVALID',
            'path': str(gds_path),
            'top_cells': [],
            'defined_cells': [],
            'observed_top_cell': None,
            'detail': 'GDS file is empty or shorter than minimum GDSII header',
        }

    offset = 0
    saw_header = False
    saw_bgnlib = False
    saw_endlib = False
    in_struct = False
    open_element: int | None = None
    ref_named = False
    struct_name: str | None = None
    refs: dict[str, set[str]] = {}  # structure name -> directly referenced structure names

    while offset < len(data):
        if offset + 4 > len(data):
            return {
                'status': 'INVALID',
                'path': str(gds_path),
                'top_cells': [],
                'defined_cells': [],
                'observed_top_cell': None,
                'detail': f'truncated GDSII record header at byte {offset}',
            }
        rec_len, rec_type, data_type = struct.unpack('>HBB', data[offset:offset + 4])
        if rec_len < 4 or offset + rec_len > len(data):
            return {
                'status': 'INVALID',
                'path': str(gds_path),
                'top_cells': [],
                'defined_cells': [],
                'observed_top_cell': None,
                'detail': f'invalid GDSII record length {rec_len} at byte {offset}',
            }
        payload = data[offset + 4:offset + rec_len]
        tag = (rec_type << 8) | data_type
        if offset == 0:
            if tag != 0x0002 or rec_len != 6:
                return {
                    'status': 'INVALID',
                    'path': str(gds_path),
                    'top_cells': [],
                    'defined_cells': [],
                    'observed_top_cell': None,
                    'detail': 'file does not begin with valid GDSII HEADER (0x0002) record',
                }
            saw_header = True
        elif tag == 0x0102:  # BGNLIB
            if saw_bgnlib:
                return _invalid('duplicate BGNLIB in GDSII stream')
            if rec_len != 28:
                return _invalid(f'invalid BGNLIB record length {rec_len} (expected 28)')
            saw_bgnlib = True
        elif not saw_bgnlib:
            return _invalid('missing BGNLIB (0x0102) record directly after HEADER')
        elif tag == 0x0502:  # BGNSTR
            if in_struct:
                return {
                    'status': 'INVALID',
                    'path': str(gds_path),
                    'top_cells': [],
                    'defined_cells': [],
                    'observed_top_cell': None,
                    'detail': 'nested BGNSTR without ENDSTR',
                }
            in_struct = True
        elif tag == 0x0606:  # STRNAME
            if not in_struct:
                return {
                    'status': 'INVALID',
                    'path': str(gds_path),
                    'top_cells': [],
                    'defined_cells': [],
                    'observed_top_cell': None,
                    'detail': 'STRNAME outside structure',
                }
            try:
                name = payload.rstrip(b'\x00').decode('ascii')
            except UnicodeDecodeError:
                return {
                    'status': 'INVALID',
                    'path': str(gds_path),
                    'top_cells': [],
                    'defined_cells': [],
                    'observed_top_cell': None,
                    'detail': 'non-ASCII STRNAME in GDSII stream',
                }
            if not name:
                return {
                    'status': 'INVALID',
                    'path': str(gds_path),
                    'top_cells': [],
                    'defined_cells': [],
                    'observed_top_cell': None,
                    'detail': 'empty STRNAME in GDSII stream',
                }
            if struct_name is not None:
                return _invalid('multiple STRNAME records in one structure')
            if name in refs:
                return _invalid(f'duplicate structure definition: {name}')
            struct_name = name
            refs[name] = set()
        elif tag in _GDS_ELEMENTS:
            if struct_name is None:
                return _invalid('GDSII element outside a named structure')
            if open_element is not None:
                return _invalid('GDSII element started before ENDEL of the previous element')
            open_element = tag
            ref_named = False
        elif tag == 0x1206:  # SNAME (SREF / AREF target)
            if struct_name is None or open_element not in _GDS_REF_ELEMENTS:
                return _invalid('SNAME outside SREF/AREF element')
            if ref_named:
                return _invalid('duplicate SNAME in SREF/AREF element')
            try:
                ref_name = payload.rstrip(b'\x00').decode('ascii')
            except UnicodeDecodeError:
                return _invalid('non-ASCII SNAME in GDSII stream')
            if not ref_name:
                return _invalid('empty SNAME in GDSII stream')
            ref_named = True
            refs[struct_name].add(ref_name)
        elif tag == 0x1100:  # ENDEL
            if not in_struct:
                return _invalid('ENDEL outside structure')
            if open_element in _GDS_REF_ELEMENTS and not ref_named:
                return _invalid('SREF/AREF element without SNAME')
            open_element = None
        elif tag == 0x0700:  # ENDSTR
            if not in_struct:
                return {
                    'status': 'INVALID',
                    'path': str(gds_path),
                    'top_cells': [],
                    'defined_cells': [],
                    'observed_top_cell': None,
                    'detail': 'ENDSTR without BGNSTR',
                }
            if open_element is not None:
                return _invalid('ENDSTR before ENDEL of the open element')
            if struct_name is None:
                return _invalid('structure without STRNAME')
            in_struct = False
            struct_name = None
        elif tag == 0x0400:  # ENDLIB
            saw_endlib = True
            offset += rec_len
            # Allow zero-padding tail (GDSII 2048-byte tape blocks) only if all remaining bytes are NUL.
            if any(b != 0 for b in data[offset:]):
                return {
                    'status': 'INVALID',
                    'path': str(gds_path),
                    'top_cells': [],
                    'defined_cells': [],
                    'observed_top_cell': None,
                    'detail': 'unexpected non-zero trailing bytes after GDSII ENDLIB',
                }
            break
        offset += rec_len

    defined = list(refs)
    if not saw_header or not saw_endlib or in_struct or not defined:
        return {
            'status': 'INVALID',
            'path': str(gds_path),
            'top_cells': [],
            'defined_cells': defined,
            'observed_top_cell': None,
            'detail': 'incomplete GDSII library (missing HEADER, ENDLIB, balanced ENDSTR, or structures)',
        }

    referenced: set[str] = set().union(*refs.values())
    undefined = sorted(referenced - refs.keys())
    if undefined:
        return _invalid(f'reference to undefined structure: {undefined[0]}')
    try:
        TopologicalSorter(refs).prepare()
    except CycleError:
        return _invalid('cyclic structure references')
    # In an acyclic library every cell is reachable from an unreferenced one, so a single top reaches all cells.
    top_cells = [c for c in defined if c not in referenced]
    if len(top_cells) == 1:
        return {
            'status': 'VERIFIED',
            'path': str(gds_path),
            'sha256': sha256(data).hexdigest(),
            'top_cells': top_cells,
            'defined_cells': defined,
            'observed_top_cell': top_cells[0],
            'detail': f'verified GDSII top cell: {top_cells[0]}',
        }
    return {
        'status': 'AMBIGUOUS',
        'path': str(gds_path),
        'sha256': sha256(data).hexdigest(),
        'top_cells': top_cells,
        'defined_cells': defined,
        'observed_top_cell': None,
        'detail': f'ambiguous GDSII top cells: {top_cells}',
    }
