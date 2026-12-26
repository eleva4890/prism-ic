"""Chip-mode Tiny Tapeout intake, staging, and offline evidence verification (P1-A/B/C).

Strictly offline and non-destructive by default: never pushes, never publishes, never
dispatches GitHub Actions, never changes repository visibility, and never approves HG2.
Existing `undine` DAC paths (`tt-stage`, `tt-origin`, `tt-inspect`, `tt-rebuild`) stay untouched.
"""
from __future__ import annotations

from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from stat import S_IFMT, S_IFREG
import struct
from typing import Any
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

import yaml

from prism_core.canonical import canonical, commit_sha, hex_digest
from prism_core.repo_identity import evaluate_repo_rename
from prism_core.tt_evidence import (
    build_tt_evidence_bundle,
    validate_archive_paths,
    validate_custom_gds_commit_id,
    validate_precheck_xml,
    validate_shuttle_recorded_commit_id,
)
from prism_core.tt_shuttle import (
    PRE_PUSH_SIDE_EFFECT_WARNINGS,
    get_shuttle_profile,
    normalize_info_yaml_doc,
    render_tt_workflow_yaml,
    shuttle_pin_summary,
    validate_analog_interface,
    validate_digital_verilog,
    validate_tt_info_yaml,
)
from . import github, personal
from .documents import file_hashes, load_json, parse_json, publish, read_file
from .git_snapshot import git
from .scaffold import outside_git
from .tt_archive import pack

_MAX_ZIP_ENTRY_BYTES = 16 * 1024 * 1024
_MAX_ZIP_TOTAL_BYTES = 64 * 1024 * 1024
_GDS_REF_ELEMENTS = (0x0A00, 0x0B00)  # SREF, AREF
_GDS_ELEMENTS = (*_GDS_REF_ELEMENTS, 0x0800, 0x0900, 0x0C00, 0x1500, 0x2D00)  # + BOUNDARY, PATH, TEXT, NODE, BOX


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
        data = read_file(gds_path)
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


def _load_yaml_file(path: Path) -> dict[str, Any]:
    raw = read_file(path)
    doc = yaml.safe_load(raw.decode('utf-8'))
    if not isinstance(doc, dict):
        raise ValueError(f'expected YAML mapping: {path.name}')
    return doc


def _read_tt_zip(data: bytes, *, expected_sha256: str | None = None) -> tuple[str, dict[str, bytes]]:
    actual_sha = sha256(data).hexdigest()
    if expected_sha256 is not None and actual_sha != hex_digest(expected_sha256, 'archive SHA-256'):
        raise ValueError('archive SHA-256 mismatch')
    try:
        with ZipFile(BytesIO(data)) as archive:
            if archive.comment:
                raise ValueError('unexpected archive comment')
            raw_names = archive.namelist()
            if len(raw_names) != len(set(raw_names)):
                raise ValueError('duplicate archive entry')
            files: dict[str, bytes] = {}
            total = 0
            for item in archive.infolist():
                if item.is_dir():
                    continue
                if (
                    item.orig_filename != item.filename
                    or item.flag_bits & ~0x808
                    or S_IFMT(item.external_attr >> 16) not in (0, S_IFREG)
                    or item.external_attr & 0x10
                    or item.comment
                    or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                    or not 0 <= item.file_size <= _MAX_ZIP_ENTRY_BYTES
                ):
                    raise ValueError(f'unexpected entry type, encoding, or size: {item.filename}')
                total += item.file_size
                if total > _MAX_ZIP_TOTAL_BYTES:
                    raise ValueError('archive uncompressed total exceeds 64 MiB limit')
                with archive.open(item) as stream:
                    payload = stream.read(item.file_size + 1)
                if len(payload) != item.file_size:
                    raise ValueError(f'incomplete archive member: {item.filename}')
                files[item.filename] = payload
            return actual_sha, files
    except (BadZipFile, NotImplementedError, EOFError, zlib.error, struct.error) as exc:
        raise ValueError('invalid Tiny Tapeout ZIP archive') from exc


