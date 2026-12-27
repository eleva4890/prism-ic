"""W1-L2 frozen contract goldens: 49 CLI surface, 11 schemas, deterministic digests, AST SCC / caller baseline.

Every golden under `tests/fixtures/golden/` is rebuilt from the running tree by the helpers in this
module and compared with zero diff:

* `cli_surface.json`    - all 49 `prism` subcommands with arguments, options, choices and defaults.
* `schemas_golden.json` - all 11 `prism_core.schemas` JSON Schemas plus their `digest()` SHA-256.
* `digests_golden.json` - deterministic SHA-256 of the representative Freeze / Oracle / Receipt /
  Layer-0 / HG2 Manifest / Challenge / TT Precheck / TT Evidence / GDS / Evidence Graph outputs plus
  the `can_tapeout == False` manufacturing-authority separation.
* `scc_baseline.json`   - Active / Bridge / Mock / Legacy classified AST import edges, lazy-import line
  numbers, Tarjan SCC lists and every `validate_precheck_xml` definition / import / call site.

Enforcement model: Waves 2-4 deliberately cut cycles and move XML parsing, so the frozen r23 edge
inventory in `scc_baseline.json` is reference data that is only checked for internal consistency.
What CI enforces is the ratchet in `enforcement` (Active Core SCC stays 0, no SCC may grow beyond the
frozen member sets, Legacy / Mock membership may not grow, `prism_core` may not import
`prism_runtime`, `xml.etree` may not spread inside `prism_core`, and no already-tracked file may
become a new direct `validate_precheck_xml` caller). `cli_surface.json`, `schemas_golden.json` and
`digests_golden.json` are asserted with zero diff.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from xml.sax.saxutils import escape as xml_escape

PACKAGE = Path(__file__).resolve().parents[1]
ENGINE = PACKAGE.parents[1]
GOLDEN_DIR = PACKAGE / 'tests' / 'fixtures' / 'golden'
BASE_SHA = '7cdfa06d2e0953ff59b70226aa94153570207c67'
GOLDEN_FILES = ('cli_surface.json', 'schemas_golden.json', 'digests_golden.json', 'scc_baseline.json')
MAX_TOTAL_BYTES = 200 * 1024
SCAN_ROOTS = ('packages/prism-cli', 'tools', 'ci', 'formal')
TARGET_FUNCTION = 'validate_precheck_xml'
CORE_XML_ALLOWLIST = ('tt_evidence',)


# --------------------------------------------------------------------------- generic helpers
_INLINE_LIST_LIMIT = 160


def _render_json(value, depth):
    pad = ' ' * depth
    inner = ' ' * (depth + 1)
    if isinstance(value, dict):
        if not value:
            return '{}'
        if depth >= 10 and 'type' in value and all(isinstance(v, (str, int)) for v in value.values()):
            # Keep deeply nested scalar schema declarations on one readable line.
            inline = json.dumps(value, sort_keys=True, ensure_ascii=False)
            if len(inline) + depth <= _INLINE_LIST_LIMIT:
                return inline
        items = [
            f'{inner}{json.dumps(key, ensure_ascii=False)}: {_render_json(value[key], depth + 1)}'
            for key in sorted(value, key=str)
        ]
        return '{\n' + ',\n'.join(items) + '\n' + pad + '}'
    if isinstance(value, (list, tuple)):
        if not value:
            return '[]'
        rendered = [_render_json(item, depth + 1) for item in value]
        inline = ', '.join(rendered)
        if not any(isinstance(item, dict) for item in value) and len(inline) + depth <= _INLINE_LIST_LIMIT:
            return '[' + inline + ']'
        return '[\n' + ',\n'.join(f'{inner}{item}' for item in rendered) + '\n' + pad + ']'
    return json.dumps(value, ensure_ascii=False)


def dumps(value) -> str:
    """Deterministic JSON text for every golden file.

    Objects and long lists get one entry per line, short scalar lists stay inline, so the four
    goldens stay reviewable in diffs and the whole set stays <= 200 KiB.
    """
    return _render_json(value, 0) + '\n'


def _relative(path: Path) -> str:
    return path.resolve().relative_to(ENGINE).as_posix()


def _normalize_scalars(value):
    """Project a Python value onto a deterministic, path-independent JSON value."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Path):
        try:
            if value == Path.cwd():
                return '<cwd>'
        except OSError:  # pragma: no cover - defensive
            return '<cwd>'
        return value.as_posix() if not value.is_absolute() else '<absolute-path>'
    if isinstance(value, (list, tuple)):
        return [_normalize_scalars(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _normalize_scalars(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    return None


def _type_name(value):
    return getattr(value, '__name__', None) if value is not None else None


def _sha256_hex(data) -> str:
    if isinstance(data, str):
        data = data.encode('utf-8')
    return hashlib.sha256(data).hexdigest()


def _hex64(seed: str) -> str:
    return _sha256_hex(seed)


def _sha40(seed: str) -> str:
    return _hex64(seed)[:40]


def _digest_inputs(value):
    """Canonical accepts JSON scalars only, so raw bytes are folded to their SHA-256 hex string."""
    if isinstance(value, bytes):
        return {'bytes_sha256': _sha256_hex(value)}
    if isinstance(value, (list, tuple)):
        return [_digest_inputs(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _digest_inputs(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    return value


# --------------------------------------------------------------------------- CLI surface
class _ParserCaptured(Exception):
    """Internal signal used to capture the parser built by `prism_runtime.cli.main`."""


def _capture_cli_parser():
    from prism_runtime import cli

    holder: dict[str, argparse.ArgumentParser] = {}
    original = argparse.ArgumentParser.parse_args

    def _capture(self, args=None, namespace=None):
        holder['parser'] = self
        raise _ParserCaptured()

    argparse.ArgumentParser.parse_args = _capture
    try:
        cli.main([])
    except _ParserCaptured:
        pass
    finally:
        argparse.ArgumentParser.parse_args = original
    if 'parser' not in holder:
        raise AssertionError('prism_runtime.cli.main did not build an argparse parser before parse_args')
    return holder['parser']


def _action_record(action):
    choices = getattr(action, 'choices', None)
    nargs = getattr(action, 'nargs', None)
    metavar = getattr(action, 'metavar', None)
    return {
        'action': type(action).__name__,
        'choices': list(choices) if isinstance(choices, (list, tuple)) else None,
        'const': _normalize_scalars(getattr(action, 'const', None)),
        'default': _normalize_scalars(getattr(action, 'default', None)),
        'dest': action.dest,
        'metavar': metavar if isinstance(metavar, str) else None,
        'nargs': nargs if isinstance(nargs, int) else (str(nargs) if nargs is not None else None),
        'option_strings': list(action.option_strings),
        'required': bool(getattr(action, 'required', False)),
        'type': _type_name(getattr(action, 'type', None)),
    }


ACTION_COLUMNS = (
    'action', 'choices', 'const', 'default', 'dest', 'metavar', 'nargs', 'option_strings',
    'required', 'type',
)


def _action_row(action):
    record = _action_record(action)
    return [record[column] for column in ACTION_COLUMNS]


def _namespace_defaults(parser):
    defaults = {}
    for key, value in sorted(getattr(parser, '_defaults', {}).items()):
        projected = _normalize_scalars(value)
        if projected is None and value is not None:
            continue  # internal callables (handler / operation) are not part of the external surface
        defaults[str(key)] = projected
    return defaults


def build_cli_surface():
    parser = _capture_cli_parser()
    sub_action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    commands = {}
    for name in sorted(sub_action.choices):
        sub = sub_action.choices[name]
        positionals = []
        options = []
        for action in sub._actions:
            (options if action.option_strings else positionals).append(_action_row(action))
        groups = [
            {'actions': [a.dest for a in group._group_actions], 'required': bool(group.required)}
            for group in getattr(sub, '_mutually_exclusive_groups', [])
        ]
        commands[name] = {
            'allow_abbrev': bool(sub.allow_abbrev),
            'defaults': _namespace_defaults(sub),
            'mutually_exclusive_groups': groups,
            'options': options,
            'positionals': positionals,
        }
    return {
        'schema': 'prism.w1-l2-cli-surface/v1',
        'base_sha': BASE_SHA,
        'prog': parser.prog,
        'subparsers': {'dest': sub_action.dest, 'required': bool(sub_action.required)},
        'action_columns': list(ACTION_COLUMNS),
        'command_count': len(commands),
        'commands': commands,
    }


# --------------------------------------------------------------------------- schema goldens
def _bound_schema_inputs():
    return {
        'plan': {
            'atomic_gates': {
                'W_core': {'budget_axes': ['area_um2'], 'recipe': 'generic-l3/v1'},
                'W_analog': {'budget_axes': ['area_um2'], 'recipe': 'generic-l3/v1'},
            },
        },
        'models': {
            'prism-architect': 'google-ai-ultra/gemini-3.1-pro:high',
            'prism-builder': 'google-ai-ultra/gemini-3.1-pro:medium',
            'prism-reviewer': 'anthropic/claude-opus-4-6:high',
        },
        'work_id': 'W_core',
        'eligible_donors': ['W_analog'],
    }


def build_schemas_golden():
    from prism_core import schemas as registry
    from prism_core.canonical import digest

    bound = _bound_schema_inputs()
    out = {
        'schema': 'prism.w1-l2-schemas-golden/v1',
        'base_sha': BASE_SHA,
        'registry_version': registry.SCHEMA_REGISTRY_VERSION,
        'validation_schema': registry.VALIDATION_SCHEMA,
        'schema_count': len(registry.SCHEMA_NAMES),
        'names': list(registry.SCHEMA_NAMES),
        'schemas': {},
    }
    for name in registry.SCHEMA_NAMES:
        unbound = registry.export_json_schema(name)
        bound_doc = registry.export_json_schema(
            name,
            plan=bound['plan'],
            models=bound['models'],
            work_id=bound['work_id'],
            eligible_donors=bound['eligible_donors'],
        )
        out['schemas'][name] = {
            'sha256': digest(unbound),
            'json': unbound,
            'bound': {
                'sha256': digest(bound_doc),
                'properties': sorted(bound_doc.get('properties', {})),
                'required': list(bound_doc.get('required', [])),
            },
        }
    return out


# --------------------------------------------------------------------------- digest goldens
def _oracle_tree_files():
    from prism_core.canonical import canonical

    return {
        'governance/plan.json': canonical({'schema': 'prism.development-plan/v1', 'epoch': 1}),
        'governance/contract.json': canonical({'schema': 'prism.contract/v1', 'chip_name': 'golden-chip'}),
        'verify/run_l1.py': b'print("l1")\n',
        'verify/run_work.py': b'print("work")\n',
        'verify/fixtures/expected.json': b'{}\n',
        'workspace/cells/W_core/design.json': b'{"area_um2": 11000}\n',
    }


def _golden_plan():
    return {
        'schema': 'prism.development-plan/v1',
        'epoch': 1,
        'dag': {'work_nodes': ['W_core'], 'integration_nodes': []},
        'atomic_gates': {
            'W_core': {
                'recipe': 'generic-l3/v1',
                'testbench': 'verify/run_work.py',
                'oracle_cmd': 'verify/run_work.py',
                'corners': ['tt', 'ss'],
                'required_checks': ['drc', 'lvs'],
                'budget_axes': ['area_um2', 'idd_ua'],
            },
        },
        'subagent_tasks': {
            'W_core': {
                'write_scope': ['workspace/cells/W_core/design.json'],
                'architect': 'Plan',
                'builder': 'Edit W_core only',
                'reviewer': 'Audit',
                'max_attempts': 3,
                'escalation': 'level1_eco_or_human_review',
            },
        },
        'compute_budget': {
            'hard_cap_usd_cents': 2000,
            'max_tokens': 2000000,
            'max_cpu_minutes': 120,
            'reserve_pct': 15,
            'warn_pct': 80,
            'stop_pct': 100,
        },
        'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
    }


def _golden_budget():
    return {
        'epoch': 1,
        'total': {'area_um2': 75000, 'idd_ua': 75},
        'reserve': {'area_um2': 5000, 'idd_ua': 5},
        'allocations': {'W_core': {'area_um2': 20000, 'idd_ua': 20}},
        'estimates': {'W_core': {'area_um2': 12000, 'idd_ua': 10}},
        'rules': {'area_um2': 'Sum', 'idd_ua': 'Sum'},
    }


def _work_measurement(*, artifacts):
    return {
        'schema': 'prism.work-measurement/v1',
        'work': 'W_core',
        'recipe': 'generic-l3/v1',
        'corners': ['tt', 'ss'],
        'checks': {'drc': 'Pass', 'lvs': 'Pass'},
        'metrics': {'gain_db': 45},
        'budget_usage': {'area_um2': 11000, 'idd_ua': 9},
        'artifacts': artifacts,
    }


def _dag_report(*, artifacts):
    return {
        'frozen_commit': _sha40('frozen-commit'),
        'candidate_commit': _sha40('candidate-commit'),
        'freeze_verified': True,
        'plan_sha256': _hex64('plan'),
        'oracle_tree_sha256': _hex64('oracle-tree'),
        'executed_works': ['W_core'],
        'reused_works': [],
        'failed_works': {},
        'work_results': {'W_core': {'measurement': _work_measurement(artifacts=artifacts)}},
        'integration_results': {},
        'dag_status': {
            'nodes': {
                'W_core': {'status': 'Valid', 'kind': 'Work'},
                'A_budget_check': {'status': 'Valid', 'verdict': 'Pass', 'reasons': []},
            },
        },
    }


def _hg1_manifest(frozen_commit):
    return {
        'schema': 'prism.hg1-manifest/v1',
        'project': 'golden-chip',
        'commit_sha': frozen_commit,
        'epoch': 1,
    }


def _precheck_xml(checks):
    suites = []
    for name in checks:
        suites.append(
            '<testsuite name="precheck" tests="1" failures="0" errors="0" skipped="0">'
            f'<testcase classname="precheck" name="{xml_escape(name)}"/></testsuite>'
        )
    return '<?xml version="1.0" encoding="UTF-8"?>\n<testsuites>\n' + '\n'.join(suites) + '\n</testsuites>\n'


def _gds_records():
    def record(rec_type, data_type, payload=b''):
        return struct.pack('>HBB', 4 + len(payload), rec_type, data_type) + payload

    def padded(name):
        raw = name.encode('ascii')
        return raw + b'\x00' * (len(raw) % 2)

    return b''.join([
        record(0x00, 0x02, b'\x00\x05'),           # HEADER
        record(0x01, 0x02, b'\x00' * 24),          # BGNLIB
        record(0x05, 0x02, b'\x00' * 24),          # BGNSTR (child cell)
        record(0x06, 0x06, padded('cell_child')),  # STRNAME
        record(0x07, 0x00),                        # ENDSTR
        record(0x05, 0x02, b'\x00' * 24),          # BGNSTR (top cell)
        record(0x06, 0x06, padded('tt_um_golden')),
        record(0x0A, 0x00),                        # SREF
        record(0x12, 0x06, padded('cell_child')),  # SNAME (SREF to the child cell)
        record(0x10, 0x03, b'\x00' * 8),           # XY
        record(0x11, 0x00),                        # ENDEL
        record(0x07, 0x00),                        # ENDSTR
        record(0x04, 0x00),                        # ENDLIB
    ])


def _freeze_attestation_shape():
    """Read-only AST projection of the C01 attestation JSON shape (no signing, no clock)."""
    source = PACKAGE / 'prism_runtime' / 'approval.py'
    tree = ast.parse(source.read_text(encoding='utf-8'), filename=str(source))
    target = next(
        (node for node in tree.body
         if isinstance(node, ast.FunctionDef) and node.name == 'export_freeze_attestation_locked'),
        None,
    )
    if target is None:
        raise AssertionError('prism_runtime.approval.export_freeze_attestation_locked not found')
    assigned: dict[str, list[str]] = {}
    returned: list[str] = []
    for node in target.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id not in assigned:
                    assigned[tgt.id] = [k.value for k in node.value.keys if isinstance(k, ast.Constant)]
        elif isinstance(node, ast.Return) and isinstance(node.value, ast.Dict) and not returned:
            returned = [k.value for k in node.value.keys if isinstance(k, ast.Constant)]
    return {
        'source': _relative(source),
        'function': target.name,
        'envelope_fields': sorted(assigned.get('doc', [])),
        'payload_fields': sorted(assigned.get('payload', [])),
        'export_summary_fields': sorted(returned),
        'can_tapeout_in_export_summary': 'can_tapeout' in returned,
    }


def _can_tapeout_non_false_literals():
    """Production dict literals that could hand out manufacturing authority (must stay empty).

    Only constant values count: `layer0` node rows legitimately carry a computed per-node technical
    flag, while every CLI / API level `can_tapeout` must stay the constant `False`.
    """
    hits = []
    for package in ('prism_core', 'prism_runtime'):
        for path in sorted((PACKAGE / package).glob('*.py')):
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Dict):
                    continue
                for key, value in zip(node.keys, node.values):
                    if not (isinstance(key, ast.Constant) and key.value == 'can_tapeout'):
                        continue
                    if not isinstance(value, ast.Constant) or value.value is False:
                        continue
                    hits.append(f'{_relative(path)}:{node.lineno}')
    return hits


def _case(*, inputs, output, flags=None, extra=None):
    from prism_core.canonical import digest

    record = {
        'input_sha256': digest(inputs) if inputs is not None else None,
        'output_sha256': digest(output),
        'output_keys': sorted(output) if isinstance(output, dict) else None,
    }
    if flags is not None:
        record['flags'] = flags
    if extra:
        record.update(extra)
    return record


def build_digests_golden():
    from prism_core.canonical import digest
    from prism_core.chip_dag import build_work_receipt
    from prism_core.evidence_graph import compile_evidence_graph
    from prism_core.hg2_dossier import (
        build_chip_layer0_signoff,
        build_manifest,
        chip_hg2_challenge_sha256,
    )
    from prism_core.tt_evidence import build_tt_evidence_bundle
    from prism_core.tt_shuttle import get_shuttle_profile, resolve_precheck_revision
    from prism_runtime.oracle_runner import oracle_tree_digest
    from prism_runtime.tt_chip import inspect_gds_top_cells
    from prism_runtime.tt_xml import validate_precheck_xml

    cases: dict[str, dict] = {}
    plan = _golden_plan()
    budget = _golden_budget()

    # 1. Oracle tree digest (HG1 Freeze anchor input, C01 / C02)
    files = _oracle_tree_files()
    cases['oracle_tree_digest'] = _case(
        inputs=_digest_inputs(files),
        output=oracle_tree_digest(files),
        extra={'documents': sorted(files)},
    )

    # 2. Work Receipt (C02)
    measurement = _work_measurement(artifacts={'raw_sha256': _hex64('raw')})
    receipt = build_work_receipt(
        epoch=1,
        work_id='W_core',
        oracle_tree_sha256=_hex64('oracle-tree'),
        design_sha256=_hex64('design'),
        recorded_inputs={'C_if.spec': _hex64('c-if-spec')},
        measurement=measurement,
        plan=plan,
        budget_doc=budget,
    )
    cases['work_receipt'] = _case(
        inputs={
            'epoch': 1,
            'work_id': 'W_core',
            'oracle_tree_sha256': _hex64('oracle-tree'),
            'design_sha256': _hex64('design'),
            'recorded_inputs': {'C_if.spec': _hex64('c-if-spec')},
            'measurement': measurement,
            'plan': plan,
            'budget_doc': budget,
        },
        output=receipt,
        extra={
            'receipt_schema': receipt['receipt']['schema'],
            'receipt_sha256': receipt['receipt_sha256'],
            'receipt_fields': sorted(receipt['receipt']),
        },
    )

    # 3. Layer-0 signoff, technical conformance true (C03)
    dag_report = _dag_report(artifacts={
        'final_gds': _hex64('final-gds'),
        'extracted_netlist': _hex64('extracted-netlist'),
        'raw_sha256': _hex64('raw'),
    })
    hg1_manifest = _hg1_manifest(dag_report['frozen_commit'])
    layer0 = build_chip_layer0_signoff(
        dag_report=dag_report,
        hg1_manifest=hg1_manifest,
        plan=plan,
        budget=budget,
        candidate_id='cand_golden',
        official_ci_run_id='run-0001',
        spent_usd_cents=1200,
        spent_cpu_minutes=30,
        spent_tokens=1000,
        attempts_used=1,
        fallback_archive_refs=['cand_golden_prev'],
        visuals=['visuals/overview.html'],
    )
    cases['layer0_signoff'] = _case(
        inputs={
            'dag_report': dag_report,
            'hg1_manifest': hg1_manifest,
            'plan': plan,
            'budget': budget,
            'candidate_id': 'cand_golden',
            'official_ci_run_id': 'run-0001',
            'spent_usd_cents': 1200,
            'spent_cpu_minutes': 30,
            'spent_tokens': 1000,
            'attempts_used': 1,
            'fallback_archive_refs': ['cand_golden_prev'],
            'visuals': ['visuals/overview.html'],
        },
        output=layer0,
        flags={
            'all_can_tapeout': layer0['all_can_tapeout'],
            'hg1_freeze_intact': layer0['hg1_freeze_intact'],
            'can_tapeout_key_present': 'can_tapeout' in layer0,
        },
    )

    # 4. Layer-0 signoff with missing artifacts (P0-01 fail-closed)
    dag_report_missing = _dag_report(artifacts={'raw_sha256': _hex64('raw')})
    layer0_missing = build_chip_layer0_signoff(
        dag_report=dag_report_missing,
        hg1_manifest=_hg1_manifest(dag_report_missing['frozen_commit']),
        plan=plan,
        budget=budget,
        candidate_id='cand_golden',
        official_ci_run_id='run-0001',
        spent_usd_cents=1200,
        spent_cpu_minutes=30,
    )
    cases['layer0_signoff_missing_artifacts'] = _case(
        inputs={
            'dag_report': dag_report_missing,
            'hg1_manifest': _hg1_manifest(dag_report_missing['frozen_commit']),
            'plan': plan,
            'budget': budget,
            'candidate_id': 'cand_golden',
            'official_ci_run_id': 'run-0001',
            'spent_usd_cents': 1200,
            'spent_cpu_minutes': 30,
        },
        output=layer0_missing,
        flags={
            'all_can_tapeout': layer0_missing['all_can_tapeout'],
            'missing_artifacts': list(layer0_missing.get('missing_artifacts', [])),
            'can_tapeout_key_present': 'can_tapeout' in layer0_missing,
        },
    )

    # 5. HG2 Manifest (C03)
    models = {
        'prism-architect': 'google-ai-ultra/gemini-3.1-pro:high',
        'prism-builder': 'google-ai-ultra/gemini-3.1-pro:medium',
        'prism-reviewer': 'anthropic/claude-opus-4-6:high',
    }
    audit = {
        'schema': 'prism.hg2-reviewer-audit/v1',
        'candidate_id': 'cand_golden',
        'reviewer_model': models['prism-reviewer'],
        'verdict': 'PASS_TO_HUMAN',
        'integrity_checks': {
            'hg1_oracle_intact': True,
            'test_conditions_valid': True,
            'physical_sanity_ok': True,
            'no_margin_cliff': True,
        },
        'findings': [],
        'waivers': [],
        'recommendation': 'APPROVE_TAPEOUT',
        'rationale': 'Independent cross-vendor audit found no P0 or P1 findings.',
    }
    manifest = build_manifest(layer0, audit, models)
    cases['hg2_manifest'] = _case(
        inputs={'layer0': layer0, 'audit': audit, 'models': models},
        output=manifest,
        flags={'escalation_state': manifest['escalation_state']},
        extra={'manifest_fields': sorted(manifest)},
    )

    # 6. Strict two-stage challenge digest (C03)
    owner = {
        'schema': 'prism.trustful-owner/v1',
        'repo': 'eleva4890/golden-chip',
        'repo_id': 1001,
        'approver': 'alice',
        'fingerprint': 'SHA256:' + _hex64('fingerprint')[:43],
        'public_key': 'ssh-ed25519 AAAA golden',
    }
    ballot = {
        'sequence': 1,
        'previous': None,
        'decision': 'Ship',
        'accepted_waiver_ids': [],
        'override_reviewer_block': False,
        'override_reason': '',
        'subject': {'candidate_id': 'cand_golden', 'manifest_sha256': digest(manifest)},
    }
    cases['hg2_challenge'] = _case(
        inputs={'owner': owner, 'ballot': ballot},
        output=chip_hg2_challenge_sha256(owner, ballot),
    )

    # 7. TT Precheck XML pass / fail (C04)
    profile = get_shuttle_profile('ttsky26e', flow='custom_gds')
    tools_sha = profile['default_tools_sha']
    action_sha = profile['default_action_sha']
    revision = resolve_precheck_revision('ttsky26e', tools_sha, action_sha=action_sha)
    checks = list(revision['checks'])
    gds_sha = _hex64('submission-gds')
    pass_xml = _precheck_xml(checks)
    precheck_ok = validate_precheck_xml(
        pass_xml,
        shuttle='ttsky26e',
        tools_sha=tools_sha,
        action_sha=action_sha,
        exit_code=0,
        input_gds_sha256=gds_sha,
        expected_gds_sha256=gds_sha,
        require_gds_binding=True,
    )
    cases['tt_precheck_pass'] = _case(
        inputs={
            'xml_sha256': digest({'xml': pass_xml}),
            'shuttle': 'ttsky26e',
            'tools_sha': tools_sha,
            'action_sha': action_sha,
            'exit_code': 0,
            'input_gds_sha256': gds_sha,
            'expected_gds_sha256': gds_sha,
            'require_gds_binding': True,
            'expected_checks': checks,
        },
        output=precheck_ok,
        flags={
            'status': precheck_ok['status'],
            'ok': precheck_ok['ok'],
            'gds_binding_verified': precheck_ok['gds_binding_verified'],
            'precheck_sufficient_for_tapeout': precheck_ok['precheck_sufficient_for_tapeout'],
        },
    )
    fail_xml = _precheck_xml(checks[:-1] + ['Unexpected check'])
    precheck_fail = validate_precheck_xml(
        fail_xml,
        shuttle='ttsky26e',
        tools_sha=tools_sha,
        action_sha=action_sha,
        exit_code=0,
        input_gds_sha256=gds_sha,
        expected_gds_sha256=_hex64('other-gds'),
        require_gds_binding=True,
    )
    cases['tt_precheck_fail'] = _case(
        inputs={
            'xml_sha256': digest({'xml': fail_xml}),
            'shuttle': 'ttsky26e',
            'tools_sha': tools_sha,
            'action_sha': action_sha,
            'exit_code': 0,
            'input_gds_sha256': gds_sha,
            'expected_gds_sha256': _hex64('other-gds'),
            'require_gds_binding': True,
        },
        output=precheck_fail,
        flags={
            'status': precheck_fail['status'],
            'ok': precheck_fail['ok'],
            'error_codes': sorted({e['code'] for e in precheck_fail['errors']}),
        },
    )

    # 8. TT evidence bundle (C04) - manufacturing authority stays False
    bundle = build_tt_evidence_bundle(
        shuttle='ttsky26e',
        flow='custom_gds',
        state='official_actions_artifact',
        top_module='tt_um_golden',
        design_sha=_sha40('design-commit'),
        submission_sha=_sha40('submission-commit'),
        tools_sha=tools_sha,
        action_sha=action_sha,
        run_id=123456,
        run_attempt=1,
        artifact_id=987654,
        artifact_sha256=_hex64('actions-artifact'),
        mask_hashes={'gds': gds_sha},
        official_precheck=precheck_ok,
    )
    cases['tt_evidence_bundle'] = _case(
        inputs={
            'shuttle': 'ttsky26e',
            'flow': 'custom_gds',
            'state': 'official_actions_artifact',
            'top_module': 'tt_um_golden',
            'design_sha': _sha40('design-commit'),
            'submission_sha': _sha40('submission-commit'),
            'tools_sha': tools_sha,
            'action_sha': action_sha,
            'run_id': 123456,
            'run_attempt': 1,
            'artifact_id': 987654,
            'artifact_sha256': _hex64('actions-artifact'),
            'mask_hashes': {'gds': gds_sha},
            'official_precheck_sha256': digest(precheck_ok),
        },
        output=bundle,
        flags={
            'can_promote': bundle['can_promote'],
            'can_tapeout': bundle['can_tapeout'],
            'precheck_sufficient_for_tapeout': bundle['precheck_sufficient_for_tapeout'],
        },
        extra={'evidence_sha256': bundle['evidence_sha256']},
    )

    # 9. GDSII top-cell inspection (C04 / ADR-003)
    gds_bytes = _gds_records()
    with tempfile.TemporaryDirectory() as td:
        gds_path = Path(td) / 'golden.gds'
        gds_path.write_bytes(gds_bytes)
        gds_report = inspect_gds_top_cells(gds_path)
    projected = dict(gds_report)
    projected['path'] = '<temporary-gds-path>'
    cases['gds_top_cells'] = _case(
        inputs={'gds_sha256': _sha256_hex(gds_bytes), 'gds_bytes': len(gds_bytes)},
        output=projected,
        flags={
            'status': gds_report['status'],
            'observed_top_cell': gds_report['observed_top_cell'],
            'path_normalized': True,
        },
        extra={'gds_sha256': gds_report.get('sha256')},
    )

    # 10. Evidence Graph (C03 / knowledge projection input)
    graph = compile_evidence_graph(
        project='golden-chip',
        epoch=1,
        candidate_id='cand_golden',
        requirements=[
            {
                'block': 'W_core',
                'name': 'DC Gain',
                'spec_tier': 'hard',
                'direction': 'min',
                'limit': 40,
                'measured': 46,
                'unit': 'dB',
                'corner': 'tt',
                'margin_text': '+6 dB',
            },
        ],
        trials=[
            {
                'trial_id': 'cand_golden',
                'work': 'W_core',
                'result': 'Pass',
                'dut_sha256': _hex64('dut'),
                'candidate_commit': _sha40('candidate-commit'),
            },
            {
                'trial_id': 'cand_golden_prev',
                'work': 'W_core',
                'result': 'Fail',
                'dut_sha256': _hex64('dut-prev'),
                'candidate_commit': _sha40('prev-commit'),
                'reasons': ['check_failed:drc'],
            },
        ],
        audit={'rationale': 'AI claims everything is great.'},
    )
    cases['evidence_graph'] = _case(
        inputs={
            'project': 'golden-chip',
            'epoch': 1,
            'candidate_id': 'cand_golden',
            'requirements': 1,
            'trials': 2,
            'audit_rationale': 'AI claims everything is great.',
        },
        output=graph,
        flags={
            'node_count': len(graph['nodes']),
            'edge_count': len(graph['edges']),
            'all_can_tapeout': graph['meta']['all_can_tapeout'],
        },
    )

    # 11. Freeze attestation external JSON shape (C01) - no signing, no clock
    shape = _freeze_attestation_shape()
    cases['freeze_attestation_shape'] = {
        'envelope_fields': shape['envelope_fields'],
        'payload_fields': shape['payload_fields'],
        'export_summary_fields': shape['export_summary_fields'],
        'can_tapeout_in_export_summary': shape['can_tapeout_in_export_summary'],
        'source': shape['source'],
        'function': shape['function'],
    }

    # 12. Manufacturing authority invariant
    non_false = _can_tapeout_non_false_literals()
    cases['can_tapeout_authority'] = {
        'non_false_can_tapeout_literals': non_false,
        'count': len(non_false),
    }

    return {
        'schema': 'prism.w1-l2-digests-golden/v1',
        'base_sha': BASE_SHA,
        'case_count': len(cases),
        'cases': cases,
    }


# --------------------------------------------------------------------------- AST SCC baseline
CORE_CLASSES = {
    'active_generic': frozenset({
        '__init__', '_hg1_table', 'analysis', 'assurance', 'atomic', 'bayesian_loop', 'budget',
        'canonical', 'chip_dag', 'dag', 'decision', 'evidence_graph', 'floorplan', 'gates',
        'graph_compiler', 'hg1', 'hg2_dossier', 'knowledge', 'merkle', 'meso', 'plan', 'pre_hg1',
        'pre_hg1_coverage', 'pre_hg1_diff', 'pre_hg1_interview', 'repo_identity', 'review', 'schemas',
        'search', 'spice_guard', 'toolchain', 'work_contract',
    }),
    'active_shuttle': frozenset({'tt_shuttle', 'tt_evidence'}),
    'legacy_bridge': frozenset({'attestation', 'epoch'}),
    'legacy_reference': frozenset({
        'bank_ci', 'bank_gates', 'buffer_bank', 'dac', 'dac_bias', 'dac_density', 'dac_gates',
        'dac_layout', 'dac_lvs', 'dac_micro', 'dac_pex', 'dac_physical', 'dac_rail', 'dac_rehearsal',
        'dac_release', 'dac_source', 'dac_submission', 'dac_test', 'dac_work', 'hg2', 'hg2_ci', 'l1',
        'sensor', 'tt_origin',
    }),
}
RUNTIME_CLASSES = {
    'legacy_mock_runtime': frozenset({'authority', 'gate', 'receipts'}),
    'legacy_undine_dac_runtime': frozenset({
        'audit', 'bank_acceptance', 'bank_ci', 'bank_trial', 'ci', 'dac_lvs', 'dac_physical',
        'dac_rebuild', 'dac_tile', 'eco', 'hg2_ci', 'hg2_measure', 'hg2_originals', 'hg2_rehearsal',
        'hg2_review', 'phase0', 'reviews', 'search', 'tt_inspect', 'tt_origin', 'undine_ci',
        'undine_phase0', 'undine_work', 'work_pr',
    }),
}
DEFAULT_CLASS = {'prism_core': 'active_generic', 'prism_runtime': 'active_chip_runtime'}
ACTIVE_CLASSES = {
    'prism_core': ('active_generic', 'active_shuttle'),
    'prism_runtime': ('active_chip_runtime',),
}


def _package_modules(package: str):
    return {path.stem: path for path in sorted((PACKAGE / package).glob('*.py'))}


def _classify(package: str, module: str) -> str:
    blocks = CORE_CLASSES if package == 'prism_core' else RUNTIME_CLASSES
    for name, members in blocks.items():
        if module in members:
            return name
    return DEFAULT_CLASS[package]


def _module_classification(package: str, modules) -> dict[str, str]:
    return {name: _classify(package, name) for name in sorted(modules)}


def _import_edges(package: str, modules):
    """Every intra-package import edge, tagging lazy (function-nested) imports and import form."""
    edges = []

    def visit(body, module, lazy):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(node.body, module, True)
            elif isinstance(node, ast.ClassDef):
                visit(node.body, module, lazy)
            elif isinstance(node, ast.Try):
                visit(node.body, module, lazy)
                for handler in node.handlers:
                    visit(handler.body, module, lazy)
                visit(node.orelse, module, lazy)
                visit(node.finalbody, module, lazy)
            elif isinstance(node, (ast.If, ast.For, ast.While)):
                visit(node.body, module, lazy)
                visit(node.orelse, module, lazy)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                visit(node.body, module, lazy)
            elif isinstance(node, ast.ImportFrom):
                targets = []
                if node.level:
                    if node.module:
                        targets.append((node.module.split('.')[0], 'relative-module'))
                    else:
                        targets.extend((alias.name.split('.')[0], 'relative-names') for alias in node.names)
                else:
                    parts = (node.module or '').split('.')
                    if parts[0] != package:
                        continue
                    if len(parts) == 1:
                        targets.extend((alias.name.split('.')[0], 'absolute-names') for alias in node.names)
                    else:
                        targets.append((parts[1], 'absolute-module'))
                for target, form in targets:
                    if target in modules and target != module:
                        edges.append({
                            'from': module, 'to': target, 'lazy': lazy,
                            'line': node.lineno, 'form': form,
                        })
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split('.')
                    if parts[0] == package and len(parts) > 1 and parts[1] in modules:
                        edges.append({
                            'from': module, 'to': parts[1], 'lazy': lazy,
                            'line': node.lineno, 'form': 'import',
                        })

    for name, path in sorted(modules.items()):
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        visit(tree.body, name, False)
    edges.sort(key=lambda e: (e['from'], e['to'], e['line'], e['form']))
    return edges


def _cross_package_edges(source_package, source_modules, target_package, target_modules):
    edges = []
    for name, path in sorted(source_modules.items()):
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.ImportFrom) and not node.level:
                parts = (node.module or '').split('.')
                if parts[0] != target_package:
                    continue
                if len(parts) == 1:
                    targets.extend(alias.name.split('.')[0] for alias in node.names)
                else:
                    targets.append(parts[1])
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split('.')
                    if parts[0] == target_package and len(parts) > 1:
                        targets.append(parts[1])
            for target in targets:
                if target in target_modules:
                    edges.append({'from': name, 'to': target, 'line': node.lineno})
    edges.sort(key=lambda e: (e['from'], e['to'], e['line']))
    return edges


def tarjan(nodes, edges):
    """Deterministic Tarjan SCC over `nodes`, using only edges inside the node set."""
    adjacency = {node: set() for node in nodes}
    for edge in edges:
        src, dst = edge['from'], edge['to']
        if src in adjacency and dst in adjacency:
            adjacency[src].add(dst)
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: dict[str, bool] = {}
    stack: list[str] = []
    clusters: list[list[str]] = []
    counter = [0]

    def strong(node):
        index[node] = low[node] = counter[0]
        counter[0] += 1
        stack.append(node)
        on_stack[node] = True
        for target in sorted(adjacency[node]):
            if target not in index:
                strong(target)
                low[node] = min(low[node], low[target])
            elif on_stack.get(target):
                low[node] = min(low[node], index[target])
        if low[node] == index[node]:
            component = []
            while True:
                member = stack.pop()
                on_stack[member] = False
                component.append(member)
                if member == node:
                    break
            if len(component) > 1:
                clusters.append(sorted(component))

    sys.setrecursionlimit(20000)
    for node in sorted(nodes):
        if node not in index:
            strong(node)
    return sorted(clusters)


def _scoped(edges, nodes):
    members = set(nodes)
    return [e for e in edges if e['from'] in members and e['to'] in members]


def _scc_bundle(package: str, modules, edges, classification):
    active = sorted(name for name, cls in classification.items() if cls in ACTIVE_CLASSES[package])
    modules = sorted(modules)
    bundle = {
        'top_level_only': tarjan(modules, _scoped([e for e in edges if not e['lazy']], modules)),
        'active_only': tarjan(active, _scoped(edges, active)),
        'full': tarjan(modules, _scoped(edges, modules)),
    }
    if package == 'prism_runtime':
        with_mock = sorted(set(active) | {n for n, c in classification.items() if c == 'legacy_mock_runtime'})
        bundle['active_and_mock'] = tarjan(with_mock, _scoped(edges, with_mock))
    return bundle


def _scan_paths():
    paths = []
    for root in SCAN_ROOTS:
        paths.extend(sorted((ENGINE / root).rglob('*.py')))
    return sorted({p for p in paths if p.is_file()})


def _source_kind(rel: str) -> str:
    if '/tests_legacy/' in rel:
        return 'legacy_test'
    if '/tests/' in rel or '/tools/yubikey/test_' in rel or rel.startswith('tools/') and '/test_' in rel:
        return 'test'
    return 'production'


def _scan_target_function(paths):
    """Classify every definition / import / call / reference of the target function."""
    findings = {'definition': [], 'import': [], 'call': [], 'reference': []}
    for path in paths:
        try:
            source = path.read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):  # pragma: no cover
            continue
        if TARGET_FUNCTION not in source:
            continue
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError:  # pragma: no cover
            continue
        rel = _relative(path)

        def context(stack):
            for node in reversed(stack):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    return node.name
            return '<module>'

        def walk(node, stack):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == TARGET_FUNCTION:
                findings['definition'].append({'path': rel, 'line': node.lineno, 'context': context(stack)})
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == TARGET_FUNCTION or alias.asname == TARGET_FUNCTION:
                        findings['import'].append({
                            'path': rel, 'line': node.lineno, 'context': context(stack),
                            'module': node.module,
                        })
                return
            elif isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else None)
                if name == TARGET_FUNCTION:
                    findings['call'].append({'path': rel, 'line': node.lineno, 'context': context(stack)})
                    for child in list(node.args) + [kw.value for kw in node.keywords]:
                        walk(child, stack)
                    return
            elif isinstance(node, ast.Attribute) and node.attr == TARGET_FUNCTION:
                findings['reference'].append({'path': rel, 'line': node.lineno, 'context': context(stack)})
            elif isinstance(node, ast.Name) and node.id == TARGET_FUNCTION:
                findings['reference'].append({'path': rel, 'line': node.lineno, 'context': context(stack)})
            next_stack = stack + [node] if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else stack
            for child in ast.iter_child_nodes(node):
                walk(child, next_stack)

        walk(tree, [])
    for key in findings:
        findings[key].sort(key=lambda item: (item['path'], item['line']))
        for item in findings[key]:
            item['source_kind'] = _source_kind(item['path'])
    return findings


EDGE_COLUMNS = ('from', 'to', 'line', 'lazy', 'form')


def _edges_to_rows(edges):
    return [[edge[column] for column in EDGE_COLUMNS] for edge in edges]


def _rows_to_edges(rows):
    return [dict(zip(EDGE_COLUMNS, row)) for row in rows]


def _inter_package_map(edges):
    mapping: dict[str, list[str]] = {}
    for edge in edges:
        mapping.setdefault(edge['from'], []).append(edge['to'])
    return {src: sorted(set(targets)) for src, targets in sorted(mapping.items())}


def build_scc_baseline(*, frozen_scanned_files=None):
    """Rebuild `scc_baseline.json`; `frozen_scanned_files` pins the base-commit tracked Python set."""
    core = _package_modules('prism_core')
    runtime = _package_modules('prism_runtime')
    core_classes = _module_classification('prism_core', core)
    runtime_classes = _module_classification('prism_runtime', runtime)
    core_edges = _import_edges('prism_core', core)
    runtime_edges = _import_edges('prism_runtime', runtime)

    measurement = {}
    for package, modules, edges, classification in (
        ('prism_core', core, core_edges, core_classes),
        ('prism_runtime', runtime, runtime_edges, runtime_classes),
    ):
        measurement[package] = {
            'module_count': len(modules),
            'module_path_template': f'packages/prism-cli/{package}/<module>.py',
            'modules': {name: classification[name] for name in sorted(modules)},
            'edge_count': len(edges),
            'lazy_edge_count': len([e for e in edges if e['lazy']]),
            'edges': _edges_to_rows(edges),
            'scc': _scc_bundle(package, modules, edges, classification),
        }

    omitted = [e for e in runtime_edges if e['form'] == 'absolute-names']
    runtime_edges_phase_0_1 = [e for e in runtime_edges if e['form'] != 'absolute-names']
    phase_0_1 = {
        'note': 'r23 Phase 0.1 AST extraction did not resolve package-level absolute imports',
        'omitted_absolute_names_edges': [
            [e['from'], e['to'], e['line']] for e in omitted
        ],
        'prism_runtime': {
            'edge_count': len(runtime_edges_phase_0_1),
            'lazy_edge_count': len([e for e in runtime_edges_phase_0_1 if e['lazy']]),
            'scc': _scc_bundle('prism_runtime', runtime, runtime_edges_phase_0_1, runtime_classes),
        },
    }

    core_cut = [e for e in core_edges if not (e['from'] == 'knowledge' and e['to'] == 'evidence_graph')]
    runtime_cut = [e for e in runtime_edges if not (e['from'] == 'approval' and e['to'] == 'oracle_runner')]
    cuts = {
        'core_cut_knowledge_to_evidence_graph': {
            'removed_edges': [
                [e['from'], e['to'], e['line']]
                for e in core_edges if e['from'] == 'knowledge' and e['to'] == 'evidence_graph'
            ],
            'prism_core': _scc_bundle('prism_core', core, core_cut, core_classes),
        },
        'runtime_cut_approval_to_oracle_runner': {
            'removed_edges': [
                [e['from'], e['to'], e['line']]
                for e in runtime_edges if e['from'] == 'approval' and e['to'] == 'oracle_runner'
            ],
            'prism_runtime': _scc_bundle('prism_runtime', runtime, runtime_cut, runtime_classes),
        },
    }

    if frozen_scanned_files is None:
        frozen_scan = [_relative(p) for p in _scan_paths()]
    else:
        frozen_scan = sorted(frozen_scanned_files)
    findings = _scan_target_function([ENGINE / rel for rel in frozen_scan])

    enforcement = {
        'classification_default_for_unknown_modules': dict(DEFAULT_CLASS),
        'locked_classifications': {
            'prism_core': {name: sorted(members) for name, members in sorted(CORE_CLASSES.items())
                           if name.startswith('legacy')},
            'prism_runtime': {name: sorted(members) for name, members in sorted(RUNTIME_CLASSES.items())},
        },
        'scc_allowed_members': {
            'prism_core': {
                'active_only': measurement['prism_core']['scc']['active_only'],
                'full': measurement['prism_core']['scc']['full'],
            },
            'prism_runtime': {
                'active_only': measurement['prism_runtime']['scc']['active_only'],
                'active_and_mock': measurement['prism_runtime']['scc']['active_and_mock'],
                'full': measurement['prism_runtime']['scc']['full'],
            },
        },
        'core_must_not_import_runtime': True,
        'core_xml_etree_allowlist': list(CORE_XML_ALLOWLIST),
        'target_function': TARGET_FUNCTION,
        'target_function_frozen_files': {
            key: sorted({item['path'] for item in items}) for key, items in sorted(findings.items())
        },
        'frozen_scanned_files': frozen_scan,
        'new_direct_callers_allowed_only_in_files_absent_from_frozen_scanned_files': True,
    }

    return {
        'schema': 'prism.w1-l2-scc-baseline/v1',
        'base_sha': BASE_SHA,
        'scan_roots': list(SCAN_ROOTS),
        'edge_columns': list(EDGE_COLUMNS),
        'measurement': measurement,
        'inter_package_edges': {
            'prism_core_to_prism_runtime': _inter_package_map(
                _cross_package_edges('prism_core', core, 'prism_runtime', runtime)),
            'prism_runtime_to_prism_core': _inter_package_map(
                _cross_package_edges('prism_runtime', runtime, 'prism_core', core)),
        },
        'phase_0_1_reference': phase_0_1,
        'cut_simulations': cuts,
        'validate_precheck_xml': findings,
        'enforcement': enforcement,
    }


# --------------------------------------------------------------------------- tests
_MEMO: dict[str, dict] = {}


def _rebuilt(name):
    """Rebuild one golden once per process; every assertion compares against the same rebuild."""
    if name not in _MEMO:
        if name == 'cli_surface.json':
            _MEMO[name] = build_cli_surface()
        elif name == 'schemas_golden.json':
            _MEMO[name] = build_schemas_golden()
        elif name == 'digests_golden.json':
            _MEMO[name] = build_digests_golden()
        else:
            _, _, loaded = _load_golden(name)
            _MEMO[name] = build_scc_baseline(
                frozen_scanned_files=loaded['enforcement']['frozen_scanned_files'])
    return _MEMO[name]


def _load_golden(name):
    path = GOLDEN_DIR / name
    raw = path.read_bytes()
    return path, raw, json.loads(raw.decode('utf-8'))


class GoldenFileHygieneTests(unittest.TestCase):
    def test_golden_files_exist_and_are_canonically_formatted(self):
        total = 0
        for name in GOLDEN_FILES:
            path, raw, loaded = _load_golden(name)
            self.assertEqual(raw.decode('utf-8'), dumps(loaded), f'{name} must stay canonically formatted')
            self.assertEqual(loaded['base_sha'], BASE_SHA, name)
            total += len(raw)
        self.assertLessEqual(total, MAX_TOTAL_BYTES, 'golden fixture total must stay <= 200 KiB')

    def test_golden_files_are_not_git_ignored(self):
        if not (ENGINE / '.git').exists():
            self.skipTest('not a Git worktree')
        for name in GOLDEN_FILES:
            proc = subprocess.run(
                ['git', '-C', str(ENGINE), 'check-ignore', '--quiet', '--',
                 f'packages/prism-cli/tests/fixtures/golden/{name}'],
                capture_output=True,
            )
            self.assertEqual(proc.returncode, 1, f'{name} must stay outside .gitignore')


class CliSurfaceGoldenTests(unittest.TestCase):
    def test_cli_surface_is_unchanged(self):
        _, _, loaded = _load_golden('cli_surface.json')
        self.assertEqual(loaded, _rebuilt('cli_surface.json'))
        self.assertEqual(loaded['command_count'], 51)


class SchemaGoldenTests(unittest.TestCase):
    def test_built_in_schemas_are_unchanged(self):
        _, _, loaded = _load_golden('schemas_golden.json')
        self.assertEqual(loaded, _rebuilt('schemas_golden.json'))
        self.assertEqual(loaded['schema_count'], 12)


class DigestGoldenTests(unittest.TestCase):
    def test_representative_digests_are_unchanged(self):
        _, _, loaded = _load_golden('digests_golden.json')
        self.assertEqual(loaded, _rebuilt('digests_golden.json'))

    def test_manufacturing_authority_stays_false(self):
        _, _, loaded = _load_golden('digests_golden.json')
        cases = loaded['cases']
        self.assertEqual(cases['tt_evidence_bundle']['flags']['can_tapeout'], False)
        self.assertEqual(cases['tt_evidence_bundle']['flags']['can_promote'], False)
        self.assertEqual(cases['tt_precheck_pass']['flags']['precheck_sufficient_for_tapeout'], False)
        self.assertEqual(cases['can_tapeout_authority']['count'], 0)
        self.assertTrue(cases['freeze_attestation_shape']['can_tapeout_in_export_summary'])
        self.assertEqual(_can_tapeout_non_false_literals(), [])
        for case_name in ('layer0_signoff', 'layer0_signoff_missing_artifacts'):
            self.assertFalse(cases[case_name]['flags']['can_tapeout_key_present'], case_name)


class SccBaselineTests(unittest.TestCase):
    def test_recorded_measurement_is_internally_consistent(self):
        _, _, loaded = _load_golden('scc_baseline.json')
        self.assertEqual(loaded['edge_columns'], list(EDGE_COLUMNS))
        for package, block in loaded['measurement'].items():
            modules = sorted(block['modules'])
            classification = dict(block['modules'])
            edges = _rows_to_edges(block['edges'])
            self.assertEqual(block['module_count'], len(modules))
            self.assertEqual(block['edge_count'], len(edges))
            self.assertEqual(block['lazy_edge_count'], len([e for e in edges if e['lazy']]))
            for edge in edges:
                self.assertIn(edge['from'], modules)
                self.assertIn(edge['to'], modules)
                self.assertNotEqual(edge['from'], edge['to'])
                self.assertGreaterEqual(edge['line'], 1)
            self.assertEqual(block['scc'], _scc_bundle(package, modules, edges, classification), package)

    def test_recorded_cut_simulations_match_recorded_edges(self):
        _, _, loaded = _load_golden('scc_baseline.json')
        measurement = loaded['measurement']
        for cut_name, block in loaded['cut_simulations'].items():
            package = 'prism_core' if cut_name.startswith('core') else 'prism_runtime'
            source = measurement[package]
            removed = {tuple(row) for row in block['removed_edges']}
            edges = [e for e in _rows_to_edges(source['edges'])
                     if (e['from'], e['to'], e['line']) not in removed]
            self.assertEqual(
                block[package],
                _scc_bundle(package, sorted(source['modules']), edges, dict(source['modules'])),
                cut_name,
            )

    def test_recorded_phase_0_1_reference_matches_omitted_edges(self):
        _, _, loaded = _load_golden('scc_baseline.json')
        measurement = loaded['measurement']['prism_runtime']
        omitted = {tuple(row) for row in loaded['phase_0_1_reference']['omitted_absolute_names_edges']}
        edges = [e for e in _rows_to_edges(measurement['edges'])
                 if (e['from'], e['to'], e['line']) not in omitted]
        reference = loaded['phase_0_1_reference']['prism_runtime']
        self.assertEqual(reference['edge_count'], len(edges))
        self.assertEqual(
            reference['scc'],
            _scc_bundle('prism_runtime', sorted(measurement['modules']), edges, dict(measurement['modules'])),
        )

    def test_recorded_inter_package_edges_match_recorded_modules(self):
        _, _, loaded = _load_golden('scc_baseline.json')
        core = _package_modules('prism_core')
        runtime = _package_modules('prism_runtime')
        self.assertEqual(
            loaded['inter_package_edges']['prism_core_to_prism_runtime'],
            _inter_package_map(_cross_package_edges('prism_core', core, 'prism_runtime', runtime)),
        )
        # Runtime -> Core is the allowed direction and changes whenever a Runtime module is added or split.
        # The frozen map is reference data, so it is checked only against the inventory recorded with it.
        recorded = loaded['inter_package_edges']['prism_runtime_to_prism_core']
        modules = {name: set(loaded['measurement'][name]['modules']) for name in ('prism_runtime', 'prism_core')}
        self.assertTrue(recorded)
        self.assertLessEqual(set(recorded), modules['prism_runtime'])
        for source, targets in recorded.items():
            self.assertLessEqual(set(targets), modules['prism_core'], source)
            self.assertEqual(targets, sorted(set(targets)), source)

    def test_active_core_scc_is_zero_and_no_scc_grows(self):
        _, _, loaded = _load_golden('scc_baseline.json')
        allowed = loaded['enforcement']['scc_allowed_members']
        core = _package_modules('prism_core')
        runtime = _package_modules('prism_runtime')
        core_scc = _scc_bundle('prism_core', core, _import_edges('prism_core', core),
                               _module_classification('prism_core', core))
        runtime_scc = _scc_bundle('prism_runtime', runtime, _import_edges('prism_runtime', runtime),
                                  _module_classification('prism_runtime', runtime))
        self.assertEqual(core_scc['active_only'], [], 'Active Core SCC must stay 0')
        for package, current in (('prism_core', core_scc), ('prism_runtime', runtime_scc)):
            for scope, measured in current.items():
                if scope == 'top_level_only':
                    continue
                self.assertTrue(
                    _scc_subset(measured, allowed[package][scope]),
                    f'{package}.{scope} must not grow beyond the frozen allowed members: {measured}',
                )

    def test_legacy_and_mock_membership_cannot_grow(self):
        _, _, loaded = _load_golden('scc_baseline.json')
        locked = loaded['enforcement']['locked_classifications']
        for package, blocks in (('prism_core', CORE_CLASSES), ('prism_runtime', RUNTIME_CLASSES)):
            modules = _package_modules(package)
            classification = _module_classification(package, modules)
            for class_name, frozen in locked[package].items():
                current = {name for name, cls in classification.items() if cls == class_name}
                self.assertLessEqual(current, set(frozen), f'{package}.{class_name} must not grow')
            for class_name, members in blocks.items():
                self.assertLessEqual(set(members), set(modules), f'{package}.{class_name}')

    def test_core_must_not_import_runtime(self):
        core = _package_modules('prism_core')
        runtime = _package_modules('prism_runtime')
        self.assertEqual(_cross_package_edges('prism_core', core, 'prism_runtime', runtime), [])

    def test_core_xml_etree_use_stays_inside_the_frozen_allowlist(self):
        _, _, loaded = _load_golden('scc_baseline.json')
        allowlist = set(loaded['enforcement']['core_xml_etree_allowlist'])
        users = set()
        for name, path in sorted(_package_modules('prism_core').items()):
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and (node.module or '').startswith('xml.etree'):
                    users.add(name)
                elif isinstance(node, ast.Import) and any(a.name.startswith('xml.etree') for a in node.names):
                    users.add(name)
        self.assertLessEqual(users, allowlist)

    def test_no_new_direct_caller_in_already_tracked_files(self):
        _, _, loaded = _load_golden('scc_baseline.json')
        enforcement = loaded['enforcement']
        frozen_files = set(enforcement['frozen_scanned_files'])
        current = _scan_target_function(_scan_paths())
        for kind in ('definition', 'import', 'call', 'reference'):
            frozen_kind = set(enforcement['target_function_frozen_files'][kind])
            current_kind = {item['path'] for item in current[kind]}
            self.assertLessEqual(
                current_kind - frozen_kind,
                current_kind - frozen_files,
                f'new {kind} sites are only allowed in files absent from the frozen scan set',
            )

    def test_recorded_target_function_inventory_is_complete(self):
        _, _, loaded = _load_golden('scc_baseline.json')
        findings = loaded['validate_precheck_xml']
        self.assertIn('packages/prism-cli/prism_core/tt_evidence.py',
                      {item['path'] for item in findings['definition']})
        self.assertTrue(findings['call'])
        for kind in ('definition', 'import', 'call', 'reference'):
            for item in findings[kind]:
                self.assertIn(item['source_kind'], ('production', 'test', 'legacy_test'))
                self.assertTrue((ENGINE / item['path']).is_file(), item['path'])
        self.assertEqual(findings['definition'][0]['path'], 'packages/prism-cli/prism_core/tt_evidence.py')
        self.assertTrue(set(findings['definition'][0]) >= {'path', 'line', 'context', 'source_kind'})


def _scc_subset(current, allowed):
    """Every measured SCC must be covered by one frozen allowed cluster (no new cycles)."""
    return all(any(set(cluster) <= set(frozen) for frozen in allowed) for cluster in current)


if __name__ == '__main__':
    unittest.main()
