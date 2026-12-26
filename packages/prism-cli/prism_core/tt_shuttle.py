"""Shuttle-pinned Tiny Tapeout intake, validation, and submission generation (P1-B).

Pure deterministic policy (`prism_core`):
- Never reuses SKY rules for IHP or GF shuttles; unsupported combinations fail closed.
- Validates official `info.yaml` v6 metadata, canonical `uses_vapwr` vs legacy `uses_3v3`
  conflicts, tile/DEF/3.3 V compatibility, digital standard ports, and analog/custom_gds
  cross-view consistency (YAML top == Verilog stub == LEF MACRO == GDS top cell).
- Tracks analog `ua[0..5]` declared, wired, and reserved counts separately.
"""
import re
from typing import Any

from . import dac_submission
from .canonical import commit_sha, digest, hex_digest

SHUTTLE_PROFILES: dict[str, dict[str, Any]] = {
    'ttsky26e': {
        'shuttle': 'ttsky26e',
        'foundry': 'SKY',
        'pdk': 'sky130A',
        'pdk_sha': dac_submission.ACTION_PDK,
        'yaml_version': 6,
        'supported_flows': ('digital', 'custom_gds'),
        'digital_tiles': ('1x1', '1x2', '2x2', '3x2', '4x2', '6x2', '8x2'),
        'analog_tiles': ('1x1', '1x2', '2x2'),
        'analog_3v3_tiles': ('1x2', '2x2'),
        'canonical_3v3_key': 'uses_vapwr',
        'legacy_3v3_key': 'uses_3v3',
        'analog_pins_max': 6,
        'analog_bus_width': 8,
        'power_pins_1v8': ('VGND', 'VDPWR'),
        'power_pins_3v3': ('VGND', 'VDPWR', 'VAPWR'),
        'default_action_sha': dac_submission.ACTION,
        'default_tools_sha': dac_submission.TOOLS,
        'precheck_revisions': {
            dac_submission.TOOLS: {
                'action_sha': dac_submission.ACTION,
                'checks': dac_submission.CHECKS,
                'label': 'ttsky26e-official-18',
            },
        },
        'templates': {
            'digital': {
                'repo': 'TinyTapeout/ttsky-verilog-template',
                'pinned_sha': '9b7c4c5441c83268b3e53596b471a4e92a3e2ab5',
            },
            'custom_gds': {
                'repo': 'TinyTapeout/ttsky-analog-template',
                'pinned_sha': 'd774a89a9a5ff415f9c220ef304ccd0ee45256cc',
            },
        },
    },
    'ttsky27a': {
        'shuttle': 'ttsky27a',
        'foundry': 'SKY',
        'pdk': 'sky130A',
        'pdk_sha': dac_submission.ACTION_PDK,
        'yaml_version': 6,
        'supported_flows': ('digital', 'custom_gds'),
        'digital_tiles': ('1x1', '1x2', '2x2', '3x2', '4x2', '6x2', '8x2'),
        'analog_tiles': ('1x1', '1x2', '2x2'),
        'analog_3v3_tiles': ('1x2', '2x2'),
        'canonical_3v3_key': 'uses_vapwr',
        'legacy_3v3_key': 'uses_3v3',
        'analog_pins_max': 6,
        'analog_bus_width': 8,
        'power_pins_1v8': ('VGND', 'VDPWR'),
        'power_pins_3v3': ('VGND', 'VDPWR', 'VAPWR'),
        'default_action_sha': dac_submission.PREVIEW_ACTION,
        'default_tools_sha': dac_submission.PREVIEW_TOOLS,
        'precheck_revisions': {
            dac_submission.PREVIEW_TOOLS: {
                'action_sha': dac_submission.PREVIEW_ACTION,
                'checks': (
                    *dac_submission.CHECKS[:dac_submission.CHECKS.index('Analog pin check')],
                    'Special CL check',
                    *dac_submission.CHECKS[dac_submission.CHECKS.index('Analog pin check'):],
                ),
                'label': 'ttsky27a-pinned-19',
            },
        },
        'templates': {
            'digital': {
                'repo': 'TinyTapeout/ttsky-verilog-template',
                'pinned_sha': '9b7c4c5441c83268b3e53596b471a4e92a3e2ab5',
            },
            'custom_gds': {
                'repo': 'TinyTapeout/ttsky-analog-template',
                'pinned_sha': 'd774a89a9a5ff415f9c220ef304ccd0ee45256cc',
            },
        },
    },
}