def repo_check(args) -> dict[str, Any]:
    """Run offline (or opt-in read-only `--online`) role-based repository identity check."""
    allowed = tuple(args.allow_owner) if getattr(args, 'allow_owner', None) else None
    offline = github.diagnose_origin(
        args.root,
        mode=args.mode,
        role=args.role,
        expected_repo=args.repo,
        allowed_owners=allowed,
    )
    remote = None
    if args.online:
        target = args.repo or offline.get('origin_full_name')
        if not target:
            raise ValueError('--online requires --repo <owner/name> or a configured GitHub origin')
        remote = github.inspect_remote_repo(
            target,
            role=args.role,
            mode=args.mode,
            expected_repo_id=args.repo_id,
            expected_owner_id=args.owner_id,
            allowed_owners=allowed,
            expected_branch=args.branch,
            expected_sha=args.sha,
            require_private=True if args.require_private else None,
            allow_fork=bool(args.allow_fork),
            allow_archived=bool(args.allow_archived),
            dev_repo_id=args.dev_repo_id,
            dev_full_name=args.dev_repo,
        )
    ok = bool(offline['ok']) and (remote is None or bool(remote['ok']))
    return {
        'schema': 'prism.tt-repo-check/v1',
        'ok': ok,
        'offline': offline,
        'remote': remote,
        'github_verified': bool(remote is not None and remote['ok']),
        'can_promote': False,
        'can_publish': False,
    }


def rename_check(args) -> dict[str, Any]:
    """Verify a GitHub repository rename and optionally record an append-only Personal alias."""
    meta = load_json(args.meta)
    report = evaluate_repo_rename(
        old_repo=args.old_repo,
        old_repo_id=args.repo_id,
        old_owner_id=args.owner_id,
        old_origin_url=args.old_origin or f'https://github.com/{args.old_repo}.git',
        new_origin_url=args.new_origin or f'https://github.com/{args.new_repo}.git',
        new_meta=meta,
        target_sha=args.sha,
        current_branch_sha=args.branch_sha or args.sha,
        mode=args.mode,
        is_submission_repo=bool(args.submission_renamed),
        allowed_owners=tuple(args.allow_owner) if args.allow_owner else None,
    )
    if args.apply_alias:
        if not report['ok']:
            raise ValueError('cannot apply rename alias: rename verification failed')
        if not args.confirm_alias:
            raise ValueError('--apply-alias requires explicit --confirm-alias human confirmation')
        alias = personal.record_rename_alias(
            args.root,
            args.repo_id,
            new_repo=report['new_repo'],
            owner_id=args.owner_id,
            verified_sha=report['verified_sha'],
            confirmed_by=args.confirmed_by or 'operator',
            mode=args.mode,
        )
        report['alias_recorded'] = alias
    return report


