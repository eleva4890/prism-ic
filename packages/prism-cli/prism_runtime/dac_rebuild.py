"""Rederive the complete reference from the installed recipe in a fresh tool sandbox."""
from hashlib import sha256

from adapters.undine import dac, sky130
from prism_core import dac_density, dac_layout, dac_submission, dac_work
from prism_core.canonical import canonical, digest, fields, hex_digest
from . import dac_lvs, dac_tile, tt_archive, tt_inspect, undine_phase0, undine_work
from .documents import file_hashes, load_json, parse_json, publish, read_file, safe_path
from .scaffold import outside_git


def rebuild(raw, expected, template):
    """No archived observations, existing layout or bench files cross this boundary."""
    design = undine_work.design_bytes(raw)
    if digest(design) != hex_digest(expected, 'DAC design'):
        raise ValueError('unexpected DAC design digest')
    protected = undine_phase0.inputs(dac)
    build = dac_tile.recipe(protected)
    width = design['driver_n_um']
    plan = dac_layout.placement(width, template, build['contracts'], build['floorplan'])
    top = dac_submission.profile(build['contracts'])
    probe = {'schema': 'prism.dac-driver-probe/v1', 'driver_n_um': width,
             'undine_lock_hash': digest(parse_json(protected[undine_phase0.LOCK]))}
    with sky130.environment(probe) as (root, pdk, env, lock):
        sample = load_json(root/'DacSample.json')
        fields(sample, {'probe_sha256', 'run_id', 'netlist_sha256', 'body_sha256', 'raw_sha256', 'metrics'}, 'DAC run')
        if (sample['probe_sha256'] != digest(probe) or digest(lock) != probe['undine_lock_hash']
                or not isinstance(sample['run_id'], str) or not sample['run_id'].strip()):
            raise ValueError('stale nominal DAC measurement')
        for key in ('netlist_sha256', 'body_sha256', 'raw_sha256'):
            hex_digest(sample[key], key)
        (root/'core').mkdir()
        core = sky130.stream_gds(root/'core', pdk, env, dac_layout.geometry(width))
        (root/'tile').mkdir()
        mask, readback = dac_tile.render(root/'tile', env, plan, core)
        area = dac_work.area_audit(build['budget'], readback['areas'])
        if area['excess']:
            raise ValueError('DAC area exceeds frozen budget')
        report, archive = dac_lvs.check_masks(root/'xschem', pdk, env, width, core, mask, readback,
                                              lock, build, sample['metrics'])
        if report['nominal_test']['screen']['result'] != 'Pass':
            raise ValueError('failed nominal DAC screen')
    if protected != undine_phase0.inputs(dac):
        raise ValueError('protected DAC inputs changed during measurement')
    paths = dac_submission.source_paths(top)
    files = {k: protected[k] for k in paths if k in protected}
    files[f'gds/{top}.gds'] = mask
    files[f'lef/{top}.lef'] = dac_layout.lef(top, plan['pins'], plan['die'])
    sources = {dest: files[src] for src, dest in paths.items()}
    reference = tt_archive.pack(files)
    facts = {'design_sha256': expected, 'build_sha256': digest(build), 'def_sha256': plan['def_sha256'],
             'sources': file_hashes(sources), 'reference_sha256': sha256(reference).hexdigest(),
             'lvs_sha256': report['archive_sha256'], 'nominal': report['nominal_test']['screen'],
             'area': area, 'metal_nm2': readback['areas']['metal_nm2'], 'core_sha256': sha256(core).hexdigest()}
    return {'build': build, 'sources': sources, 'reference': reference, 'lvs': archive, 'facts': facts}


DEF = 'tech/sky130A/def/analog/tt_analog_1x2.def'


def inspect(design, pin, template, paths, *, reference=None, expected=None, payload=None, pins=None):
    if (payload is None) != (pins is None):
        raise ValueError('expected submission with independent pins')
    fresh = rebuild(design, pin, template)
    spec = fresh['build']['contracts']
    top = dac_submission.profile(spec)
    facts, sources = fresh['facts'], fresh['sources']
    if ((reference is not None and reference != fresh['reference'])
            or (expected is not None and facts['reference_sha256'] != expected)):
        raise ValueError('freshly generated reference differs from the pinned archive')
    archive = None if payload is None else tt_archive.submission_bytes(payload, pins, sources, top)
    measured, exports = tt_inspect.inspect_streams(paths, spec, sources, archive, dac_submission.TOOLS,
                                                   expected_pdk=dac_submission.ACTION_PDK)
    lvs = dac_lvs.verify(fresh['lvs'], facts['lvs_sha256'], fresh['build'], measured['mask']['gds_sha256'])
    checked = tt_inspect.inventory(spec, measured, lvs, facts['reference_sha256'], pins, archive)
    dac_density.match_routing(checked['hg2_inventory']['clear_area_audit'], facts['metal_nm2'])
    result = {**checked, 'schema': 'prism.dac-tt-rebuild/v1', 'rebuild': facts,
              'reference_compared': reference is not None}
    return result, {**exports, 'reference.zip': fresh['reference'], 'independent-lvs.zip': fresh['lvs']}


def run(args):
    out, _ = outside_git(args.output)
    if out.exists():
        raise FileExistsError(out)
    for key, other in (('reference', 'reference_sha256'), ('submission', 'pins')):
        if (getattr(args, key) is None) != (getattr(args, other) is None):
            raise ValueError('expected paired reference and digest, or submission and pins')
    inputs = {p: read_file(p) for p in (args.design, args.reference, args.submission, args.pins,
                                       safe_path(args.tools, DEF)) if p is not None}
    paths = tt_inspect.Toolchain(args.python, args.magic, args.tools, args.pdk_root, args.klayout_deb)
    result, exports = inspect(inputs[args.design], args.design_sha256, inputs[safe_path(args.tools, DEF)], paths,
                              reference=inputs.get(args.reference), expected=args.reference_sha256,
                              payload=inputs.get(args.submission),
                              pins=None if args.pins is None else parse_json(inputs[args.pins]))
    if any(read_file(p) != value for p, value in inputs.items()):
        raise ValueError('changed inputs during DAC rebuild')
    publish(out, {**exports, 'rebuild.json': canonical(result)})
    return result