_TOP_MODULE_RE = re.compile(r'^tt_um_[a-z0-9_]{1,90}$')
_DIGITAL_PORTS: dict[str, tuple[str, int]] = {
    'ui_in': ('input', 8),
    'uo_out': ('output', 8),
    'uio_in': ('input', 8),
    'uio_out': ('output', 8),
    'uio_oe': ('output', 8),
    'ena': ('input', 1),
    'clk': ('input', 1),
    'rst_n': ('input', 1),
}

PRE_PUSH_SIDE_EFFECT_WARNINGS = (
    'Official Tiny Tapeout templates include push-triggered GitHub Actions workflows (gds.yaml) and GitHub Pages docs jobs.',
    'Review .github/workflows/* and repository visibility/Pages settings before any first git push.',
    'PRISM offline/free mode never pushes, enables Pages, dispatches Actions, submits to Tiny Tapeout, or triggers billing.',
)


def get_shuttle_profile(shuttle: str, *, pdk: str | None = None, flow: str | None = None) -> dict[str, Any]:
    """Return a pinned shuttle profile or fail closed for unsupported shuttle/PDK/flow combinations."""
    if not isinstance(shuttle, str) or shuttle not in SHUTTLE_PROFILES:
        low = str(shuttle or '').lower()
        if any(tok in low for tok in ('ihp', 'sg13', 'gf180', 'gf')):
            raise ValueError(
                f'unsupported shuttle profile {shuttle!r}: SKY rules are never reused for IHP/GF shuttles; '
                'pin an explicit shuttle profile with PDK/DEF/action/tools SHAs first'
            )
        raise ValueError(
            f'unsupported Tiny Tapeout shuttle {shuttle!r}; supported pinned shuttles: {sorted(SHUTTLE_PROFILES)}'
        )
    prof = SHUTTLE_PROFILES[shuttle]
    if pdk is not None and pdk != prof['pdk']:
        raise ValueError(f'PDK {pdk!r} does not match shuttle {shuttle!r} (expected {prof["pdk"]!r})')
    if flow is not None and flow not in prof['supported_flows']:
        raise ValueError(f'unsupported flow {flow!r} for shuttle {shuttle!r} (expected one of {prof["supported_flows"]})')
    return prof


def resolve_precheck_revision(shuttle: str, tools_sha: str, *, action_sha: str | None = None) -> dict[str, Any]:
    """Strictly resolve expected precheck check list for (shuttle, tools_sha). Rejects unknown or cross-shuttle pins."""
    prof = get_shuttle_profile(shuttle)
    rev = commit_sha(tools_sha)
    entry = prof['precheck_revisions'].get(rev)
    if entry is None:
        # Check whether this tools_sha belongs to a DIFFERENT shuttle so the error explains cross-shuttle reuse clearly.
        for other_name, other_prof in SHUTTLE_PROFILES.items():
            if other_name != shuttle and rev in other_prof['precheck_revisions']:
                raise ValueError(
                    f'shuttle_profile_mismatch: tools_sha {rev[:12]} belongs to {other_name}, not {shuttle}; '
                    'cross-shuttle precheck evidence cannot be reused'
                )
        raise ValueError(f'unknown precheck revision {rev} for shuttle {shuttle}')
    if action_sha is not None and commit_sha(action_sha) != entry['action_sha']:
        raise ValueError(
            f'action_sha {action_sha[:12]} does not match pinned action {entry["action_sha"][:12]} '
            f'for {shuttle} tools_sha {rev[:12]}'
        )
    return {
        'shuttle': shuttle,
        'tools_sha': rev,
        'action_sha': entry['action_sha'],
        'checks': entry['checks'],
        'label': entry['label'],
    }


def resolve_power_3v3_flags(project: dict[str, Any]) -> dict[str, Any]:
    """Resolve canonical `uses_vapwr` vs legacy `uses_3v3`, failing closed on contradictions."""
    has_vapwr = 'uses_vapwr' in project and project['uses_vapwr'] is not None
    has_3v3 = 'uses_3v3' in project and project['uses_3v3'] is not None
    val_vapwr = project.get('uses_vapwr')
    val_3v3 = project.get('uses_3v3')

    errors: list[dict[str, str]] = []
    warnings: list[str] = []

    if has_vapwr and type(val_vapwr) is not bool:
        errors.append({'code': 'invalid_uses_vapwr', 'detail': 'project.uses_vapwr must be a boolean'})
    if has_3v3 and type(val_3v3) is not bool:
        errors.append({'code': 'invalid_uses_3v3', 'detail': 'project.uses_3v3 must be a boolean'})

    if not errors and has_vapwr and has_3v3:
        if val_vapwr != val_3v3:
            errors.append({
                'code': 'conflicting_power_keys',
                'detail': f'contradictory dual power keys: uses_vapwr={val_vapwr} vs legacy uses_3v3={val_3v3}; normalize to uses_vapwr only',
            })
        else:
            errors.append({
                'code': 'duplicate_power_keys',
                'detail': 'both uses_vapwr and legacy uses_3v3 are set; remove legacy uses_3v3 and keep canonical uses_vapwr only',
            })

    uses_vapwr = False
    legacy_used = False
    if not errors:
        if has_vapwr:
            uses_vapwr = bool(val_vapwr)
        elif has_3v3:
            uses_vapwr = bool(val_3v3)
            legacy_used = True
            warnings.append('legacy key project.uses_3v3 detected; generated outputs will normalize to canonical project.uses_vapwr')

    return {
        'ok': len(errors) == 0,
        'uses_vapwr': uses_vapwr,
        'legacy_key_used': legacy_used,
        'canonical_key': 'uses_vapwr',
        'errors': errors,
        'warnings': warnings,
    }