def chip_import(args) -> dict[str, Any]:
    """Read-only non-destructive intake check of an existing Tiny Tapeout repository."""
    src_root = args.source.resolve(strict=True)
    info_path = src_root / 'info.yaml'
    if not info_path.is_file():
        raise ValueError(f'missing info.yaml in {src_root}')
    info_doc = _load_yaml_file(info_path)
    docs_md = (src_root / 'docs/info.md').read_text(encoding='utf-8') if (src_root / 'docs/info.md').is_file() else ''
    lic_txt = (src_root / 'LICENSE').read_text(encoding='utf-8') if (src_root / 'LICENSE').is_file() else ''
    def_binding = load_json(args.def_binding) if args.def_binding is not None else None
    registry_tops = None
    if args.registry_tops is not None:
        reg_doc = load_json(args.registry_tops)
        if isinstance(reg_doc, list):
            registry_tops = {str(x) for x in reg_doc}

    info_res = validate_tt_info_yaml(
        info_doc,
        shuttle=args.shuttle,
        flow=args.flow,
        docs_info_md=docs_md,
        license_text=lic_txt,
        shuttle_registry_tops=registry_tops,
        def_binding=def_binding,
    )
    top = info_res['top_module']
    iface_res: dict[str, Any] = {'ok': False, 'errors': []}
    gds_inspection: dict[str, Any] | None = None
    extra_warnings: list[str] = []
    if args.flow == 'digital':
        src_files = (info_doc.get('project') or {}).get('source_files') or []
        combined_v = '\n'.join(
            (src_root / 'src' / rel).read_text(encoding='utf-8')
            for rel in src_files
            if isinstance(rel, str) and (src_root / 'src' / rel).is_file()
        )
        iface_res = validate_digital_verilog(combined_v, expected_top=top)
        ready_for_submission = bool(info_res['ok'] and iface_res['ok'])
        overall_ok = ready_for_submission
    else:
        v_path = src_root / 'src/project.v'
        lef_path = src_root / f'lef/{top}.lef' if top else src_root / 'lef/missing.lef'
        gds_path = src_root / f'gds/{top}.gds' if top else src_root / 'gds/missing.gds'
        v_txt = v_path.read_text(encoding='utf-8') if v_path.is_file() else ''
        lef_txt = lef_path.read_text(encoding='utf-8') if lef_path.is_file() else ''
        gds_inspection = inspect_gds_top_cells(gds_path)
        iface_res = validate_analog_interface(
            shuttle=args.shuttle,
            expected_top=top,
            uses_vapwr=bool(info_res['uses_vapwr']),
            declared_analog_pins=int(info_res['declared_analog_pins']),
            verilog_stub=v_txt,
            lef_text=lef_txt,
            observed_gds_top_cell=gds_inspection['observed_top_cell'],
            gds_verification_status=gds_inspection['status'],
            declared_gds_top_arg=args.gds_top,
        )
        ready_for_submission = bool(info_res['ok'] and iface_res['ok'] and iface_res.get('gds_verified') is True)
        if getattr(args, 'allow_missing_gds', False) and gds_inspection['status'] == 'MISSING':
            non_gds_errors = [e for e in iface_res['errors'] if e.get('code') != 'missing_gds_file']
            extra_warnings.append(
                'GDS file is missing (--allow-missing-gds pre-layout intake only; gds_verified=false, ready_for_submission=false)'
            )
            overall_ok = bool(info_res['ok'] and not non_gds_errors)
        else:
            overall_ok = ready_for_submission

    origin_res = github.diagnose_origin(src_root, mode='chip', role='tt_read_import')
    pins = shuttle_pin_summary(
        args.shuttle,
        flow=args.flow,
        tools_sha=args.tools_sha,
        action_sha=args.action_sha,
        def_sha256=(def_binding or {}).get('def_sha256'),
    )
    return {
        'schema': 'prism.tt-chip-import/v1',
        'ok': overall_ok,
        'ready_for_submission': ready_for_submission,
        'read_only': True,
        'source_renamed': False,
        'origin': origin_res,
        'shuttle_pins': pins,
        'info_check': info_res,
        'interface_check': iface_res,
        **({'gds_inspection': gds_inspection} if gds_inspection is not None else {}),
        **({'warnings': extra_warnings} if extra_warnings else {}),
        'pre_push_warnings': list(PRE_PUSH_SIDE_EFFECT_WARNINGS),
        'can_promote': False,
        'can_publish': False,
        'can_tapeout': False,
    }


