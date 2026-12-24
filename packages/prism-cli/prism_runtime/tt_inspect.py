"""Remeasure immutable DAC inputs offline. No origin, CI or approval authority."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from adapters import tt_layout, tt_ports
from adapters.undine import dac
from prism_core import dac_physical as mask_policy, dac_submission as policy, dac_test, hg2
from prism_core.canonical import canonical
from . import dac_lvs, dac_physical, tt_density, tt_test
from .dac_tile import verify_spec
from .documents import file_hashes, load_json, parse_json, parse_quantities, publish, read_file, safe_path
from .scaffold import TEMPLATES, outside_git
from .tt_archive import reference, submission, verify_payload
from .tt_assets import pinned_files, stage, unchanged


@dataclass(frozen=True)
class Toolchain:
    python: Path
    magic: Path
    tools: Path
    pdk_root: Path
    klayout_deb: Path


def checks(xml, kind='stream', revision=policy.TOOLS):
    # A failed inspection publishes no files. Keep enough context to distinguish
    # incomplete checks from malformed tool metadata without printing the XML.
    label = f'{kind} precheck XML {sha256(xml).hexdigest()}'
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError(f'{label}: invalid XML') from exc
    if (root.tag != 'testsuites' or root.attrib or len(root) != 1 or root[0].tag != 'testsuite'
            or root[0].attrib != {'name': 'Tiny Tapeout Prechecks'}):
        raise ValueError(f'{label}: invalid suite')
    if any(t.strip() for t in root.itertext()):
        raise ValueError(f'{label}: unexpected report text')
    names, negative_durations = [], []
    for i, node in enumerate(root[0], 1):
        if node.tag != 'testcase' or len(node):
            raise ValueError(f'{label}: failed, skipped or malformed check {i}')
        if set(node.attrib) != {'name', 'time'}:
            raise ValueError(f'{label}: unexpected attributes on check {i}')
        # Upstream rounds a wall-clock difference. A clock step can make this
        # negative even though the check completed. Preserve the original XML.
        duration = node.attrib['time']
        if not re.fullmatch(r'-?[0-9]+(\.[0-9]+)?', duration):
            raise ValueError(f'{label}: invalid duration on check {i}')
        if duration.startswith('-'):
            negative_durations.append(node.attrib['name'])
        names.append(node.attrib['name'])
    try:
        policy.validate_precheck(names, revision)
    except ValueError as exc:
        raise ValueError(f'{label}: {exc}') from exc
    return {'checks': names, 'negative_duration_checks': negative_durations}


def command(step, argv, cwd, env, *, payload=None):
    result = subprocess.run(argv, cwd=cwd, env=env, input=payload, stdin=subprocess.DEVNULL if payload is None else None,
                            timeout=240, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise ValueError(f'{step} failed (exit {result.returncode})')
    return result.stdout


def convert(deb, folder, env, gds, oas):
    if deb.is_symlink() or not deb.is_file() or deb.stat().st_size != 66174790:
        raise ValueError('expected Tiny Tapeout KLayout 0.30.12 for Ubuntu 24.04 amd64')
    data = deb.read_bytes()
    if sha256(data).hexdigest() != policy.CONVERTER_SHA256:
        raise ValueError('wrong KLayout distribution SHA-256')
    command('KLayout unpack', ['/usr/bin/dpkg-deb', '-x', '-', 'converter'], folder, env, payload=data)
    usr = folder/'converter/usr'
    command('strm2oas', [usr/'bin/strm2oas', gds, oas], folder,
            {**env, 'LD_LIBRARY_PATH': str(usr/'lib/klayout')})
    return read_file(oas)


def precheck(kind, folder, python, env, tools, files, top, revision):
    """Never read a pre-existing result or run code from the input archive."""
    folder.mkdir()
    stage(folder/'tt', tools)
    cwd = folder/'tt/precheck'
    (cwd/'reports').mkdir()
    payload = folder/'payload'
    publish(payload, files)
    try:
        command(f'{kind} precheck', [python, '-Bs', 'precheck.py', '--gds', payload/f'{top}.{kind}',
                                      '--tech', 'sky130A'], cwd, env)
    except ValueError as exc:
        report = safe_path(cwd, 'reports/results.xml')
        if report.exists():
            try:
                root = ET.fromstring(read_file(report))
            except ET.ParseError:
                raise exc from None
            failed = [case.get('name') for case in root.iter('testcase') if len(case)]
            known = [name for name in policy.CHECKS if name in failed]
            if known:
                raise ValueError(f'{kind} precheck failed: {", ".join(known)}') from exc
        raise
    unchanged(payload, files)
    unchanged(folder/'tt', tools)
    xml = read_file(safe_path(cwd, 'reports/results.xml'))
    return checks(xml, kind, revision), xml


def port_test(folder, env, spec, files):
    # Only engine bytes are executed. The WASM filesystem contains just this fresh directory.
    if ':' in str(folder):
        raise ValueError('invalid Yosys mount path')
    data, inputs = tt_test.prepare(spec, files)
    folder.mkdir()
    stage(folder, inputs)
    log = command('DAC interface proof', ['yowasp-yosys', '-Q', '-T', '-s', 'ports.ys'], folder,
                  {**env, 'YOWASP_MOUNT': '/='+str(folder)})
    unchanged(folder, inputs)
    observed = tt_ports.observe(log, load_json(safe_path(folder, 'ports.json')), spec['interface']['top'])
    return data, {**observed, 'test_sha256': sha256(data).hexdigest(),
                  'verilog_sha256': sha256(inputs['project.v']).hexdigest()}


def inspect_streams(paths, spec, sources, archive, revision, *, expected_pdk=None):
    if not paths.python.is_absolute() or not paths.python.is_file():
        raise ValueError('expected absolute path to trusted precheck interpreter')
    top = spec['interface']['top']
    pdk = paths.pdk_root.resolve(strict=True)
    identity = pdk/'sky130A/.config/nodeinfo.json'
    pin = load_json(identity)['commit']['open_pdks']
    if pin not in (policy.ACTION_PDK, load_json(dac.VIEWS/'undine.lock')['pdk_pin']['commit']):
        raise ValueError('unknown SKY130A precheck PDK')
    if revision == policy.PREVIEW_TOOLS and pin != policy.ACTION_PDK:
        raise ValueError('27a preview requires the SKY130A Action PDK')
    if expected_pdk is not None and pin != expected_pdk:
        raise ValueError('different precheck target PDK')
    decks = pinned_files(pdk, pin)
    density_path = 'sky130A/'+tt_density.DECK
    decks[density_path] = read_file(safe_path(pdk, density_path))
    tools = pinned_files(paths.tools, revision)
    def_sha = sha256(tools['tech/sky130A/def/analog/tt_analog_1x2.def']).hexdigest()
    if def_sha != spec['def_sha256']:
        raise ValueError('precheck DEF differs from the frozen DAC interface')
    if not paths.magic.is_absolute() or paths.magic.name != 'magic' or not paths.magic.is_file():
        raise ValueError('expected absolute path to trusted magic executable')
    prefix = 'tt_submission/' + top
    files = {'info.yaml': sources['info.yaml'], **{f'{top}.{k}': sources[f'{prefix}.{k}']
                                                    for k in ('v', 'gds', 'lef')}}
    with TemporaryDirectory(prefix='prism-tt-') as tmp:
        folder = Path(tmp).resolve()
        stage(folder/'pdk', decks)
        env = {'HOME': tmp, 'TMPDIR': tmp, 'LANG': 'C.UTF-8', 'QT_QPA_PLATFORM': 'offscreen',
               'PATH': f'{paths.python.parent}:{paths.magic.parent}:/usr/bin:/bin',
               'PDK': 'sky130A', 'PDK_ROOT': str(folder/'pdk')}
        if (which('magic', path=env['PATH']) != str(paths.magic)
                or not all(which(name, path=env['PATH']) for name in ('klayout', 'yowasp-yosys'))):
            raise ValueError('missing or shadowed precheck tool')
        gds, oas = folder/(top+'.gds'), folder/(top+'.oas')
        gds.write_bytes(files[gds.name])
        converted = convert(paths.klayout_deb, folder, env, gds, oas)
        if archive is not None and archive[prefix+'.oas'] != converted:
            raise ValueError('submitted OASIS differs from deterministic strm2oas output')
        geometry = parse_json(command('stream comparison', [paths.python, '-IB', tt_layout.__file__, gds, oas],
                                      folder, env))
        policy.validate_comparison(geometry, top, spec['die_nm'])
        if read_file(gds) != files[gds.name] or read_file(oas) != converted:
            raise ValueError('stream changed during comparison')
        mask = dac_physical.measure(folder/'mask', paths.magic, folder/'pdk', pin, files[gds.name])
        hashes = file_hashes(sources | {prefix+'.oas': converted})
        inputs = {k: hashes[v] for k, v in policy.submission_paths(top).items() if v in hashes}
        kit, test = port_test(folder/'ports', env, spec, inputs)
        exports = {oas.name: converted, 'test.zip': kit}
        results = {}
        for kind in ('gds', 'oas'):
            name = top+'.'+kind
            inputs = {k: v for k, v in (files | {oas.name: converted}).items()
                      if k in ('info.yaml', top+'.v', top+'.lef', name)}
            clear_area = tt_density.measure(folder/('density-'+kind), folder/'pdk/sky130A', env, top, kind, inputs[name])
            report, xml = precheck(kind, folder/kind, paths.python, env, tools, inputs, top, revision)
            exports[kind+'.xml'] = xml
            results[kind] = {'sha256': sha256(inputs[name]).hexdigest(), **report,
                             'clear_area': clear_area, 'xml_sha256': sha256(xml).hexdigest()}
        unchanged(folder/'pdk', decks)
    measured = {'sources': file_hashes(sources), 'mask': mask, 'geometry': geometry, 'test': test,
                'precheck': results, 'tools_commit': revision, 'tool_files': file_hashes(tools),
                'action_recipe': policy.PREVIEW_ACTION if revision == policy.PREVIEW_TOOLS else policy.ACTION,
                'def_sha256': def_sha, 'converter_sha256': policy.CONVERTER_SHA256,
                'pdk': pin, 'pdk_files': file_hashes(decks), 'action_pdk_matches': pin == policy.ACTION_PDK}
    return measured, exports


def recheck_submission(data, candidate, spec, paths: Toolchain):
    """Independently regenerate physical and digital observations from the submitted bytes.

    Only a trusted caller supplies the candidate, frozen contract and tool paths. Neither
    a saved inspection nor a caller-provided XML is accepted. No receipt is issued here.
    """
    verify_spec(spec)
    top = spec['interface']['top']
    archive = verify_payload(data, candidate, top)
    target = candidate['target']
    policy.require_recipe(target)
    sources = {key: archive[key] for key in policy.source_paths(top).values()}
    measured, _ = inspect_streams(paths, spec, sources, archive, target['tools_sha'], expected_pdk=target['pdk_sha'])
    facts = policy.stream_facts(measured, top)
    files = candidate['files']
    policy.stream_audit(facts, spec, files, target=target)
    mask_policy.bind(measured['mask'], files['gds'], target['pdk_sha'], candidate=candidate)
    dac_test.interface(measured['test'], spec, files)
    return {'inspection': facts, 'mask': measured['mask'], 'interface': measured['test']}


def inventory(spec, measured, lvs, reference_sha256, pins, archive, *, preview=False):
    result = {**measured, 'schema': 'prism.dac-tt-inspection/v6', 'status': 'diagnostic_only',
              'lvs_audit': lvs, 'reference_sha256': reference_sha256,
              'submission_pins': pins, 'submission_files': None if archive is None else file_hashes(archive),
              'reference_shuttle': spec['reference_shuttle'], 'preview': 'ttsky27a' if preview else None,
              'github_verified': False, 'reference_only': True, 'can_promote': False, 'can_tapeout': False}
    result['hg2_inventory'] = hg2.reference_inventory(spec, result)
    return result


def run(args):
    out, _ = outside_git(args.output)
    if out.exists():
        raise FileExistsError(out)
    spec, sources = reference(args.reference, args.reference_sha256)
    top = policy.profile(spec)
    if (args.lvs_zip is None) != (args.lvs_sha256 is None):
        raise ValueError('provide both --lvs-zip and --lvs-sha256, or neither')
    lvs = None
    if args.lvs_zip is not None:
        budget = parse_quantities(read_file(TEMPLATES/'dac'/'budget.yaml'))
        gds_hash = sha256(sources[policy.submission_paths(top)['gds']]).hexdigest()
        lvs = dac_lvs.verify(read_file(args.lvs_zip), args.lvs_sha256, {'contracts': spec, 'budget': budget}, gds_hash)
    if (args.submission is None) != (args.pins is None):
        raise ValueError('provide both --submission and --pins, or neither for local conversion')
    if args.preview_27a and args.submission is not None:
        raise ValueError('27a preview is limited to the reference ZIP')
    revision = policy.PREVIEW_TOOLS if args.preview_27a else policy.TOOLS
    pins = None if args.pins is None else load_json(args.pins)
    archive = None if pins is None else submission(args.submission, pins, sources, top)
    paths = Toolchain(args.python, args.magic, args.tools, args.pdk_root, args.klayout_deb)
    measured, exports = inspect_streams(paths, spec, sources, archive, revision)
    result = inventory(spec, measured, lvs, args.reference_sha256, pins, archive, preview=args.preview_27a)
    publish(out, {**exports, 'inspection.json': canonical(result)})
    return result