def validate_tt_info_yaml(
    info_doc: dict[str, Any],
    *,
    shuttle: str,
    flow: str,
    docs_info_md: str | None = None,
    license_text: str | None = None,
    shuttle_registry_tops: set[str] | None = None,
    def_binding: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate Tiny Tapeout `info.yaml` v6 against a pinned shuttle profile."""
    prof = get_shuttle_profile(shuttle, flow=flow)
    errors: list[dict[str, str]] = []
    warnings: list[str] = []

    if not isinstance(info_doc, dict):
        raise ValueError('info.yaml must parse as a YAML mapping')
    if info_doc.get('yaml_version') != prof['yaml_version']:
        errors.append({
            'code': 'invalid_yaml_version',
            'detail': f'expected yaml_version: {prof["yaml_version"]} (got {info_doc.get("yaml_version")!r})',
        })

    project = info_doc.get('project')
    if not isinstance(project, dict):
        errors.append({'code': 'missing_project', 'detail': 'missing project mapping in info.yaml'})
        project = {}

    for req_str in ('title', 'author', 'language'):
        val = project.get(req_str)
        if not isinstance(val, str) or not val.strip():
            errors.append({'code': f'missing_{req_str}', 'detail': f'project.{req_str} must be a non-empty string'})

    clk_hz = project.get('clock_hz')
    if type(clk_hz) is not int or clk_hz < 0:
        errors.append({'code': 'invalid_clock_hz', 'detail': 'project.clock_hz must be a non-negative integer'})

    top = project.get('top_module')
    if not isinstance(top, str) or not _TOP_MODULE_RE.fullmatch(top):
        errors.append({
            'code': 'invalid_top_module',
            'detail': f'project.top_module must start with tt_um_ and match ^tt_um_[a-z0-9_]+$ (got {top!r})',
        })
        top = ''

    # Top module uniqueness within shuttle: never claim unique without checking shuttle registry!
    if not top:
        top_uniqueness = 'invalid'
    elif shuttle_registry_tops is None:
        top_uniqueness = 'unverified'
        warnings.append('top_module uniqueness within shuttle was not checked against a shuttle registry (status: unverified)')
    elif top in shuttle_registry_tops:
        top_uniqueness = 'collision'
        errors.append({'code': 'top_module_collision', 'detail': f'top_module {top!r} already exists in shuttle {shuttle}'})
    else:
        top_uniqueness = 'unique'

    tiles = project.get('tiles')
    allowed_tiles = prof['digital_tiles'] if flow == 'digital' else prof['analog_tiles']
    if not isinstance(tiles, str) or tiles not in allowed_tiles:
        errors.append({
            'code': 'unsupported_tile_size',
            'detail': f'tiles={tiles!r} is not in shuttle {shuttle} {flow} allowed table {list(allowed_tiles)}',
        })

    power = resolve_power_3v3_flags(project)
    errors.extend(power['errors'])
    warnings.extend(power['warnings'])
    uses_vapwr = power['uses_vapwr']

    if uses_vapwr:
        if flow != 'custom_gds':
            errors.append({'code': 'vapwr_requires_analog_flow', 'detail': 'uses_vapwr=true requires analog/custom_gds flow'})
        elif tiles not in prof['analog_3v3_tiles']:
            errors.append({
                'code': 'tile_not_3v3_capable',
                'detail': f'tiles={tiles!r} is not in shuttle {shuttle} 3.3 V allowed table {list(prof["analog_3v3_tiles"])}',
            })
        if def_binding is None:
            errors.append({
                'code': 'missing_3v3_def_binding',
                'detail': 'uses_vapwr=true requires explicit pinned 3.3 V DEF binding (def_sha256, tiles, supports_3v3=true, VAPWR rail)',
            })
        else:
            if def_binding.get('tiles') != tiles:
                errors.append({'code': 'def_tile_mismatch', 'detail': f'DEF tiles {def_binding.get("tiles")!r} != project.tiles {tiles!r}'})
            if def_binding.get('supports_3v3') is not True:
                errors.append({'code': 'def_no_3v3_support', 'detail': 'bound DEF template does not support 3.3 V (VAPWR)'})
            def_rails = set(def_binding.get('power_rails') or ())
            if 'VAPWR' not in def_rails:
                errors.append({'code': 'def_missing_vapwr_rail', 'detail': 'bound 3.3 V DEF does not declare VAPWR power rail'})
            try:
                hex_digest(def_binding.get('def_sha256'), 'def_sha256')
            except ValueError as exc:
                errors.append({'code': 'invalid_def_sha256', 'detail': str(exc)})
    elif def_binding is not None:
        if def_binding.get('tiles') != tiles:
            errors.append({'code': 'def_tile_mismatch', 'detail': f'DEF tiles {def_binding.get("tiles")!r} != project.tiles {tiles!r}'})
        try:
            hex_digest(def_binding.get('def_sha256'), 'def_sha256')
        except ValueError as exc:
            errors.append({'code': 'invalid_def_sha256', 'detail': str(exc)})

    # Source files
    src_files = project.get('source_files')
    if flow == 'digital':
        if not isinstance(src_files, list) or not src_files or not all(isinstance(s, str) and s.strip() for s in src_files):
            errors.append({'code': 'missing_source_files', 'detail': 'digital project.source_files must be a non-empty list of paths'})
    else:
        if src_files is not None and (not isinstance(src_files, list) or not all(isinstance(s, str) and s.strip() for s in src_files)):
            errors.append({'code': 'invalid_source_files', 'detail': 'project.source_files must be a list of strings'})

    # Analog pins count
    analog_pins = project.get('analog_pins', 0)
    if flow == 'digital':
        if analog_pins not in (0, None):
            errors.append({'code': 'analog_pins_in_digital', 'detail': 'digital flow must not declare non-zero analog_pins'})
        declared_analog = 0
    else:
        if type(analog_pins) is not int or not 0 <= analog_pins <= prof['analog_pins_max']:
            errors.append({
                'code': 'invalid_analog_pins',
                'detail': f'project.analog_pins must be an integer in 0..{prof["analog_pins_max"]} (got {analog_pins!r})',
            })
            declared_analog = 0
        else:
            declared_analog = analog_pins

    # Pinout mapping
    pinout = info_doc.get('pinout')
    if not isinstance(pinout, dict):
        errors.append({'code': 'missing_pinout', 'detail': 'missing pinout mapping in info.yaml'})
        pinout = {}
    else:
        for bank in ('ui', 'uo', 'uio'):
            for idx in range(8):
                key = f'{bank}[{idx}]'
                if key not in pinout or not isinstance(pinout[key], str):
                    errors.append({'code': 'missing_pinout_entry', 'detail': f'pinout missing string key {key!r}'})
        if flow == 'custom_gds':
            # Validate ua[0..5] declarations match declared_analog count
            non_empty_ua: list[int] = []
            for idx in range(prof['analog_bus_width']):
                key = f'ua[{idx}]'
                if key in pinout and isinstance(pinout[key], str) and pinout[key].strip():
                    if idx >= prof['analog_pins_max']:
                        errors.append({
                            'code': 'ua_index_out_of_usable_range',
                            'detail': f'pinout declares {key}, which exceeds usable ua[0]..ua[{prof["analog_pins_max"] - 1}]',
                        })
                    else:
                        non_empty_ua.append(idx)
            if non_empty_ua and max(non_empty_ua) >= declared_analog:
                errors.append({
                    'code': 'pinout_exceeds_analog_pins',
                    'detail': f'pinout uses ua[{max(non_empty_ua)}] but project.analog_pins={declared_analog} (only ua[0]..ua[{declared_analog - 1}] permitted)',
                })

    if docs_info_md is not None and not docs_info_md.strip():
        errors.append({'code': 'empty_docs_info', 'detail': 'docs/info.md must be non-empty'})
    if license_text is not None and not license_text.strip():
        errors.append({'code': 'empty_license', 'detail': 'LICENSE must be non-empty'})

    return {
        'schema': 'prism.tt-info-check/v1',
        'ok': len(errors) == 0,
        'shuttle': shuttle,
        'pdk': prof['pdk'],
        'flow': flow,
        'top_module': top,
        'top_uniqueness': top_uniqueness,
        'tiles': tiles if isinstance(tiles, str) else '',
        'uses_vapwr': uses_vapwr,
        'legacy_power_key_used': power['legacy_key_used'],
        'declared_analog_pins': declared_analog,
        'errors': errors,
        'warnings': warnings,
    }


def _strip_verilog_comments(src: str) -> str:
    no_block = re.sub(r'/\*.*?\*/', ' ', src, flags=re.DOTALL)
    return re.sub(r'//[^\n]*', '', no_block)


def _extract_verilog_module_and_ports(verilog_src: str) -> tuple[str | None, dict[str, tuple[str, int]]]:
    clean = _strip_verilog_comments(verilog_src)
    m = re.search(r'\bmodule\s+([A-Za-z_][A-Za-z0-9_$]*)\s*(?:#\s*\([^)]*\)\s*)?\((.*?)\)\s*;', clean, flags=re.DOTALL)
    if not m:
        return None, {}
    mod_name = m.group(1)
    header = m.group(2)
    ports: dict[str, tuple[str, int]] = {}
    body_end = clean.find('endmodule', m.end())
    body = clean[m.end():body_end] if body_end != -1 else clean[m.end():]
    ansi_re = re.compile(
        r'^\s*(input|output|inout)\s+(?:(?:wire|reg|logic|signed)\s+)*(?:\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*)?([A-Za-z_][A-Za-z0-9_$]*)\s*$'
    )
    # 1. Parse ANSI-style port declarations separated by commas inside module (...)
    for item in header.split(','):
        am = ansi_re.match(item)
        if am:
            direction, msb, lsb, pname = am.groups()
            width = abs(int(msb) - int(lsb)) + 1 if msb is not None and lsb is not None else 1
            ports[pname] = (direction, width)
    # 2. Parse non-ANSI port declarations inside module body separated by semicolons
    non_ansi_re = re.compile(
        r'^\s*(input|output|inout)\s+(?:(?:wire|reg|logic|signed)\s+)*(?:\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*)?(.+?)\s*$',
        flags=re.DOTALL,
    )
    for stmt in body.split(';'):
        nm = non_ansi_re.match(stmt)
        if not nm:
            continue
        direction, msb, lsb, names_raw = nm.groups()
        width = abs(int(msb) - int(lsb)) + 1 if msb is not None and lsb is not None else 1
        for tok in names_raw.split(','):
            pname = tok.strip()
            if pname and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_$]*', pname):
                ports[pname] = (direction, width)
    return mod_name, ports


def validate_digital_verilog(verilog_src: str, *, expected_top: str) -> dict[str, Any]:
    """Verify digital Tiny Tapeout top module name and standard 8-bit ui/uo/uio + ena/clk/rst_n ports."""
    mod_name, ports = _extract_verilog_module_and_ports(verilog_src)
    errors: list[dict[str, str]] = []
    if mod_name is None:
        errors.append({'code': 'missing_verilog_module', 'detail': 'no Verilog module header found'})
    elif mod_name != expected_top:
        errors.append({'code': 'verilog_top_mismatch', 'detail': f'Verilog module {mod_name!r} != info.yaml top_module {expected_top!r}'})

    for pname, (want_dir, want_w) in _DIGITAL_PORTS.items():
        if pname not in ports:
            errors.append({'code': 'missing_tt_port', 'detail': f'missing standard TT digital port {pname}'})
        else:
            got_dir, got_w = ports[pname]
            if got_dir != want_dir or got_w != want_w:
                errors.append({
                    'code': 'port_signature_mismatch',
                    'detail': f'port {pname}: expected {want_dir}[{want_w}], got {got_dir}[{got_w}]',
                })

    return {
        'schema': 'prism.tt-digital-interface/v1',
        'ok': len(errors) == 0,
        'module_name': mod_name or '',
        'ports_found': sorted(ports.keys()),
        'errors': errors,
    }


def _extract_lef_macro_and_pins(lef_src: str) -> tuple[str | None, set[str]]:
    macro_m = re.search(r'^\s*MACRO\s+([A-Za-z_][A-Za-z0-9_]*)\b', lef_src, flags=re.MULTILINE)
    macro_name = macro_m.group(1) if macro_m else None
    pins = set(re.findall(r'^\s*PIN\s+([A-Za-z_][A-Za-z0-9_\[\]]*)', lef_src, flags=re.MULTILINE))
    return macro_name, pins


def validate_analog_interface(
    *,
    shuttle: str,
    expected_top: str,
    uses_vapwr: bool,
    declared_analog_pins: int,
    verilog_stub: str,
    lef_text: str,
    gds_top_cell: str | None = None,
    observed_gds_top_cell: str | None = None,
    gds_verification_status: str | None = None,
    declared_gds_top_arg: str | None = None,
    wired_ua_indices: list[int] | tuple[int, ...] | None = None,
    reserved_analog_pins: int | None = None,
) -> dict[str, Any]:
    """Cross-verify analog/custom_gds YAML top, Verilog stub, LEF MACRO, observed GDS top cell, power pins, and ua[0..5]."""
    prof = get_shuttle_profile(shuttle, flow='custom_gds')
    errors: list[dict[str, str]] = []

    mod_name, v_ports = _extract_verilog_module_and_ports(verilog_stub)
    lef_macro, lef_pins = _extract_lef_macro_and_pins(lef_text)

    if mod_name != expected_top:
        errors.append({'code': 'verilog_top_mismatch', 'detail': f'src/project.v module {mod_name!r} != {expected_top!r}'})
    if lef_macro != expected_top:
        errors.append({'code': 'lef_macro_mismatch', 'detail': f'LEF MACRO {lef_macro!r} != {expected_top!r}'})

    # P0-05: Separate declared top module from actually observed GDS top cell; never synthesize GDS verification!
    if gds_verification_status is not None:
        eff_gds_status = gds_verification_status
        eff_observed = observed_gds_top_cell
        if eff_gds_status == 'MISSING':
            errors.append({'code': 'missing_gds_file', 'detail': f'required GDS file gds/{expected_top}.gds is missing'})
        elif eff_gds_status == 'INVALID':
            errors.append({'code': 'invalid_gds_file', 'detail': f'GDS file gds/{expected_top}.gds is empty or invalid GDSII binary'})
        elif eff_gds_status == 'AMBIGUOUS':
            errors.append({'code': 'ambiguous_gds_top_cell', 'detail': f'GDS file has multiple top cells; expected single top cell {expected_top!r}'})
        elif eff_observed != expected_top:
            eff_gds_status = 'MISMATCH'
            errors.append({'code': 'gds_top_mismatch', 'detail': f'observed GDS top cell {eff_observed!r} != {expected_top!r}'})
        if declared_gds_top_arg is not None and eff_observed is not None and declared_gds_top_arg != eff_observed:
            errors.append({
                'code': 'declared_gds_top_mismatch',
                'detail': f'--gds-top {declared_gds_top_arg!r} disagrees with observed GDS top cell {eff_observed!r}',
            })
        gds_verified = (eff_gds_status == 'VERIFIED' and eff_observed == expected_top and not any(
            e['code'] in ('missing_gds_file', 'invalid_gds_file', 'ambiguous_gds_top_cell', 'gds_top_mismatch', 'declared_gds_top_mismatch')
            for e in errors
        ))
    else:
        if not gds_top_cell:
            eff_gds_status = 'MISSING'
            eff_observed = None
            gds_verified = False
            errors.append({'code': 'missing_gds_file', 'detail': f'required GDS top cell missing for {expected_top!r}'})
        elif gds_top_cell != expected_top:
            eff_gds_status = 'MISMATCH'
            eff_observed = gds_top_cell
            gds_verified = False
            errors.append({'code': 'gds_top_mismatch', 'detail': f'GDS top cell {gds_top_cell!r} != {expected_top!r}'})
        else:
            eff_gds_status = 'VERIFIED'
            eff_observed = gds_top_cell
            gds_verified = True

    # Digital control ports must still exist on the TT analog wrapper stub
    for pname, (want_dir, want_w) in _DIGITAL_PORTS.items():
        if pname not in v_ports:
            errors.append({'code': 'missing_stub_port', 'detail': f'analog stub missing standard port {pname}'})
        elif v_ports[pname] != (want_dir, want_w):
            got_dir, got_w = v_ports[pname]
            errors.append({'code': 'stub_port_mismatch', 'detail': f'stub port {pname}: expected {want_dir}[{want_w}], got {got_dir}[{got_w}]'})

    # Power pins (VGND, VDPWR, and VAPWR iff uses_vapwr)
    required_power = set(prof['power_pins_3v3'] if uses_vapwr else prof['power_pins_1v8'])
    for pwr in sorted(required_power):
        if pwr not in v_ports:
            errors.append({'code': 'missing_verilog_power_pin', 'detail': f'src/project.v missing required power pin {pwr}'})
        if pwr not in lef_pins:
            errors.append({'code': 'missing_lef_power_pin', 'detail': f'LEF missing required power pin {pwr}'})
    if not uses_vapwr:
        if 'VAPWR' in v_ports or 'VAPWR' in lef_pins:
            errors.append({'code': 'unexpected_vapwr_pin', 'detail': 'VAPWR pin present while uses_vapwr is false'})

    # Analog ua[7:0] bus & ua[0..declared-1] pin validation
    if 'ua' not in v_ports or v_ports['ua'][1] != prof['analog_bus_width']:
        errors.append({'code': 'missing_ua_bus', 'detail': f'src/project.v must declare inout [{prof["analog_bus_width"] - 1}:0] ua'})

    # Infer wired ua pins from LEF if caller did not supply an explicit wired list
    lef_ua_indices = sorted(
        int(m.group(1))
        for pin in lef_pins
        for m in [re.fullmatch(r'ua\[(\d+)\]', pin)]
        if m is not None
    )
    eff_wired = sorted(set(wired_ua_indices)) if wired_ua_indices is not None else lef_ua_indices
    eff_reserved = declared_analog_pins if reserved_analog_pins is None else int(reserved_analog_pins)

    if not 0 <= declared_analog_pins <= prof['analog_pins_max']:
        errors.append({'code': 'declared_analog_out_of_range', 'detail': f'declared_analog_pins={declared_analog_pins} outside 0..{prof["analog_pins_max"]}'})
    if eff_reserved < declared_analog_pins or eff_reserved > prof['analog_pins_max']:
        errors.append({
            'code': 'reserved_analog_mismatch',
            'detail': f'reserved_analog_pins={eff_reserved} must be >= declared ({declared_analog_pins}) and <= {prof["analog_pins_max"]}',
        })

    for idx in eff_wired:
        if idx < 0 or idx >= prof['analog_pins_max']:
            errors.append({'code': 'ua_pin_out_of_range', 'detail': f'wired ua[{idx}] exceeds usable ua[0]..ua[{prof["analog_pins_max"] - 1}]'})
        elif idx >= declared_analog_pins:
            errors.append({
                'code': 'ua_pin_exceeds_declared',
                'detail': f'wired ua[{idx}] exceeds declared analog_pins={declared_analog_pins} (only ua[0]..ua[{declared_analog_pins - 1}] permitted)',
            })
    if eff_wired and eff_wired != list(range(len(eff_wired))):
        errors.append({
            'code': 'non_contiguous_ua_pins',
            'detail': f'wired analog pins {eff_wired} must start from ua[0] contiguously without gaps',
        })

    return {
        'schema': 'prism.tt-analog-interface/v1',
        'ok': len(errors) == 0,
        'shuttle': shuttle,
        'top_module': expected_top,
        'declared_top_module': expected_top,
        'verilog_module': mod_name or '',
        'lef_macro': lef_macro or '',
        'gds_top_cell': eff_observed or '',
        'observed_gds_top_cell': eff_observed,
        'gds_verification_status': eff_gds_status,
        'gds_verified': gds_verified,
        'uses_vapwr': uses_vapwr,
        'analog_pins': {
            'declared': declared_analog_pins,
            'wired_indices': eff_wired,
            'wired_count': len(eff_wired),
            'reserved': eff_reserved,
            'max_usable': prof['analog_pins_max'],
        },
        'errors': errors,
    }


def normalize_info_yaml_doc(info_doc: dict[str, Any], *, shuttle: str, flow: str) -> dict[str, Any]:
    """Normalize `info.yaml` mapping to canonical v6 form using `uses_vapwr` (never emitting legacy `uses_3v3`)."""
    prof = get_shuttle_profile(shuttle, flow=flow)
    proj = dict(info_doc.get('project') or {})
    pwr = resolve_power_3v3_flags(proj)
    if not pwr['ok']:
        raise ValueError(pwr['errors'][0]['detail'])
    proj.pop('uses_3v3', None)
    if flow == 'custom_gds' or pwr['uses_vapwr']:
        proj['uses_vapwr'] = pwr['uses_vapwr']
    return {
        'yaml_version': prof['yaml_version'],
        'project': proj,
        'pinout': dict(info_doc.get('pinout') or {}),
    }


def render_tt_workflow_yaml(
    *,
    shuttle: str,
    flow: str,
    top_module: str,
    action_sha: str | None = None,
    tools_sha: str | None = None,
    checkout_sha: str = 'de0fac2e4500dabe0009e67214ff5f5447ce83dd',
) -> bytes:
    """Generate a pinned Tiny Tapeout GitHub Actions workflow (`workflow_dispatch` only, no auto-push trigger)."""
    prof = get_shuttle_profile(shuttle, flow=flow)
    eff_tools = commit_sha(tools_sha or prof['default_tools_sha'])
    rev = resolve_precheck_revision(shuttle, eff_tools, action_sha=action_sha)
    eff_action = rev['action_sha']
    if not _TOP_MODULE_RE.fullmatch(top_module):
        raise ValueError(f'invalid Tiny Tapeout top_module: {top_module!r}')
    if flow == 'custom_gds':
        return f"""name: PRISM TT {shuttle} custom_gds ({top_module})
on: workflow_dispatch
permissions:
  contents: read

jobs:
  gds:
    runs-on: ubuntu-24.04
    steps:
      - name: Checkout sources
        uses: actions/checkout@{checkout_sha}
        with:
          persist-credentials: false
      - name: Build tt_submission
        uses: TinyTapeout/tt-gds-action/custom_gds@{eff_action}
        with:
          pdk: {prof['pdk']}
          top_module: {top_module}
          gds_path: gds/{top_module}.gds
          lef_path: lef/{top_module}.lef
          verilog_path: src/project.v
          tools-ref: {eff_tools}
  precheck:
    needs: gds
    runs-on: ubuntu-24.04
    steps:
      - name: Check tt_submission
        uses: TinyTapeout/tt-gds-action/precheck@{eff_action}
        with:
          tools-ref: {eff_tools}
""".encode('utf-8')
    return f"""name: PRISM TT {shuttle} digital ({top_module})
on: workflow_dispatch
permissions:
  contents: read

jobs:
  gds:
    runs-on: ubuntu-24.04
    steps:
      - name: Checkout sources
        uses: actions/checkout@{checkout_sha}
        with:
          persist-credentials: false
      - name: Build tt_submission
        uses: TinyTapeout/tt-gds-action@{eff_action}
        with:
          pdk: {prof['pdk']}
          tools-ref: {eff_tools}
  precheck:
    needs: gds
    runs-on: ubuntu-24.04
    steps:
      - name: Check tt_submission
        uses: TinyTapeout/tt-gds-action/precheck@{eff_action}
        with:
          tools-ref: {eff_tools}
""".encode('utf-8')


def shuttle_pin_summary(shuttle: str, *, flow: str, tools_sha: str | None = None, action_sha: str | None = None, def_sha256: str | None = None) -> dict[str, Any]:
    prof = get_shuttle_profile(shuttle, flow=flow)
    rev = resolve_precheck_revision(shuttle, tools_sha or prof['default_tools_sha'], action_sha=action_sha)
    out = {
        'shuttle': shuttle,
        'foundry': prof['foundry'],
        'pdk': prof['pdk'],
        'pdk_sha': prof['pdk_sha'],
        'flow': flow,
        'template_repo': prof['templates'][flow]['repo'],
        'template_sha': prof['templates'][flow]['pinned_sha'],
        'action_sha': rev['action_sha'],
        'tools_sha': rev['tools_sha'],
        'precheck_label': rev['label'],
        'expected_check_count': len(rev['checks']),
        **({'def_sha256': hex_digest(def_sha256, 'def_sha256')} if def_sha256 else {}),
    }
    out['pin_sha256'] = digest(out)
    return out


def shuttle_adapter_metadata(
    shuttle: str,
    *,
    flow: str = 'custom_gds',
    def_sha256: str | None = None,
    def_area_um2_scaled: int | None = None,
    def_area_scale: int = 10_000,
    uses_vapwr: bool = False,
) -> dict[str, Any]:
    """Emit canonical Shuttle Adapter metadata + SHA-256 for IntentSpec & governance provenance (Round 2 #8)."""
    prof = get_shuttle_profile(shuttle, flow=flow)
    out: dict[str, Any] = {
        'schema': 'prism.shuttle-adapter/v1',
        'shuttle_id': shuttle,
        'foundry': prof['foundry'],
        'pdk_id': prof['pdk'],
        'pdk_sha': prof['pdk_sha'],
        'flow': flow,
        'power_rails': list(prof['power_pins_3v3'] if uses_vapwr else prof['power_pins_1v8']),
        'analog_pins_max': int(prof['analog_pins_max']),
        'allowed_tiles': list(prof['digital_tiles'] if flow == 'digital' else prof['analog_tiles']),
        'allowed_3v3_tiles': list(prof['analog_3v3_tiles']),
        'canonical_3v3_key': prof['canonical_3v3_key'],
        'uses_vapwr': bool(uses_vapwr),
        **({'def_sha256': hex_digest(def_sha256, 'def_sha256')} if def_sha256 else {}),
        **({'def_area_um2_scaled': int(def_area_um2_scaled), 'def_area_scale': int(def_area_scale)}
           if def_area_um2_scaled is not None else {}),
    }
    out['adapter_sha256'] = digest(out)
    return out