def chip_stage(args) -> dict[str, Any]:
    """Generate a shuttle-pinned Tiny Tapeout preview bundle (`preview_zip`) outside the chip repo."""
    src_root = args.source.resolve(strict=True)
    out_dir, _ = outside_git(args.output)
    prof = get_shuttle_profile(args.shuttle, flow=args.flow)
    info_doc = _load_yaml_file(src_root / 'info.yaml')
    docs_md = (src_root / 'docs/info.md').read_text(encoding='utf-8')
    lic_bytes = read_file(src_root / 'LICENSE')
    def_binding = load_json(args.def_binding) if args.def_binding is not None else None

    info_res = validate_tt_info_yaml(
        info_doc,
        shuttle=args.shuttle,
        flow=args.flow,
        docs_info_md=docs_md,
        license_text=lic_bytes.decode('utf-8', errors='replace'),
        def_binding=def_binding,
    )
    if not info_res['ok']:
        first = info_res['errors'][0]['detail'] if info_res['errors'] else 'invalid info.yaml'
        raise ValueError(f'Tiny Tapeout info.yaml validation failed: {first}')
    top = info_res['top_module']

    norm_info = normalize_info_yaml_doc(info_doc, shuttle=args.shuttle, flow=args.flow)
    tree: dict[str, bytes] = {
        'info.yaml': yaml.safe_dump(norm_info, sort_keys=False, allow_unicode=True).encode('utf-8'),
        'docs/info.md': read_file(src_root / 'docs/info.md'),
        'LICENSE': lic_bytes,
        '.github/workflows/gds.yaml': render_tt_workflow_yaml(
            shuttle=args.shuttle,
            flow=args.flow,
            top_module=top,
            action_sha=args.action_sha,
            tools_sha=args.tools_sha,
        ),
    }

    if args.flow == 'digital':
        src_files = list((info_doc.get('project') or {}).get('source_files') or [])
        combined_v = []
        for rel in src_files:
            p = src_root / 'src' / rel
            if not p.is_file():
                raise ValueError(f'missing digital source file: src/{rel}')
            data = read_file(p)
            tree[f'src/{rel}'] = data
            combined_v.append(data.decode('utf-8', errors='replace'))
        iface = validate_digital_verilog('\n'.join(combined_v), expected_top=top)
        if not iface['ok']:
            raise ValueError(f'digital interface check failed: {iface["errors"][0]["detail"]}')
    else:
        v_bytes = read_file(src_root / 'src/project.v')
        lef_bytes = read_file(src_root / f'lef/{top}.lef')
        gds_path = src_root / f'gds/{top}.gds'
        gds_inspection = inspect_gds_top_cells(gds_path)
        iface = validate_analog_interface(
            shuttle=args.shuttle,
            expected_top=top,
            uses_vapwr=bool(info_res['uses_vapwr']),
            declared_analog_pins=int(info_res['declared_analog_pins']),
            verilog_stub=v_bytes.decode('utf-8', errors='replace'),
            lef_text=lef_bytes.decode('utf-8', errors='replace'),
            observed_gds_top_cell=gds_inspection['observed_top_cell'],
            gds_verification_status=gds_inspection['status'],
            declared_gds_top_arg=args.gds_top,
        )
        if not iface['ok']:
            raise ValueError(f'analog interface check failed: {iface["errors"][0]["detail"]}')
        gds_bytes = read_file(gds_path)
        tree['src/project.v'] = v_bytes
        tree[f'lef/{top}.lef'] = lef_bytes
        tree[f'gds/{top}.gds'] = gds_bytes

    preview_zip = pack(tree)
    design_sha = args.design_sha or git(src_root, 'rev-parse', 'HEAD').decode().strip()
    pins = shuttle_pin_summary(
        args.shuttle,
        flow=args.flow,
        tools_sha=args.tools_sha,
        action_sha=args.action_sha,
        def_sha256=(def_binding or {}).get('def_sha256'),
    )
    manifest = {
        'schema': 'prism.tt-chip-stage/v1',
        'state': 'preview_zip',
        'shuttle': args.shuttle,
        'pdk': prof['pdk'],
        'flow': args.flow,
        'top_module': top,
        'design_sha': commit_sha(design_sha),
        'shuttle_pins': pins,
        'info_check': info_res,
        'interface_check': iface,
        'files': file_hashes(tree),
        'preview_zip_sha256': sha256(preview_zip).hexdigest(),
        'github_verified': False,
        'pre_push_warnings': list(PRE_PUSH_SIDE_EFFECT_WARNINGS),
        'can_promote': False,
        'can_publish': False,
        'can_tapeout': False,
    }
    publish(out_dir, {
        'preview_sources.zip': preview_zip,
        'gds.yaml': tree['.github/workflows/gds.yaml'],
        'info.canonical.yaml': tree['info.yaml'],
        'stage.json': canonical(manifest),
    })
    return manifest


