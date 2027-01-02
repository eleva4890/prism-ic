"""Tests for PRISM v6.0 PR 3: mandatory requirement_id linkage (P0-1) and causal/window calibration (P0-3)."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import canonical, digest
from prism_core.design_contract import (
    check_aggregates,
    qualification_jobs,
    signoff_blockers,
    unlinked_obligation_warnings,
    validate_contract,
)
from prism_core.obligations import (
    canonical_observation_window,
    closure_status,
    contract_items,
    normalize_evidence_ref,
    observation_window_matches,
    validate_observation_window,
)
from prism_core.pre_hg1_ralplan import _validate_hg2_closure_items, validate_ralplan_record
from prism_core.schemas import validate_structured_output
from prism_core.work_contract import (
    validate_integration_measurement,
    validate_work_measurement,
)
from prism_runtime.control_sensitivity import (
    _check_fault_scoping,
    _check_v2_target_inversion_and_windows,
    fixture_stimulus_diff,
)
from prism_runtime.hg1_precheck import diagnose
from prism_runtime.oracle_runner import ARTIFACT_MANIFEST_SCHEMA
from prism_runtime.pre_hg1_cache_keys import _compute_work_control_cache_key
from prism_runtime.pre_hg1_controls import (
    probe_integration_oracle_controls,
    probe_work_oracle_controls,
)
from prism_runtime.review_measurements import _point as render_point


def _case(n: int) -> dict:
    return {
        'input': f'verify/fixtures/g1/{n}',
        'sha256': sha256(str(n).encode()).hexdigest(),
        'expected': {'value': n * 2},
    }


def _droop_window(start: int = 1000, end: int = 1001000, scale: int = 1, unit: str = 'ns') -> dict:
    return {
        'window_kind': 'interval',
        'start_scaled': start,
        'end_scaled': end,
        'scale': scale,
        'unit': unit,
    }


def _droop_plan(
    *,
    schema: str = 'prism.design-contract/v2',
    observation_window: dict | None = None,
    obligation_override: dict | None = None,
    include_window: bool = True,
) -> dict:
    rule: dict = {
        'mode': 'deterministic',
        'node': 'W_sh',
        'check': 'droop_max',
        'metric': 'droop_mv',
        'owner': 'analog_owner',
        'stimulus': 'hold_1ms_leak',
        'window': 'hold_interval',
        'calculation': 'v_hold_delta',
        'rounding': 'exact',
        'invalid_policy': 'reject',
        'evidence': 'droop.dat',
        'direction': 'max',
        'limit_scaled': 2,
        'scale': 1,
        'unit': 'mV',
        'idealizations': [],
        'domain': {
            'temp': {'min': -40, 'max': 85, 'unit': 'C'},
            'corner': ['tt', 'ss'],
        },
        'conditions': {
            '0': {'temp': -40, 'corner': 'tt'},
            '1': {'temp': 85, 'corner': 'tt'},
            '2': {'temp': -40, 'corner': 'ss'},
            '3': {'temp': 85, 'corner': 'ss'},
        },
    }
    if include_window:
        rule['observation_window'] = _droop_window() if observation_window is None else observation_window
    obligation = {
        'id': 'OBL_DROOP',
        'node': 'W_sh',
        'check': 'droop_max',
        'requirement_id': 'R_DROOP',
        'summary': 'S/H droop <= 2 mV over 1 ms hold interval',
        'source': 'spec',
        'owner': 'analog_owner',
        'evidence': 'droop.dat',
        'criterion': 'all corners <= 2 mV',
        'scope': 'W_sh',
    }
    if obligation_override is not None:
        obligation = obligation_override
    return {
        'schema': 'prism.development-plan/v1',
        'epoch': 1,
        'atomic_gates': {
            'W_sh': {
                'recipe': 'r_sh',
                'oracle_cmd': 'verify/run_work.py',
                'testbench': 'verify/run_work.py',
                'corners': ['tt', 'ss'],
                'required_checks': ['droop_max', 'offset_ok'],
                'budget_axes': ['area'],
            },
        },
        'subagent_tasks': {
            'W_sh': {'write_scope': ['workspace/cells/W_sh/design.json']},
        },
        'design_contract': {
            'schema': schema,
            'requirements': {'R_DROOP': rule},
            'obligations': [obligation],
            'inspection': {'node': 'W_sh', 'schematic': 'top.sch', 'gds': 'top.gds'},
            'probes': {'functional': _case(1), 'environment': _case(2), 'feasibility': _case(3)},
            'qualification': {
                'R_DROOP': {
                    'kind': 'numeric',
                    'source': 'independent',
                    'cases': {'good': _case(4), 'bad': _case(5), 'boundary': _case(6), 'missing': _case(7)},
                },
            },
        },
    }


def _droop_bundle(
    plan: dict,
    *,
    observed_window: dict | None = None,
    include_observed_window: bool = True,
    value_mv: int = 1,
    independent_observed_window: dict | None = None,
    include_ind_window: bool = True,
) -> tuple[dict, dict, dict, dict, dict]:
    contract = plan['design_contract']
    rule = contract['requirements']['R_DROOP']
    item = contract_items(contract)[0]
    node, check = item['node'], item['check']
    keys = {
        'frozen_commit': 'a' * 40,
        'candidate_commit': 'b' * 40,
        'plan_sha256': digest(plan),
        'oracle_tree_sha256': 'd' * 64,
    }
    ev_bytes = b'droop-measured-data\n'
    ev_sha = sha256(ev_bytes).hexdigest()
    gds_bytes = b'gds-data\n'
    gds_sha = sha256(gds_bytes).hexdigest()
    sch_bytes = b'sch-data\n'
    sch_sha = sha256(sch_bytes).hexdigest()
    ind_bytes = b'ind-measured-data\n'
    ind_sha = sha256(ind_bytes).hexdigest()
    rule_sha = digest(rule)

    rows = {}
    for cid, pt in rule['conditions'].items():
        row: dict = {
            'point': pt,
            'contract_sha256': rule_sha,
            'valid': True,
            'file': rule['evidence'],
            'sha256': ev_sha,
            'idealizations': [],
            'value': value_mv,
        }
        if include_observed_window:
            row['observed_window'] = _droop_window() if observed_window is None else observed_window
        if 'independent_method' in rule and cid == '0':
            ind: dict = {
                'method': rule['independent_method'],
                'command': rule['independent_cmd'],
                'point': pt,
                'contract_sha256': rule_sha,
                'valid': True,
                'idealizations': [],
                'file': 'ind.dat',
                'sha256': ind_sha,
                'input_sha256': ev_sha,
                'value': value_mv,
            }
            if include_ind_window:
                ind['observed_window'] = (
                    _droop_window() if independent_observed_window is None else independent_observed_window
                )
            row['independent'] = ind
        rows[cid] = row

    doc = {
        **keys,
        'node': node,
        'schema': 'prism.review-measurements/v1',
        'closures': [{
            **keys,
            'check': check,
            'obligation_id': item['obligation_id'],
            'obligation_sha256': digest(item),
            'evidence': rule['evidence'],
            'sha256': ev_sha,
            'result': 'Pass',
        }],
        'requirements': {'R_DROOP': rows},
    }
    doc_bytes = canonical(doc)
    doc_sha = sha256(doc_bytes).hexdigest()
    files_map = {
        rule['evidence']: {'relpath': f'{node}/{rule["evidence"]}', 'bytes': len(ev_bytes), 'sha256': ev_sha},
        'top.gds': {'relpath': f'{node}/top.gds', 'bytes': len(gds_bytes), 'sha256': gds_sha},
        'top.sch': {'relpath': f'{node}/top.sch', 'bytes': len(sch_bytes), 'sha256': sch_sha},
        'prism_review.json': {'relpath': f'{node}/prism_review.json', 'bytes': len(doc_bytes), 'sha256': doc_sha},
    }
    artifacts = {
        rule['evidence']: ev_sha,
        'top.gds': gds_sha,
        'top.sch': sch_sha,
        'prism_review.json': doc_sha,
    }
    if 'independent_method' in rule:
        files_map['ind.dat'] = {'relpath': f'{node}/ind.dat', 'bytes': len(ind_bytes), 'sha256': ind_sha}
        artifacts['ind.dat'] = ind_sha
    archive = {
        'schema': ARTIFACT_MANIFEST_SCHEMA,
        **keys,
        'nodes': {node: {'files': files_map, 'total_bytes': sum(m['bytes'] for m in files_map.values())}},
    }
    report = {
        **keys,
        'artifact_manifest_sha256': digest(archive),
        'work_results': {
            node: {
                'measurement': {
                    'checks': {check: 'Pass', 'offset_ok': 'Pass', 'closure:' + digest(item): 'Pass'},
                    'metrics': {'droop_mv': value_mv},
                    'artifacts': artifacts,
                },
            },
        },
        'integration_results': {},
    }
    return item, report, {node: doc}, archive, {'gds': gds_sha}


def _git_init_and_commit(root: Path, files: dict[str, bytes]) -> str:
    for rel, raw in files.items():
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
    subprocess.run(['git', '-C', str(root), 'init', '-q'], check=True)
    subprocess.run(['git', '-C', str(root), 'config', 'user.email', 'test@example.com'], check=True)
    subprocess.run(['git', '-C', str(root), 'config', 'user.name', 'Test'], check=True)
    subprocess.run(['git', '-C', str(root), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(root), 'commit', '-q', '-m', 'init'], check=True)
    return subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()


def _sh_droop_control_files(
    plan: dict,
    *,
    good_payload: dict | None = None,
    bad_payload: dict | None = None,
    droop_good_payload: dict | None = None,
    expected_fail_doc: dict | None = None,
    good_window: dict | None = None,
    bad_window: dict | None = None,
    per_check: bool = False,
    omit_windows: bool = False,
    window_key: str = 'R_DROOP',
    override_doc_window_to_match_rule: bool = True,
) -> tuple[dict[str, bytes], dict, dict]:
    good = {'leak_pa': 10, 'offset_mv': 1} if good_payload is None else good_payload
    bad = {'leak_pa': 30, 'offset_mv': 1} if bad_payload is None else bad_payload
    g_win_lit = json.dumps(_droop_window() if good_window is None else good_window)
    b_win_lit = json.dumps(_droop_window() if bad_window is None else bad_window)
    oracle_src = (
        'import hashlib, json, os, pathlib\n'
        'def _canon(obj):\n'
        '    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")\n'
        'def _dig(obj):\n'
        '    return hashlib.sha256(_canon(obj)).hexdigest()\n'
        'd = json.loads(pathlib.Path("workspace/cells/W_sh/design.json").read_text())\n'
        'plan = json.loads(pathlib.Path("governance/plan.json").read_text())\n'
        'leak = d.get("leak_pa", 0)\n'
        'droop_mv = leak // 10\n'
        'offset_ok = d.get("offset_mv", 0) <= 5\n'
        'checks = {"droop_max": "Pass" if droop_mv <= 2 else "Fail", "offset_ok": "Pass" if offset_ok else "Fail"}\n'
        f'win = json.loads({g_win_lit!r}) if leak <= 10 else json.loads({b_win_lit!r})\n'
        'art_dir = pathlib.Path(os.environ["PRISM_ARTIFACTS_DIR"])\n'
        'art_dir.mkdir(parents=True, exist_ok=True)\n'
        'ev_bytes = b"droop-measured-data\\n"\n'
        '(art_dir / "droop.dat").write_bytes(ev_bytes)\n'
        'ev_sha = hashlib.sha256(ev_bytes).hexdigest()\n'
        'reqs_doc = {}\n'
        'for rid, rule in (plan.get("design_contract", {}).get("requirements") or {}).items():\n'
        '    if rule.get("node") != "W_sh":\n'
        '        continue\n'
        '    r_sha = _dig(rule)\n'
        f'    use_win = rule.get("observation_window") if {override_doc_window_to_match_rule!r} else win\n'
        '    rows = {}\n'
        '    for cid, pt in rule["conditions"].items():\n'
        '        row = {"point": pt, "contract_sha256": r_sha, "valid": True, "file": rule["evidence"], "sha256": ev_sha, "idealizations": [], "value": droop_mv}\n'
        '        if use_win is not None:\n'
        '            row["observed_window"] = use_win\n'
        '        rows[cid] = row\n'
        '    reqs_doc[rid] = rows\n'
        'doc = {\n'
        '    "schema": "prism.review-measurements/v1",\n'
        '    "node": "W_sh",\n'
        '    "frozen_commit": os.environ["PRISM_FROZEN_COMMIT"],\n'
        '    "candidate_commit": os.environ["PRISM_CANDIDATE_COMMIT"],\n'
        '    "plan_sha256": _dig(plan),\n'
        '    "oracle_tree_sha256": os.environ["PRISM_ORACLE_TREE_SHA256"],\n'
        '    "closures": [],\n'
        '    "requirements": reqs_doc,\n'
        '}\n'
        'doc_bytes = _canon(doc)\n'
        '(art_dir / "prism_review.json").write_bytes(doc_bytes)\n'
        'doc_sha = hashlib.sha256(doc_bytes).hexdigest()\n'
        'out = {\n'
        '  "schema": "prism.work-measurement/v1",\n'
        '  "work": "W_sh",\n'
        '  "recipe": "r_sh",\n'
        '  "corners": ["tt", "ss"],\n'
        '  "checks": checks,\n'
        '  "budget_usage": {"area": 10},\n'
        '  "metrics": {"droop_mv": droop_mv},\n'
        '  "artifacts": {"droop.dat": ev_sha, "prism_review.json": doc_sha},\n'
        '}\n'
        f'if not {omit_windows!r}:\n'
        f'  out["observed_windows"] = {{{window_key!r}: win}}\n'
        'print(json.dumps(out))\n'
    )
    budget = {'allocations': {'W_sh': {'area': 100}}}
    compiled = {'works': {'W_sh': {'bind_upstream_works': []}}}
    files: dict[str, bytes] = {
        'governance/plan.json': canonical(plan),
        'verify/run_work.py': oracle_src.encode('utf-8'),
        'workspace/cells/W_sh/design.json': canonical(good),
    }
    if per_check:
        files['verify/fixtures/W_sh/checks/droop_max/good/design.json'] = canonical(
            good if droop_good_payload is None else droop_good_payload,
        )
        files['verify/fixtures/W_sh/checks/droop_max/bad/design.json'] = canonical(bad)
        files['verify/fixtures/W_sh/checks/offset_ok/good/design.json'] = canonical(good)
        files['verify/fixtures/W_sh/checks/offset_ok/bad/design.json'] = canonical({'leak_pa': 10, 'offset_mv': 99})
        if expected_fail_doc is not None:
            files['verify/fixtures/W_sh/checks/droop_max/expected-fail.json'] = canonical(expected_fail_doc)
        files['verify/fixtures/W_sh/checks/offset_ok/expected-fail.json'] = canonical({
            'expected_fail_checks': ['offset_ok'],
            'fault_files': ['workspace/cells/W_sh/design.json'],
            'fault_keys': {'workspace/cells/W_sh/design.json': ['offset_mv']},
        })
    else:
        files['verify/fixtures/W_sh/good/design.json'] = canonical(good)
        files['verify/fixtures/W_sh/bad/design.json'] = canonical(bad)
        if expected_fail_doc is not None:
            files['verify/fixtures/W_sh/expected-fail.json'] = canonical(expected_fail_doc)
    return files, budget, compiled


class V6Pr3LinkageTests(unittest.TestCase):
    def test_v2_requires_requirement_id_or_non_numeric_kind_without_bypass(self):
        plan_ok = _droop_plan()
        validate_contract(plan_ok)
        self.assertEqual(unlinked_obligation_warnings(plan_ok), [])

        # Missing both requirement_id and non_numeric_kind rejected in v2.
        obl_missing = {
            k: v for k, v in plan_ok['design_contract']['obligations'][0].items()
            if k != 'requirement_id'
        }
        plan_missing = _droop_plan(obligation_override=obl_missing)
        with self.assertRaisesRegex(ValueError, 'requires requirement_id or explicit non_numeric_kind'):
            validate_contract(plan_missing)
        warns = unlinked_obligation_warnings(plan_missing)
        self.assertEqual(len(warns), 1)
        self.assertEqual(warns[0]['code'], 'obligation_missing_requirement_id')
        self.assertEqual(warns[0]['severity'], 'error')
        self.assertEqual(warns[0]['candidate_requirement_ids'], ['R_DROOP'])

        # Setting both requirement_id and non_numeric_kind rejected AND reported by unlinked_obligation_warnings (P2-7).
        obl_both = {
            **plan_ok['design_contract']['obligations'][0],
            'non_numeric_kind': 'structural_drc',
            'non_numeric_reason': 'not allowed alongside requirement_id',
        }
        plan_both = _droop_plan(obligation_override=obl_both)
        with self.assertRaisesRegex(ValueError, 'cannot declare both'):
            validate_contract(plan_both)
        warns_both = unlinked_obligation_warnings(plan_both)
        self.assertEqual(len(warns_both), 1)
        self.assertEqual(warns_both[0]['code'], 'obligation_conflicting_linkage')
        self.assertEqual(warns_both[0]['severity'], 'error')

        # P1-3: Anti-bypass catches raw, ./, trailing whitespace, and case-folded evidence collisions.
        self.assertEqual(normalize_evidence_ref('./DROOP.DAT '), 'droop.dat')
        for ev_trick in ('droop.dat', './droop.dat', 'droop.dat ', 'DROOP.DAT'):
            obl_bypass = {
                'id': 'OBL_DRC',
                'node': 'W_sh',
                'check': 'offset_ok',
                'non_numeric_kind': 'structural_drc',
                'non_numeric_reason': 'trying to bypass droop requirement',
                'summary': 'Claims DRC only',
                'source': 'spec',
                'owner': 'layout_owner',
                'evidence': ev_trick,
                'criterion': 'clean',
                'scope': 'W_sh',
            }
            with self.assertRaisesRegex(ValueError, 'cannot share measurement evidence', msg=f'trick={ev_trick!r}'):
                validate_contract(_droop_plan(obligation_override=obl_bypass))

        # P3-10: Dangling requirement_id reports offending id and descriptive message.
        obl_dangling = {**plan_ok['design_contract']['obligations'][0], 'requirement_id': 'R_MISSING'}
        warns_d = unlinked_obligation_warnings(_droop_plan(obligation_override=obl_dangling))
        self.assertEqual(warns_d[0]['requirement_id'], 'R_MISSING')
        self.assertIn('R_MISSING', warns_d[0]['message'])

        # Valid structural obligation with distinct evidence passes v2.
        obl_struct = {
            'id': 'OBL_DRC',
            'node': 'W_sh',
            'check': 'offset_ok',
            'non_numeric_kind': 'structural_drc',
            'non_numeric_reason': 'DRC geometry rule check',
            'summary': 'DRC clean',
            'source': 'spec',
            'owner': 'layout_owner',
            'evidence': 'drc.rpt',
            'criterion': 'clean',
            'scope': 'W_sh',
        }
        plan_struct = _droop_plan(obligation_override=obl_struct)
        validate_contract(plan_struct)
        self.assertEqual(unlinked_obligation_warnings(plan_struct), [])

        # Structural obligation on a numeric check emits advisory warning.
        obl_struct_same_chk = {**obl_struct, 'check': 'droop_max'}
        plan_adv = _droop_plan(obligation_override=obl_struct_same_chk)
        validate_contract(plan_adv)
        adv_warns = unlinked_obligation_warnings(plan_adv)
        self.assertEqual(len(adv_warns), 1)
        self.assertEqual(adv_warns[0]['code'], 'obligation_non_numeric_on_numeric_check')
        self.assertEqual(adv_warns[0]['severity'], 'advisory')

    def test_v1_unlinked_obligation_warns_in_precheck_and_ralplan(self):
        obl_unlinked = {
            'id': 'OBL_LEGACY',
            'node': 'W_sh',
            'check': 'droop_max',
            'summary': 'Legacy obligation without requirement_id',
            'source': 'spec',
            'owner': 'analog_owner',
            'evidence': 'droop.dat',
            'criterion': 'all corners <= 2 mV',
            'scope': 'W_sh',
        }
        plan_v1 = _droop_plan(
            schema='prism.design-contract/v1',
            include_window=False,
            obligation_override=obl_unlinked,
        )
        validate_contract(plan_v1)
        warns = unlinked_obligation_warnings(plan_v1)
        self.assertEqual(len(warns), 1)
        self.assertEqual(warns[0]['code'], 'obligation_missing_requirement_id')
        self.assertEqual(warns[0]['severity'], 'warning')

        with TemporaryDirectory() as td:
            root = Path(td)
            commit = _git_init_and_commit(root, {
                'governance/plan.json': canonical(plan_v1),
                'governance/dag.yaml': b'nodes: []\n',
                'verify/run_work.py': b'print("{}")\n',
            })
            diag = diagnose(root, revision=commit)
            self.assertEqual(diag['obligation_warnings'], warns)

        models = {
            'prism-architect': 'openai-codex/gpt-6.2-sol:medium',
            'prism-builder': 'openai-codex/gpt-6.2-sol:medium',
            'prism-reviewer': 'anthropic/claude-opus-4-7:high',
        }
        payload = {
            'model': models['prism-reviewer'],
            'snapshot_sha256': '1' * 64,
            'verdict': 'APPROVE',
            'requires_repo_edit': False,
            'p0_loopholes': [],
            'p1_findings': [],
            'hg2_closure_items': [{
                'id': 'C1',
                'node': 'W_sh',
                'check': 'droop_max',
                'summary': 'Check droop over 1 ms hold window',
                'rationale': 'Matches R_DROOP',
                'requirement_id': 'R_DROOP',
            }],
            'macro_guards_verified': True,
            'rationale': 'Looks clean',
        }
        res = validate_structured_output('critic_review', payload, plan=plan_v1, models=models)
        self.assertTrue(res['valid'], res)

        # Verify _validate_hg2_closure_items accepts optional requirement_id and validate_ralplan_record emits advisories.
        _validate_hg2_closure_items([{
            'id': 'C1',
            'node': 'W_sh',
            'check': 'droop_max',
            'summary': 'Check droop over 1 ms hold window',
            'rationale': 'Matches R_DROOP',
            'requirement_id': 'R_DROOP',
        }], 'critic')
        from tests.test_pre_hg1 import _build_ralplan_from_evidence, _init_chip_repo, _sample_intent
        from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass
        with TemporaryDirectory() as td_ral:
            r_root = Path(td_ral) / 'chip'
            r_sha = _init_chip_repo(r_root)
            r_ev = run_ralplan_evidence_pass(r_root, r_sha)
            r_plan = json.loads((r_root / 'governance/plan.json').read_text(encoding='utf-8'))
            w_id = next(iter(r_plan['atomic_gates']))
            chk_id = r_plan['atomic_gates'][w_id]['required_checks'][0]
            r_plan['design_contract'] = {
                'schema': 'prism.design-contract/v1',
                'requirements': {
                    'R1': {
                        'node': w_id, 'check': chk_id, 'metric': 'm1', 'owner': 'o',
                        'stimulus': 's', 'window': 'w', 'calculation': 'c', 'rounding': 'exact',
                        'invalid_policy': 'reject', 'evidence': 'm1.dat', 'direction': 'min',
                        'limit_scaled': 1, 'scale': 1, 'unit': 'V', 'mode': 'deterministic',
                        'idealizations': [],
                        'domain': {'corner': ['tt']}, 'conditions': {'0': {'corner': 'tt'}},
                    },
                },
                'obligations': [
                    {
                        'id': 'OBL_1', 'node': w_id, 'check': chk_id, 'summary': 'Unlinked v1 obligation',
                        'source': 'spec', 'owner': 'o', 'evidence': 'm1.dat', 'criterion': '>= 1 V', 'scope': w_id,
                    },
                    {
                        'id': 'OBL_NN', 'node': w_id, 'check': chk_id,
                        'non_numeric_kind': 'structural_drc', 'non_numeric_reason': 'geometry check',
                        'summary': 'Non-numeric on numeric check',
                        'source': 'spec', 'owner': 'o', 'evidence': 'drc.rpt', 'criterion': 'clean', 'scope': w_id,
                    },
                ],
                'probes': {'functional': _case(1), 'environment': _case(2), 'feasibility': _case(3)},
                'qualification': {
                    'R1': {
                        'kind': 'numeric', 'source': 'independent',
                        'cases': {'good': _case(4), 'bad': _case(5), 'boundary': _case(6), 'missing': _case(7)},
                    },
                },
            }
            observed = [
                {
                    'node': node,
                    'case': label,
                    'command': cmd,
                    'input': case['input'],
                    'input_sha256': case['sha256'],
                    'command_sha256': '3' * 64,
                    'valid': True,
                    'result': case['expected'],
                    'result_sha256': digest(case['expected']),
                }
                for node, label, cmd, case in qualification_jobs(r_plan)
            ]
            g1_meas = {
                'schema': 'prism.l1-measurement/v1',
                'recipe': 'g1/v1',
                'corners': ['tt'],
                'metrics': {'functional': 1, 'environment': 1, 'feasibility': 1},
                'blockers': [],
                'raw_sha256': '4' * 64,
                'visuals': [],
                'observed_controls': observed,
            }
            ral = _build_ralplan_from_evidence(_sample_intent(1), r_ev)
            ws = ral['iterations'][-1]['walking_skeleton_evidence']
            ws['g1_measurement'] = g1_meas
            ws['l1_measurement_sha256'] = digest(g1_meas)
            ws['plan_sha256'] = digest(r_plan)
            ws['oracle_controls_passed'] = True
            ws['integration_controls_present'] = True
            ws['integration_controls_passed'] = True
            ral['iterations'][-1]['critic_review']['hg2_closure_items'] = [{
                'id': 'C1', 'node': w_id, 'check': chk_id,
                'summary': 'Track R1', 'rationale': 'Matches R1', 'requirement_id': 'R1',
            }]
            ral_out = validate_ralplan_record(ral, plan=r_plan)
            codes = {a.get('code') for a in ral_out['advisories']}
            self.assertIn('ADV-UNLINKED-OBLIGATION', codes)
            self.assertIn('ADV-NON-NUMERIC-ON-NUMERIC-CHECK', codes)


class V6Pr3ObservationWindowAndCausalControlTests(unittest.TestCase):
    def test_observation_window_validation_and_exact_scaling(self):
        self.assertEqual(
            canonical_observation_window(_droop_window(1000000, 1001000000, 1000, 'ns')),
            canonical_observation_window(_droop_window(1000, 1001000, 1, 'ns')),
        )
        self.assertTrue(observation_window_matches(
            _droop_window(1000, 1001000, 1, 'ns'),
            _droop_window(1000000, 1001000000, 1000, 'ns'),
        ))
        self.assertFalse(observation_window_matches(
            _droop_window(1000, 1001000, 1, 'ns'),
            _droop_window(0, 1000, 1, 'ns'),
        ))
        self.assertFalse(observation_window_matches(
            _droop_window(1000, 1001000, 1, 'ns'),
            _droop_window(1000, 1001000, 1, 'us'),
        ))
        self.assertTrue(observation_window_matches(
            {'window_kind': 'instant', 'at_scaled': 500, 'scale': 10, 'unit': 'ns'},
            {'window_kind': 'instant', 'at_scaled': 50, 'scale': 1, 'unit': 'ns'},
        ))
        self.assertTrue(observation_window_matches({'window_kind': 'static'}, None))
        self.assertFalse(observation_window_matches(
            {'window_kind': 'static'},
            {'window_kind': 'instant', 'at_scaled': 0, 'scale': 1, 'unit': 'ns'},
        ))

        for bad_win in (
            {'window_kind': 'static', 'extra': 1},
            {'window_kind': 'interval', 'start_scaled': 10, 'end_scaled': 10, 'scale': 1, 'unit': 'ns'},
            {'window_kind': 'interval', 'start_scaled': 0, 'end_scaled': 10, 'scale': 0, 'unit': 'ns'},
            {'window_kind': 'interval', 'start_scaled': 0.0, 'end_scaled': 10, 'scale': 1, 'unit': 'ns'},
            {'window_kind': 'instant', 'at_scaled': True, 'scale': 1, 'unit': 'ns'},
        ):
            with self.assertRaises(ValueError):
                validate_observation_window(bad_win)

        # Missing observation_window fails v2 contract validation.
        with self.assertRaisesRegex(ValueError, 'requires explicit observation_window'):
            validate_contract(_droop_plan(include_window=False))

        # Work & integration measurement schemas validate observed_windows.
        base_work = {
            'schema': 'prism.work-measurement/v1',
            'work': 'W_sh',
            'recipe': 'r_sh',
            'corners': ['tt'],
            'checks': {'droop_max': 'Pass'},
            'metrics': {'droop_mv': 1},
            'budget_usage': {'area': 10},
            'artifacts': {'design': '2' * 64},
            'observed_windows': {'R_DROOP': _droop_window()},
        }
        validate_work_measurement(base_work)
        with self.assertRaises(ValueError):
            validate_work_measurement({**base_work, 'observed_windows': {'R_DROOP': {'window_kind': 'bad'}}})

        base_integ = {
            'schema': 'prism.integration-measurement/v1',
            'node': 'I_top',
            'recipe': 'ri',
            'corners': ['tt'],
            'checks': {'top_ok': 'Pass'},
            'metrics': {},
            'artifacts': {'top': '3' * 64},
            'observed_windows': {'I_REQ': {'window_kind': 'static'}},
        }
        validate_integration_measurement(base_integ)

        # P2-5: check_aggregates detects contradiction across scale-equivalent observation_windows.
        r1 = deepcopy(_droop_plan()['design_contract']['requirements']['R_DROOP'])
        r2 = deepcopy(r1)
        r2['observation_window'] = _droop_window(1000000, 1001000000, 1000, 'ns')
        pt = r1['conditions']['0']
        r1['conditions'] = {'0': pt}
        r2['conditions'] = {'0': pt}
        with self.assertRaisesRegex(ValueError, 'contradictory readings'):
            check_aggregates(
                {'R1': r1, 'R2': r2},
                {
                    'R1': {'0': {'point': pt, 'value': 1}},
                    'R2': {'0': {'point': pt, 'value': 2}},
                },
                {},
            )

    def test_sh_droop_hg2_closure_signoff_and_review_point_enforce_window(self):
        plan = _droop_plan()
        item, report, docs, archive, extra = _droop_bundle(plan, include_observed_window=False)
        status_missing = closure_status(
            item, report=report, documents=docs, archive=archive,
            archive_sha=report['artifact_manifest_sha256'], contract=plan['design_contract'],
        )
        self.assertEqual(status_missing, 'unverified')
        blockers_missing = signoff_blockers(
            plan, report, docs, archive, report['artifact_manifest_sha256'], extra['gds'],
        )
        self.assertTrue(any('observed_window' in b for b in blockers_missing), blockers_missing)
        rule = plan['design_contract']['requirements']['R_DROOP']
        pt_status, *_ = render_point(
            rule, rule['conditions']['0'], docs['W_sh']['requirements']['R_DROOP']['0'],
            archive['nodes']['W_sh']['files'], None,
        )
        self.assertEqual(pt_status, 'unmatched')

        # P3-14: Unvalidated v2 plan missing observation_window fails closed in closure_status and signoff_blockers.
        plan_no_win = _droop_plan(include_window=False)
        item_nw, report_nw, docs_nw, archive_nw, extra_nw = _droop_bundle(plan_no_win, include_observed_window=False)
        self.assertEqual(
            closure_status(
                item_nw, report=report_nw, documents=docs_nw, archive=archive_nw,
                archive_sha=report_nw['artifact_manifest_sha256'], contract=plan_no_win['design_contract'],
            ),
            'unverified',
        )
        self.assertTrue(any('observation_window' in b for b in signoff_blockers(
            plan_no_win, report_nw, docs_nw, archive_nw, report_nw['artifact_manifest_sha256'], extra_nw['gds'],
        )))

        # Wrong window (0..1000 ns instead of 1000..1001000 ns) fails closure and signoff.
        item_w, report_w, docs_w, archive_w, extra_w = _droop_bundle(
            plan, observed_window=_droop_window(0, 1000, 1, 'ns'),
        )
        self.assertEqual(
            closure_status(
                item_w, report=report_w, documents=docs_w, archive=archive_w,
                archive_sha=report_w['artifact_manifest_sha256'], contract=plan['design_contract'],
            ),
            'unverified',
        )
        self.assertTrue(any('observed_window' in b for b in signoff_blockers(
            plan, report_w, docs_w, archive_w, report_w['artifact_manifest_sha256'], extra_w['gds'],
        )))

        # Scaled-equivalent window closes cleanly.
        item_ok, report_ok, docs_ok, archive_ok, extra_ok = _droop_bundle(
            plan, observed_window=_droop_window(1000000, 1001000000, 1000, 'ns'),
        )
        self.assertEqual(
            closure_status(
                item_ok, report=report_ok, documents=docs_ok, archive=archive_ok,
                archive_sha=report_ok['artifact_manifest_sha256'], contract=plan['design_contract'],
            ),
            'closed',
        )
        self.assertEqual(
            signoff_blockers(
                plan, report_ok, docs_ok, archive_ok, report_ok['artifact_manifest_sha256'], extra_ok['gds'],
            ),
            [],
        )

        # Independent measurement window mismatch also blocks closure & signoff.
        plan_ind = deepcopy(plan)
        plan_ind['design_contract']['requirements']['R_DROOP'].update(
            independent_method='second_solver',
            independent_cmd='verify/run_ind.py',
        )
        item_i, report_i, docs_i, archive_i, extra_i = _droop_bundle(
            plan_ind, independent_observed_window=_droop_window(0, 1000, 1, 'ns'),
        )
        self.assertEqual(
            closure_status(
                item_i, report=report_i, documents=docs_i, archive=archive_i,
                archive_sha=report_i['artifact_manifest_sha256'], contract=plan_ind['design_contract'],
            ),
            'unverified',
        )
        self.assertTrue(any('independent' in b for b in signoff_blockers(
            plan_ind, report_i, docs_i, archive_i, report_i['artifact_manifest_sha256'], extra_i['gds'],
        )))

    def test_v2_review_bypasses_are_closed(self):
        plan = _droop_plan()
        # P0-1: Direct call with missing measurements fails closed and never fabricates verified_rids.
        err_both_none, rids_both_none = _check_v2_target_inversion_and_windows(
            plan, 'W_sh', check_id=None, expected_set={'droop_max'},
            allow_extra=False, good_meas=None, bad_meas=None, label='W_sh/whole_work',
        )
        self.assertIsNotNone(err_both_none)
        self.assertEqual(rids_both_none, [])

        # P0-2: Duplicate JSON keys, added/deleted JSON, and uppercase .JSON bypasses rejected in strict_v2.
        d_dup = fixture_stimulus_diff(
            {'design.json': b'{"leak_pa":10,"offset_mv":1,"offset_mv":1}'},
            {'design.json': b'{"leak_pa":30,"offset_mv":1}'},
        )
        self.assertIn('strict JSON', _check_fault_scoping(
            'W_sh/whole_work', d_dup, has_baseline=True,
            fault_files=['design.json'], fault_keys=None, strict_v2=True,
        ) or '')
        d_add = fixture_stimulus_diff({}, {'extra.json': b'{"x":1}'})
        self.assertIn('add or delete JSON', _check_fault_scoping(
            'W_sh/whole_work', d_add, has_baseline=True,
            fault_files=['extra.json'], fault_keys=None, strict_v2=True,
        ) or '')
        d_upper = fixture_stimulus_diff({'design.JSON': b'{"leak_pa":10}'}, {'design.JSON': b'{"leak_pa":30}'})
        self.assertIn('fault_keys', _check_fault_scoping(
            'W_sh/whole_work', d_upper, has_baseline=True,
            fault_files=['design.JSON'], fault_keys=None, strict_v2=True,
        ) or '')

        # P1-4: v2 cache key schema bumped to v3 (distinct from v1 v2 key even on the EXACT same v2 plan).
        files_k, compiled_k = _sh_droop_control_files(plan), {'works': {'W_sh': {'bind_upstream_works': []}}}
        plan_v2_key = deepcopy(plan)
        k_schema_v3 = _compute_work_control_cache_key('W_sh', files_k[0], plan_v2_key, compiled_k, check_mode='full')
        # Mutating only schema v2->v1 produces identical governance_semantic.design_contract_sha256 only if we patch digest;
        # instead verify the exact dict hashed by _compute_work_control_cache_key uses schema v3 for v2 and v2 for v1.
        from unittest.mock import patch
        seen_schemas: list[str] = []
        import prism_runtime.pre_hg1_cache_keys as _ck_mod
        _orig_ck_digest = _ck_mod.digest

        def _capture_digest(obj):
            if isinstance(obj, dict) and str(obj.get('schema', '')).startswith('prism.pre-hg1-work-cache-key/'):
                seen_schemas.append(obj['schema'])
            return _orig_ck_digest(obj)

        with patch.object(_ck_mod, 'digest', side_effect=_capture_digest):
            _compute_work_control_cache_key('W_sh', files_k[0], plan, compiled_k, check_mode='full')
            plan_v1_k = _droop_plan(schema='prism.design-contract/v1', include_window=False)
            _compute_work_control_cache_key('W_sh', files_k[0], plan_v1_k, compiled_k, check_mode='full')
        self.assertEqual(len(k_schema_v3), 64)
        self.assertEqual(seen_schemas, ['prism.pre-hg1-work-cache-key/v3', 'prism.pre-hg1-work-cache-key/v2'])

        # P2-6: Static requirement rejects non-static observed_windows and requires explicit reason in v2.
        plan_static_bare = _droop_plan(observation_window={'window_kind': 'static'})
        with self.assertRaisesRegex(ValueError, 'reason'):
            validate_contract(plan_static_bare)
        plan_static = _droop_plan(observation_window={'window_kind': 'static', 'reason': 'DC operating point metric'})
        validate_contract(plan_static)
        meas_ok = {'checks': {'droop_max': 'Pass', 'offset_ok': 'Pass'}, 'observed_windows': {'R_DROOP': _droop_window()}}
        meas_bad = {'checks': {'droop_max': 'Fail', 'offset_ok': 'Pass'}, 'observed_windows': {'R_DROOP': _droop_window()}}
        err_st, rids_st = _check_v2_target_inversion_and_windows(
            plan_static, 'W_sh', check_id=None, expected_set={'droop_max'},
            allow_extra=False, good_meas=meas_ok, bad_meas=meas_bad, label='W_sh/whole_work',
        )
        self.assertIn('non-static', err_st or '')
        self.assertEqual(rids_st, [])

        # PR22-5(c): v2 obligation rejects unknown fields.
        plan_extra_obl = deepcopy(plan)
        plan_extra_obl['design_contract']['obligations'][0]['extra_field'] = 1
        with self.assertRaisesRegex(ValueError, 'unknown obligation fields'):
            validate_contract(plan_extra_obl)

    def test_v2_controls_enforce_window_fault_keys_no_allow_extra_and_inversion(self):
        plan = _droop_plan()
        ef_ok = {
            'expected_fail_checks': ['droop_max'],
            'fault_files': ['workspace/cells/W_sh/design.json'],
            'fault_keys': {'workspace/cells/W_sh/design.json': ['leak_pa']},
        }

        # 1. Valid window + fault_keys + clean inversion passes and records verified_window_requirements.
        files_ok, budget, compiled = _sh_droop_control_files(
            plan, expected_fail_doc=ef_ok,
            good_window=_droop_window(1000000, 1001000000, 1000, 'ns'),
            bad_window=_droop_window(1000, 1001000, 1, 'ns'),
        )
        res_ok = probe_work_oracle_controls(files_ok, plan, budget, compiled, 'a' * 40, ['W_sh'], max_workers=1, timeout=15, include_sensitivity=True)
        self.assertTrue(res_ok['passed'], res_ok)
        self.assertEqual(res_ok['sensitivity_summary'][0]['verified_window_requirements'], ['R_DROOP'])

        # 2a. Wrong window on bad control fails even though good=Pass and bad=Fail.
        files_bad_win, budget, compiled = _sh_droop_control_files(
            plan, expected_fail_doc=ef_ok, bad_window=_droop_window(0, 1000, 1, 'ns'),
        )
        res_bad_win = probe_work_oracle_controls(files_bad_win, plan, budget, compiled, 'a' * 40, ['W_sh'], max_workers=1, timeout=15, include_sensitivity=True)
        self.assertFalse(res_bad_win['passed'])
        self.assertIn('observed_windows', res_bad_win['results']['W_sh']['detail'])

        # 2b. Wrong window on good control fails even though good=Pass and bad=Fail.
        files_good_win, budget, compiled = _sh_droop_control_files(
            plan, expected_fail_doc=ef_ok, good_window=_droop_window(0, 1000, 1, 'ns'),
        )
        res_good_win = probe_work_oracle_controls(files_good_win, plan, budget, compiled, 'a' * 40, ['W_sh'], max_workers=1, timeout=15, include_sensitivity=True)
        self.assertFalse(res_good_win['passed'])
        self.assertIn('good control measurement missing or mismatched observed_windows', res_good_win['results']['W_sh']['detail'])

        # 3. Missing observed_windows fails.
        files_no_win, budget, compiled = _sh_droop_control_files(plan, expected_fail_doc=ef_ok, omit_windows=True)
        res_no_win = probe_work_oracle_controls(files_no_win, plan, budget, compiled, 'a' * 40, ['W_sh'], max_workers=1, timeout=15)
        self.assertFalse(res_no_win['passed'])
        self.assertIn('observed_windows', res_no_win['results']['W_sh']['detail'])

        # 4. Missing fault_keys on modified JSON file rejected in v2.
        files_no_fk, budget, compiled = _sh_droop_control_files(
            plan,
            expected_fail_doc={'expected_fail_checks': ['droop_max'], 'fault_files': ['workspace/cells/W_sh/design.json']},
        )
        res_no_fk = probe_work_oracle_controls(files_no_fk, plan, budget, compiled, 'a' * 40, ['W_sh'], max_workers=1, timeout=15)
        self.assertFalse(res_no_fk['passed'])
        self.assertIn('fault_keys', res_no_fk['results']['W_sh']['detail'])

        # 5. allow_additional_failures=true forbidden in v2.
        files_extra, budget, compiled = _sh_droop_control_files(
            plan, expected_fail_doc={**ef_ok, 'allow_additional_failures': True},
        )
        res_extra = probe_work_oracle_controls(files_extra, plan, budget, compiled, 'a' * 40, ['W_sh'], max_workers=1, timeout=15)
        self.assertFalse(res_extra['passed'])
        self.assertIn('allow_additional_failures', res_extra['results']['W_sh']['detail'])

        # 6. per_check control where ONLY droop_max/good fails sibling offset_ok passes _judge and fails inversion check (P2-8).
        files_inv, budget, compiled = _sh_droop_control_files(
            plan,
            expected_fail_doc={
                'expected_fail_checks': ['droop_max'],
                'fault_files': ['workspace/cells/W_sh/design.json'],
                'fault_keys': {'workspace/cells/W_sh/design.json': ['leak_pa', 'offset_mv']},
            },
            droop_good_payload={'leak_pa': 10, 'offset_mv': 99},
            per_check=True,
        )
        res_inv = probe_work_oracle_controls(files_inv, plan, budget, compiled, 'a' * 40, ['W_sh'], max_workers=1, timeout=15)
        self.assertFalse(res_inv['passed'])
        self.assertIn('good control fixture failed required check', res_inv['results']['W_sh']['detail'])

        # 7. Two windowed requirements sharing (W_sh, droop_max) with IDENTICAL windows
        # still cannot rely on check-name key alone (PR22-5b).
        plan_amb = deepcopy(plan)
        r2 = deepcopy(plan_amb['design_contract']['requirements']['R_DROOP'])
        plan_amb['design_contract']['requirements']['R_DROOP_2'] = r2
        files_amb, budget, compiled = _sh_droop_control_files(
            plan_amb, expected_fail_doc=ef_ok, window_key='droop_max',
        )
        res_amb = probe_work_oracle_controls(files_amb, plan_amb, budget, compiled, 'a' * 40, ['W_sh'], max_workers=1, timeout=15)
        self.assertFalse(res_amb['passed'])
        self.assertIn('observed_windows', res_amb['results']['W_sh']['detail'])

        # 8. Integration control rejects missing fault_keys, allow_additional_failures, wrong and missing observed_windows.
        integ_plan = {
            'schema': 'prism.development-plan/v1', 'epoch': 1,
            'dag': {'integration_nodes': ['I_top']},
            'atomic_gates': {},
            'integration_gate': {
                'node': 'I_top', 'recipe': 'ri', 'oracle_cmd': 'verify/run_integ.py',
                'corners': ['tt'], 'required_checks': ['top_ok'], 'budget_axes': [],
            },
            'subagent_tasks': {},
            'design_contract': {
                'schema': 'prism.design-contract/v2',
                'requirements': {
                    'R_TOP': {
                        'mode': 'deterministic', 'node': 'I_top', 'check': 'top_ok',
                        'metric': 'delay_ns', 'owner': 'top_owner', 'stimulus': 'step',
                        'window': 't_win', 'calculation': 'delta', 'rounding': 'exact',
                        'invalid_policy': 'reject', 'evidence': 'top.dat',
                        'direction': 'max', 'limit_scaled': 20, 'scale': 1, 'unit': 'ns',
                        'idealizations': [],
                        'domain': {'corner': ['tt']},
                        'conditions': {'0': {'corner': 'tt'}},
                        'observation_window': _droop_window(10, 20, 1, 'ns'),
                    },
                },
            },
        }

        def _integ_oracle(obs_expr: str) -> bytes:
            return (
                'import hashlib, json, os, pathlib\n'
                'def _canon(o):\n'
                '    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")\n'
                'def _dig(o):\n'
                '    return hashlib.sha256(_canon(o)).hexdigest()\n'
                'd = json.loads(pathlib.Path("top.json").read_text())\n'
                'plan = json.loads(pathlib.Path("governance/plan.json").read_text())\n'
                'ok = d.get("v", 0) >= 5\n'
                'val = 15 if ok else 25\n'
                'art_dir = pathlib.Path(os.environ["PRISM_ARTIFACTS_DIR"])\n'
                'art_dir.mkdir(parents=True, exist_ok=True)\n'
                'ev_b = b"top-ev\\n"\n'
                '(art_dir / "top.dat").write_bytes(ev_b)\n'
                'ev_sha = hashlib.sha256(ev_b).hexdigest()\n'
                'rule = plan["design_contract"]["requirements"]["R_TOP"]\n'
                'doc = {\n'
                '    "schema": "prism.review-measurements/v1", "node": "I_top",\n'
                '    "frozen_commit": os.environ["PRISM_FROZEN_COMMIT"],\n'
                '    "candidate_commit": os.environ["PRISM_CANDIDATE_COMMIT"],\n'
                '    "plan_sha256": _dig(plan),\n'
                '    "oracle_tree_sha256": os.environ["PRISM_ORACLE_TREE_SHA256"],\n'
                '    "closures": [],\n'
                '    "requirements": {"R_TOP": {"0": {"point": {"corner": "tt"}, "contract_sha256": _dig(rule), "valid": True, "file": "top.dat", "sha256": ev_sha, "idealizations": [], "value": 15, "observed_window": rule["observation_window"]}}},\n'
                '}\n'
                'doc_b = _canon(doc)\n'
                '(art_dir / "prism_review.json").write_bytes(doc_b)\n'
                'doc_sha = hashlib.sha256(doc_b).hexdigest()\n'
                'out = {"schema": "prism.integration-measurement/v1", "node": "I_top", '
                '"recipe": "ri", "corners": ["tt"], "checks": {"top_ok": "Pass" if ok else "Fail"}, '
                '"metrics": {"delay_ns": val}, "artifacts": {"top.dat": ev_sha, "prism_review.json": doc_sha}}\n'
                f'{obs_expr}\n'
                'print(json.dumps(out))\n'
            ).encode('utf-8')

        integ_files = {
            'governance/plan.json': canonical(integ_plan),
            'verify/run_integ.py': _integ_oracle(
                'out["observed_windows"] = {"R_TOP": {"window_kind":"interval","start_scaled":10,"end_scaled":20,"scale":1,"unit":"ns"}}'
            ),
            'verify/fixtures/I_top/good/top.json': canonical({'v': 10}),
            'verify/fixtures/I_top/bad/top.json': canonical({'v': 1}),
            'verify/fixtures/I_top/expected-fail.json': canonical({
                'expected_fail_checks': ['top_ok'],
                'fault_files': ['top.json'],
            }),
        }
        res_i_nofk = probe_integration_oracle_controls(integ_files, integ_plan, 'a' * 40, timeout=15)
        self.assertFalse(res_i_nofk['passed'])
        self.assertIn('fault_keys', res_i_nofk['detail'])

        integ_files_ok = {
            **integ_files,
            'verify/fixtures/I_top/expected-fail.json': canonical({
                'expected_fail_checks': ['top_ok'],
                'fault_files': ['top.json'],
                'fault_keys': {'top.json': ['v']},
            }),
        }
        res_i_ok = probe_integration_oracle_controls(integ_files_ok, integ_plan, 'a' * 40, timeout=15)
        self.assertTrue(res_i_ok['passed'], res_i_ok)

        integ_files_allow = {
            **integ_files,
            'verify/fixtures/I_top/expected-fail.json': canonical({
                'expected_fail_checks': ['top_ok'],
                'fault_keys': {'top.json': ['v']},
                'allow_additional_failures': True,
            }),
        }
        res_i_allow = probe_integration_oracle_controls(integ_files_allow, integ_plan, 'a' * 40, timeout=15)
        self.assertFalse(res_i_allow['passed'])
        self.assertIn('allow_additional_failures', res_i_allow['detail'])

        integ_files_bad_win = {
            **integ_files_ok,
            'verify/run_integ.py': _integ_oracle(
                'out["observed_windows"] = {"R_TOP": {"window_kind":"interval","start_scaled":0,"end_scaled":10,"scale":1,"unit":"ns"}}'
            ),
        }
        res_i_bwin = probe_integration_oracle_controls(integ_files_bad_win, integ_plan, 'a' * 40, timeout=15)
        self.assertFalse(res_i_bwin['passed'])
        self.assertIn('observed_windows', res_i_bwin['detail'])

        integ_files_no_win = {
            **integ_files_ok,
            'verify/run_integ.py': _integ_oracle('pass'),
        }
        res_i_nwin = probe_integration_oracle_controls(integ_files_no_win, integ_plan, 'a' * 40, timeout=15)
        self.assertFalse(res_i_nwin['passed'])
        self.assertIn('observed_windows', res_i_nwin['detail'])

    def test_pr22_review_regressions_pivot_assumptions_consistency_schema_and_sensitivity(self):
        from prism_core.assumptions import ASSUMPTIONS_SCHEMA, evaluate_assumptions_against_measurements
        from prism_core.chip_epoch import extract_chip_pivot_witnesses
        from prism_core.pre_hg1_ralplan import _validate_hg2_closure_items
        from prism_core.schemas import export_json_schema
        from prism_runtime.control_sensitivity import _changed_json_keys, _load_json_strict

        # PR22-1: Wrong or missing observed_window must disqualify Epoch EarlyPivot counterexamples
        # (both primary and independent rows) and mark assumptions UNVERIFIED.
        plan = _droop_plan()
        item, report, docs, archive, extra = _droop_bundle(plan)
        rule = plan['design_contract']['requirements']['R_DROOP']
        for cid in rule['conditions']:
            docs['W_sh']['requirements']['R_DROOP'][cid]['value'] = 3000
        # Also test independent row window mismatch.
        plan_ind = deepcopy(plan)
        plan_ind['design_contract']['requirements']['R_DROOP'].update(
            independent_method='second_solver',
            independent_cmd='verify/run_ind.py',
        )
        item_i, report_i, docs_i, archive_i, _ = _droop_bundle(plan_ind)
        rule_i = plan_ind['design_contract']['requirements']['R_DROOP']
        for cid in rule_i['conditions']:
            docs_i['W_sh']['requirements']['R_DROOP'][cid]['value'] = 3000
            docs_i['W_sh']['requirements']['R_DROOP'][cid]['contract_sha256'] = digest(rule_i)
            docs_i['W_sh']['requirements']['R_DROOP'][cid]['independent'] = {
                'method': 'second_solver',
                'command': 'verify/run_ind.py',
                'contract_sha256': digest(rule_i),
                'point': rule_i['conditions'][cid],
                'idealizations': [],
                'valid': True,
                'value': 3000,
                'file': 'droop.dat',
                'sha256': docs_i['W_sh']['requirements']['R_DROOP'][cid]['sha256'],
                'input_sha256': docs_i['W_sh']['requirements']['R_DROOP'][cid]['sha256'],
                'observed_window': _droop_window(0, 1000, 1, 'ns'),
            }
        # First verify wrong primary window is disqualified.
        docs_wrong_p = deepcopy(docs)
        for cid in rule['conditions']:
            docs_wrong_p['W_sh']['requirements']['R_DROOP'][cid]['observed_window'] = _droop_window(0, 1000, 1, 'ns')
        l0_wrong = {
            'layer0_ci': {
                'hg1_freeze_intact': True,
                'worktree_ref': 'b' * 40,
                'artifact_manifest_sha256': report['artifact_manifest_sha256'],
                'parent_hg1': {'plan_sha256': report['plan_sha256']},
                'nodes': [{'id': 'W_sh', 'pex_post_sim': 'FAIL (droop_max)'}],
                'review_evidence': {
                    'frozen_commit': 'a' * 40,
                    'design_contract': plan['design_contract'],
                    'design_contract_sha256': digest(plan['design_contract']),
                    'documents': docs_wrong_p,
                    'archive': archive,
                },
            },
        }
        piv_wrong = extract_chip_pivot_witnesses(l0_wrong)
        self.assertFalse(piv_wrong['eligible'])
        self.assertTrue(any('wrong_observation_window' in d for d in piv_wrong['disqualifiers']), piv_wrong)

        l0_ind_wrong = {
            'layer0_ci': {
                'hg1_freeze_intact': True,
                'worktree_ref': 'b' * 40,
                'artifact_manifest_sha256': report_i['artifact_manifest_sha256'],
                'parent_hg1': {'plan_sha256': report_i['plan_sha256']},
                'nodes': [{'id': 'W_sh', 'pex_post_sim': 'FAIL (droop_max)'}],
                'review_evidence': {
                    'frozen_commit': 'a' * 40,
                    'design_contract': plan_ind['design_contract'],
                    'design_contract_sha256': digest(plan_ind['design_contract']),
                    'documents': docs_i,
                    'archive': archive_i,
                },
            },
        }
        piv_ind_wrong = extract_chip_pivot_witnesses(l0_ind_wrong)
        self.assertFalse(piv_ind_wrong['eligible'])
        self.assertTrue(any('invalid_independent_counterexample' in d for d in piv_ind_wrong['disqualifiers']), piv_ind_wrong)

        # Matching window qualifies as EarlyPivot witness.
        l0_ok_piv = deepcopy(l0_wrong)
        l0_ok_piv['layer0_ci']['review_evidence']['documents'] = docs
        piv_ok = extract_chip_pivot_witnesses(l0_ok_piv)
        self.assertTrue(piv_ok['eligible'], piv_ok)

        # Assumptions evaluation returns UNVERIFIED on wrong observed_window.
        asm_doc = {
            'schema': ASSUMPTIONS_SCHEMA,
            'epoch': 1,
            'assumptions': [{
                'id': 'A1', 'work': 'W_sh', 'parameter': 'droop', 'assumed_value': 2,
                'bound': 'max', 'unit': 'mV', 'verified_by_node': 'W_sh', 'verified_metric': 'droop_uv',
                'rationale': 'leakage assumption',
            }],
        }
        asm_wrong = evaluate_assumptions_against_measurements(
            asm_doc,
            work_results=report['work_results'],
            integration_results={},
            requirements=plan['design_contract']['requirements'],
            review_documents=docs_wrong_p,
            contract_schema='prism.design-contract/v2',
        )
        self.assertEqual(len(asm_wrong['unverified']), 1)
        self.assertEqual(asm_wrong['verified'], [])

        # PR22-2: Contradictory measurement['observed_windows'] vs prism_review.json row observed_window.
        item_c, report_c, docs_c, archive_c, extra_c = _droop_bundle(plan)
        report_c['work_results']['W_sh']['measurement']['observed_windows'] = {
            'R_DROOP': _droop_window(0, 1000, 1, 'ns'),
        }
        self.assertEqual(
            closure_status(
                item_c, report=report_c, documents=docs_c, archive=archive_c,
                archive_sha=report_c['artifact_manifest_sha256'], contract=plan['design_contract'],
            ),
            'unverified',
        )
        self.assertTrue(any('observed_windows' in b for b in signoff_blockers(
            plan, report_c, docs_c, archive_c, report_c['artifact_manifest_sha256'], extra_c['gds'],
        )))

        # PR22-3: Without design_contract, schema omits requirement_id and ralplan validator rejects it.
        plan_no_dc = {'epoch': 1, 'atomic_gates': {'W_sh': {'required_checks': ['droop_max']}}}
        cr_schema_no_dc = export_json_schema('critic_review', plan=plan_no_dc)
        hg2_props_no_dc = cr_schema_no_dc['properties']['hg2_closure_items']['items']['properties']
        self.assertNotIn('requirement_id', hg2_props_no_dc)
        cr_schema_dc = export_json_schema('critic_review', plan=plan)
        self.assertEqual(
            cr_schema_dc['properties']['hg2_closure_items']['items']['properties']['requirement_id']['enum'],
            ['R_DROOP'],
        )
        bad_item = [{'id': 'C1', 'node': 'W_sh', 'check': 'droop_max', 'summary': 's', 'rationale': 'r', 'requirement_id': 'R_DROOP'}]
        with self.assertRaisesRegex(ValueError, 'requires plan.design_contract'):
            _validate_hg2_closure_items(bad_item, 'critic', plan=plan_no_dc)
        with self.assertRaisesRegex(ValueError, 'does not match'):
            _validate_hg2_closure_items(
                [{**bad_item[0], 'check': 'offset_ok'}], 'critic', plan=plan,
            )
        _validate_hg2_closure_items(bad_item, 'critic', plan=plan)
        from prism_core.review_facts import closure_items as _closure_items
        req_no_dc, _ = _closure_items(
            [{'iteration': 1, 'critic_review': {'hg2_closure_items': bad_item}}],
            plan_no_dc,
            {},
        )
        self.assertNotIn('requirement_id', req_no_dc[0])

        # PR22-4: negative_only control with uncommitted workspace JSON baseline succeeds when fault_keys matches all leaves.
        plan_neg = deepcopy(plan)
        plan_neg['atomic_gates']['W_sh']['pre_hg1_control_mode'] = 'negative_only'
        plan_neg['atomic_gates']['W_sh']['pre_hg1_negative_only_reason'] = 'uncommitted baseline'
        files_neg, budget_neg, compiled_neg = _sh_droop_control_files(
            plan_neg,
            expected_fail_doc={
                'expected_fail_checks': ['droop_max'],
                'fault_files': ['workspace/cells/W_sh/design.json'],
                'fault_keys': {'workspace/cells/W_sh/design.json': ['leak_pa', 'offset_mv']},
            },
        )
        files_neg = {
            k: v for k, v in files_neg.items()
            if k != 'workspace/cells/W_sh/design.json'
            and not k.startswith('verify/fixtures/W_sh/good/')
            and not k.startswith('verify/fixtures/W_sh/checks/')
        }
        res_neg = probe_work_oracle_controls(
            files_neg, plan_neg, budget_neg, compiled_neg, 'a' * 40, ['W_sh'],
            max_workers=1, timeout=15, include_sensitivity=True,
        )
        self.assertTrue(res_neg['passed'], res_neg)
        # Missing a leaf key in fault_keys must still fail closed.
        files_neg_miss = {
            **files_neg,
            'verify/fixtures/W_sh/expected-fail.json': canonical({
                'expected_fail_checks': ['droop_max'],
                'fault_files': ['workspace/cells/W_sh/design.json'],
                'fault_keys': {'workspace/cells/W_sh/design.json': ['leak_pa']},
            }),
        }
        res_neg_miss = probe_work_oracle_controls(
            files_neg_miss, plan_neg, budget_neg, compiled_neg, 'a' * 40, ['W_sh'],
            max_workers=1, timeout=15, include_sensitivity=True,
        )
        self.assertFalse(res_neg_miss['passed'])
        self.assertIn('undeclared JSON key', res_neg_miss['results']['W_sh']['detail'])
        # Empty {} uncommitted JSON has zero stimulus and must fail closed.
        from prism_runtime.control_sensitivity import _check_fault_scoping, fixture_stimulus_diff
        diff_empty_neg = fixture_stimulus_diff({}, {'workspace/cells/W_sh/design.json': b'{}'}, has_good_baseline=False)
        self.assertIn('no fault stimulus', _check_fault_scoping(
            'W_sh/whole_work', diff_empty_neg, has_baseline=True,
            fault_files=['workspace/cells/W_sh/design.json'],
            fault_keys={'workspace/cells/W_sh/design.json': ['leak_pa']},
            strict_v2=True,
        ) or '')

        # PR22-6: v2 obligation missing both requirement_id and non_numeric_kind returns 'unverified'.
        item_u, report_u, docs_u, archive_u, _ = _droop_bundle(plan)
        item_bare = {k: v for k, v in item_u.items() if k != 'requirement_id'}
        # Rebuild closure binding for item_bare.
        from prism_core.obligations import closure_status as _cs
        bare_sha = digest(item_bare)
        docs_u['W_sh']['closures'][0]['obligation_sha256'] = bare_sha
        report_u['work_results']['W_sh']['measurement']['checks']['closure:' + bare_sha] = 'Pass'
        self.assertEqual(
            _cs(
                item_bare, report=report_u, documents=docs_u, archive=archive_u,
                archive_sha=report_u['artifact_manifest_sha256'], contract=plan['design_contract'],
            ),
            'unverified',
        )

        # PR22-8: Unexercised v2 windowed requirement is surfaced in unverified_window_requirements.
        plan_w2 = deepcopy(plan)
        r_off = deepcopy(plan_w2['design_contract']['requirements']['R_DROOP'])
        r_off['check'] = 'offset_ok'
        r_off['metric'] = 'offset_uv'
        plan_w2['design_contract']['requirements']['R_OFFSET'] = r_off
        files_w2, budget_w2, compiled_w2 = _sh_droop_control_files(
            plan_w2,
            expected_fail_doc={
                'expected_fail_checks': ['droop_max'],
                'fault_files': ['workspace/cells/W_sh/design.json'],
                'fault_keys': {'workspace/cells/W_sh/design.json': ['leak_pa']},
            },
        )
        res_w2 = probe_work_oracle_controls(
            files_w2, plan_w2, budget_w2, compiled_w2, 'a' * 40, ['W_sh'],
            max_workers=1, timeout=15, include_sensitivity=True,
        )
        self.assertTrue(res_w2['passed'], res_w2)
        self.assertEqual(res_w2.get('unverified_window_requirements'), ['R_OFFSET'])

        # PR22-9: NaN/Infinity rejected by _load_json_strict; literal dotted key escaped distinctly from nested key.
        self.assertIsNone(_load_json_strict(b'{"x": NaN}'))
        self.assertIsNone(_load_json_strict(b'{"x": Infinity}'))
        k_flat = _changed_json_keys(b'{"a.b": 1}', b'{"a.b": 2}')
        k_nest = _changed_json_keys(b'{"a": {"b": 1}}', b'{"a": {"b": 2}}')
        self.assertNotEqual(k_flat, k_nest)
        self.assertEqual(k_flat, ['a\\.b'])
        self.assertEqual(k_nest, ['a.b'])


if __name__ == '__main__':
    unittest.main()