def chip_verify(args) -> dict[str, Any]:
    """Verify a `tt_submission` ZIP + official precheck XML + optional shuttle record offline."""
    prof = get_shuttle_profile(args.shuttle, flow=args.flow)
    zip_bytes = read_file(args.submission)
    zip_sha, files = _read_tt_zip(zip_bytes, expected_sha256=args.artifact_sha256)

    info_bytes = files.get('info.yaml')
    if not info_bytes:
        raise ValueError('submission archive missing info.yaml')
    info_doc = yaml.safe_load(info_bytes.decode('utf-8'))
    top = str(((info_doc or {}).get('project') or {}).get('top_module') or '')
    if args.top and top != args.top:
        raise ValueError(f'archive info.yaml top_module {top!r} differs from expected {args.top!r}')

    layout_chk = validate_archive_paths(list(files.keys()), top_module=top, flow=args.flow)
    if not layout_chk['ok']:
        raise ValueError(f'submission archive layout invalid: {layout_chk["errors"][0]["detail"]}')

    pdk_doc = parse_json(files['tt_submission/pdk.json'])
    if not isinstance(pdk_doc, dict) or pdk_doc.get('PDK') != prof['pdk']:
        raise ValueError(f'tt_submission/pdk.json mismatch: expected PDK={prof["pdk"]!r}')

    commit_doc = parse_json(files['tt_submission/commit_id.json'])
    commit_chk = validate_custom_gds_commit_id(
        commit_doc,
        expected_repo=args.repo,
        expected_submission_sha=args.submission_sha,
        expected_run_id=args.run_id,
        design_sha=args.design_sha,
        pr_merge_sha=args.pr_merge_sha,
    )
    if not commit_chk['ok']:
        raise ValueError(f'commit_id.json verification failed: {commit_chk["errors"][0]["detail"]}')

    prefix = f'tt_submission/{top}'
    mask_hashes = {
        'gds': sha256(files[f'{prefix}.gds']).hexdigest(),
        'oas': sha256(files[f'{prefix}.oas']).hexdigest(),
        'lef': sha256(files[f'{prefix}.lef']).hexdigest(),
        'verilog': sha256(files[f'{prefix}.v']).hexdigest(),
    }

    precheck_res = None
    if args.precheck_xml is not None:
        xml_text = read_file(args.precheck_xml).decode('utf-8')
        md_text = read_file(args.precheck_md).decode('utf-8') if args.precheck_md is not None else None
        # P0-03: NEVER backfill input_gds_sha256 from mask_hashes['gds']! Require independent precheck GDS hash.
        precheck_res = validate_precheck_xml(
            xml_text,
            shuttle=args.shuttle,
            tools_sha=args.tools_sha or prof['default_tools_sha'],
            action_sha=args.action_sha,
            exit_code=args.precheck_exit_code,
            input_gds_sha256=args.precheck_gds_sha256,
            expected_gds_sha256=mask_hashes['gds'],
            require_gds_binding=True,
            results_md_text=md_text,
        )
        if not precheck_res['ok']:
            raise ValueError(
                f'official precheck XML verification {precheck_res["status"]}: {precheck_res["errors"][0]["detail"]}'
            )

    shuttle_rec_res = None
    if args.shuttle_record is not None:
        if args.project_id is None or not args.shuttle_commit_sha:
            raise ValueError('--shuttle-record requires --project-id and --shuttle-commit-sha')
        s_doc = load_json(args.shuttle_record)
        shuttle_rec_res = validate_shuttle_recorded_commit_id(
            s_doc,
            expected_repo=args.repo,
            expected_submission_sha=args.submission_sha,
            expected_project_id=args.project_id,
            shuttle_commit_sha=args.shuttle_commit_sha,
            expected_run_id=args.run_id,
        )
        if not shuttle_rec_res['ok']:
            raise ValueError(f'shuttle record verification failed: {shuttle_rec_res["errors"][0]["detail"]}')
        state = 'shuttle_recorded'
    elif args.artifact_id is not None and args.artifact_sha256 is not None:
        state = 'official_actions_artifact'
    else:
        # P0-03: Never claim official_actions_artifact without verified Actions artifact_id + artifact_sha256.
        state = 'unverified_local_archive'

    bundle = build_tt_evidence_bundle(
        shuttle=args.shuttle,
        flow=args.flow,
        state=state,
        top_module=top,
        design_sha=args.design_sha,
        submission_sha=args.submission_sha,
        tools_sha=args.tools_sha or prof['default_tools_sha'],
        action_sha=args.action_sha,
        def_sha256=args.def_sha256,
        run_id=args.run_id,
        run_attempt=args.run_attempt,
        artifact_id=args.artifact_id,
        artifact_sha256=zip_sha,
        mask_hashes=mask_hashes,
        official_precheck=precheck_res,
        prism_extra_checks={'status': 'not_run', 'note': 'OASIS recheck / layer XOR / label match run separately'},
        shuttle_record=shuttle_rec_res,
    )
    bundle['archive_layout'] = layout_chk
    if args.output is not None:
        out_dir, _ = outside_git(args.output)
        publish(out_dir, {'tt_evidence.json': canonical(bundle)})
    return bundle
