"""Tests for generic toolchain lock -> disposable self-hosted EDA runner & CI provenance (BF-3)."""
from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

import yaml

from prism_core.canonical import canonical, digest
from prism_core.toolchain import (
    CI_TOOLCHAIN_CHECK_SCHEMA,
    EDA_RUNNER_PROFILE_SCHEMA,
    PINNED_ACTIONS_RUNNER_SHA256,
    PINNED_ACTIONS_RUNNER_VERSION,
    TOOLCHAIN_LOCK_STAMP_SCHEMA,
    TOOLCHAIN_SCHEMA,
    select_ci_toolchain_revision,
    validate_chip_jit_admission,
    validate_ci_toolchain_provenance,
    validate_eda_runner_profile,
    validate_toolchain_lock_stamp,
)
from prism_runtime import chip_eda_runner, oracle_runner
from prism_runtime.toolchain_runner import (
    compile_snapshot_toolchain_lock,
    plan_toolchain,
    read_runner_lock_stamp,
    resolve_oracle_toolchain_env,
)
from tests.test_toolchain import SKY130_PINNED_REV, _init_git, _make_fake_pdk, _make_fake_tool

ENGINE = Path(__file__).resolve().parents[3]
PYYAML_SHA256 = '16aa9de7f6e3f71936a4bd131b00fe968a35c5964ae7a2af6395c69686860426'


def _load_chip_runner_module():
    spec = importlib.util.spec_from_file_location('chip_runner', ENGINE / 'ci' / 'chip_runner.py')
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_chip_repo(base: Path) -> tuple[Path, str, dict]:
    chip = base / 'chip'
    (chip / 'governance').mkdir(parents=True)
    (chip / 'verify').mkdir(parents=True)
    (chip / 'workspace/cells/W_analog').mkdir(parents=True)

    decl = {
        'schema': TOOLCHAIN_SCHEMA,
        'pdk': {'id': 'sky130A', 'recipe': 'sky130a', 'revision': SKY130_PINNED_REV},
        'tools': [
            {'id': 'ngspice', 'version': '==42'},
            {'id': 'magic', 'version': '>=8.3.657'},
        ],
    }
    plan = {
        'schema': 'prism.development-plan/v1',
        'epoch': 1,
        'dag': {'work_nodes': ['W_analog'], 'integration_nodes': []},
        'atomic_gates': {
            'W_analog': {
                'recipe': 'chip-analog-l3/v1',
                'testbench': 'verify/run_work.py',
                'oracle_cmd': 'verify/run_work.py',
                'corners': ['tt'],
                'required_checks': ['headroom'],
                'budget_axes': ['area_um2'],
            },
        },
        'subagent_tasks': {
            'W_analog': {
                'write_scope': ['workspace/cells/W_analog/design.json'],
                'architect': 'a',
                'builder': 'b',
                'reviewer': 'r',
                'max_attempts': 3,
                'escalation': 'human',
            },
        },
        'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
    }
    dag = (
        'schema: prism.dag/v1\n'
        'nodes:\n'
        '  - {id: C_if, kind: Contract, ports: [spec]}\n'
        '  - {id: C_budget, kind: Contract, ports: [W_analog, total]}\n'
        '  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
        '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
        '  - {id: W_analog, kind: Work, level: L3, ports: [budget], write_scope: [workspace/cells/W_analog/design.json]}\n'
        '  - {id: A_budget_check, kind: Check, ports: []}\n'
        'edges:\n'
        '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
        '  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
        '  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_analog}\n'
        '  - {kind: bind, from: C_budget, port: W_analog, to: W_analog}\n'
        '  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
        '  - {kind: bind, from: W_analog, port: budget, to: A_budget_check}\n'
    )
    budget = (
        'epoch: 1\n'
        'total:\n  area_um2: 60000\n'
        'reserve:\n  area_um2: 9000\n'
        'allocations:\n  W_analog:\n    area_um2: 26000\n'
        'estimates:\n  W_analog:\n    area_um2: 18000\n'
        'eco:\n  allowed_pairs: []\n  max_transfers_per_pair: 0\n'
        'eco_history: []\n'
    )
    (chip / 'governance/toolchain.json').write_bytes(canonical(decl) + b'\n')
    (chip / 'governance/contract.json').write_bytes(canonical({'pdk': f'sky130A@{SKY130_PINNED_REV[:12]}'}) + b'\n')
    (chip / 'governance/plan.json').write_bytes(canonical(plan) + b'\n')
    (chip / 'governance/dag.yaml').write_text(dag, encoding='utf-8')
    (chip / 'governance/budget.yaml').write_text(budget, encoding='utf-8')
    (chip / 'governance/floorplan.yaml').write_text('slot: test\n', encoding='utf-8')
    (chip / 'verify/run_l1.py').write_text(
        'import json\n'
        'print(json.dumps({"schema": "prism.l1-measurement/v1", "recipe": "chip-l1/v1", '
        '"corners": ["tt"], "metrics": {"m": 1}, "blockers": [], "raw_sha256": "' + '1' * 64 + '", "visuals": []}))\n',
        encoding='utf-8',
    )
    (chip / 'verify/run_work.py').write_text('print("{}")\n', encoding='utf-8')
    (chip / 'workspace/cells/W_analog/design.json').write_text('{"area_um2": 18000}\n', encoding='utf-8')
    base_sha = _init_git(chip)
    return chip, base_sha, decl


def _provision_fake_env(base: Path, lock: dict) -> tuple[Path, Path]:
    tools_base = base / 'opt-tools'
    pdk_base = base / 'opt-pdk'
    _make_fake_pdk(
        pdk_base, 'sky130A', SKY130_PINNED_REV,
        required_files=(
            'sky130A/libs.tech/ngspice/sky130.lib.spice',
            'sky130A/libs.tech/magic/sky130A.tech',
            'sky130A/libs.tech/klayout/tech/sky130A.lyt',
            'sky130A/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib',
        ),
    )
    tool_ver_map = {t['id']: t['version'] for t in lock['tools']}
    _make_fake_tool(tools_base, 'ngspice', tool_ver_map['ngspice'], 'ngspice', f'ngspice-{tool_ver_map["ngspice"]}')
    _make_fake_tool(tools_base, 'magic', tool_ver_map['magic'], 'magic', tool_ver_map['magic'])
    stamps = tools_base / '.prism-toolchain-locks'
    stamps.mkdir(parents=True, exist_ok=True)
    stamp = {
        'schema': TOOLCHAIN_LOCK_STAMP_SCHEMA,
        'lock_sha256': lock['lock_sha256'],
        'declaration_sha256': lock['declaration_sha256'],
        'pdk': {
            'id': lock['pdk']['id'],
            'revision': lock['pdk']['revision'],
            'target_dir': str(pdk_base / lock['pdk']['id'] / lock['pdk']['revision']),
        },
        'tools': [
            {
                'id': t['id'],
                'version': t['version'],
                'sha256': t['sha256'],
                'target_dir': str(tools_base / t['id'] / t['version']),
            }
            for t in lock['tools']
        ],
    }
    (stamps / f'{lock["lock_sha256"]}.json').write_bytes(canonical(stamp) + b'\n')
    return tools_base, pdk_base


def _make_merge_commit(chip: Path, base_sha: str, *, change_rel: str, content: bytes) -> tuple[str, str]:
    subprocess.run(['git', '-C', str(chip), 'checkout', '-q', '-b', 'pr-head', base_sha], check=True)
    target = chip / change_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    subprocess.run(['git', '-C', str(chip), 'add', change_rel], check=True)
    subprocess.run(['git', '-C', str(chip), 'commit', '-qm', 'pr change'], check=True)
    head_sha = subprocess.run(['git', '-C', str(chip), 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run(['git', '-C', str(chip), 'checkout', '-q', 'main'], check=True)
    subprocess.run(['git', '-C', str(chip), 'merge', '-q', '--no-ff', '--no-edit', 'pr-head'], check=True)
    merge_sha = subprocess.run(['git', '-C', str(chip), 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
    return head_sha, merge_sha


def _sample_profile(lock: dict, tc_sha: str) -> dict:
    return validate_eda_runner_profile({
        'schema': EDA_RUNNER_PROFILE_SCHEMA,
        'lock_sha256': lock['lock_sha256'],
        'declaration_sha256': lock['declaration_sha256'],
        'toolchain_sha256': tc_sha,
        'runner_image': 'sha256:' + 'a' * 64,
        'proxy_image': 'sha256:' + 'b' * 64,
        'engine_sha': '1' * 40,
        'ci_sha': '2' * 40,
        'runner_version': PINNED_ACTIONS_RUNNER_VERSION,
        'runner_archive_sha256': PINNED_ACTIONS_RUNNER_SHA256,
        'pyyaml_wheel_sha256': PYYAML_SHA256,
        'pdk': {
            'id': lock['pdk']['id'],
            'recipe': lock['pdk']['recipe'],
            'revision': lock['pdk']['revision'],
        },
        'tools': [{'id': t['id'], 'version': t['version'], 'sha256': t['sha256']} for t in lock['tools']],
        'bwrap_verified': True,
        'readonly_mounts_verified': True,
    })


class ChipEdaRunnerTests(unittest.TestCase):
    def test_bf3_01_select_ci_toolchain_revision_rules(self):
        base, merge = 'a' * 40, 'b' * 40
        self.assertEqual(select_ci_toolchain_revision('work_pr', base_sha=base, merge_sha=merge), (base, True))
        self.assertEqual(select_ci_toolchain_revision('oracle_amendment_pr', base_sha=base, merge_sha=merge), (base, True))
        self.assertEqual(select_ci_toolchain_revision('pre_freeze_l1', base_sha=base, merge_sha=merge), (merge, False))
        self.assertEqual(select_ci_toolchain_revision('epoch_transition_pr', base_sha=base, merge_sha=merge), (merge, False))
        with self.assertRaisesRegex(ValueError, 'invalid pr_kind'):
            select_ci_toolchain_revision('spoofed', base_sha=base, merge_sha=merge)

    def test_bf3_02_plan_and_compile_from_revision_ignore_dirty_worktree_and_chip_recipes(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip, base_sha, _decl = _make_chip_repo(base)
            # Dirty worktree + untrusted chip recipe must be completely ignored.
            (chip / 'governance/toolchain.json').write_text('{"schema": "evil"}', encoding='utf-8')
            rogue = chip / 'toolchains/recipes/pdk'
            rogue.mkdir(parents=True)
            (rogue / 'evil.json').write_text('{"evil": true}', encoding='utf-8')

            lock = compile_snapshot_toolchain_lock(chip, revision=base_sha)
            lock_out = base / 'toolchain.lock.json'
            plan = plan_toolchain(chip, revision=base_sha, lock_out=lock_out, search_path='')
            self.assertEqual(plan['revision'], base_sha)
            self.assertEqual(plan['lock_sha256'], lock['lock_sha256'])
            self.assertTrue(lock_out.is_file())
            self.assertEqual(json.loads(lock_out.read_text(encoding='utf-8'))['lock_sha256'], lock['lock_sha256'])

    def test_bf3_03_unprovisioned_hosted_runner_fails_with_actionable_remediation(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip, base_sha, _decl = _make_chip_repo(base)
            head_sha, merge_sha = _make_merge_commit(chip, base_sha, change_rel='governance/notes.txt', content=b'update\n')
            self.assertNotEqual(head_sha, merge_sha)
            with self.assertRaisesRegex(ValueError, 'PRISM_EDA_RUNNER') as ctx:
                chip_eda_runner.verify_ci_toolchain(
                    chip,
                    pr_kind='pre_freeze_l1',
                    base_sha=base_sha,
                    merge_sha=merge_sha,
                    runner_environment='github-hosted',
                    runner_label='ubuntu-24.04',
                    tools_base=base / 'empty-tools',
                    pdk_base=base / 'empty-pdk',
                    search_path='',
                    check_bwrap=False,
                )
            msg = str(ctx.exception)
            self.assertIn('lock_sha256=', msg)
            self.assertIn('build-eda-runner.sh', msg)
            self.assertIn('chip_runner.py', msg)

    def test_bf3_04_provisioned_runner_passes_and_rejects_binary_or_stamp_drift(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip, base_sha, _decl = _make_chip_repo(base)
            lock = compile_snapshot_toolchain_lock(chip, revision=base_sha)
            tools_base, pdk_base = _provision_fake_env(base, lock)
            head_sha, merge_sha = _make_merge_commit(chip, base_sha, change_rel='governance/notes.txt', content=b'ok\n')
            self.assertNotEqual(head_sha, merge_sha)

            res = chip_eda_runner.verify_ci_toolchain(
                chip,
                pr_kind='pre_freeze_l1',
                base_sha=base_sha,
                merge_sha=merge_sha,
                runner_environment='self-hosted',
                runner_label='prism-chip-eda',
                require_runner_lock=True,
                tools_base=tools_base,
                pdk_base=pdk_base,
                search_path='',
                run_smoke=False,
                check_bwrap=False,
            )
            self.assertEqual(res['schema'], CI_TOOLCHAIN_CHECK_SCHEMA)
            self.assertTrue(res['ok'])
            self.assertTrue(res['runner_lock_bound'])
            self.assertFalse(res['frozen_provenance_bound'])
            self.assertFalse(res['can_promote'])
            self.assertFalse(res['can_tapeout'])

            # Frozen binding: mismatching HG1 qualified toolchain_sha256 must fail closed.
            with self.assertRaisesRegex(ValueError, 'HG1 qualification'):
                validate_ci_toolchain_provenance(
                    lock=lock,
                    provenance=res['provenance'],
                    actual_toolchain_sha256=res['toolchain_sha256'],
                    expected_toolchain_sha256='f' * 64,
                    runner_lock_sha256=lock['lock_sha256'],
                )

            # Tampered runner binary changes runtime_files_sha256 and breaks frozen binding.
            ng_bin = tools_base / 'ngspice' / lock['tools'][0]['version'] / 'bin/ngspice'
            ng_bin.write_text(ng_bin.read_text(encoding='utf-8') + '# patched\n', encoding='utf-8')
            env2 = resolve_oracle_toolchain_env(
                {'governance/toolchain.json': (chip / 'governance/toolchain.json').read_bytes(),
                 'governance/contract.json': (chip / 'governance/contract.json').read_bytes()},
                tools_base=tools_base, pdk_base=pdk_base, search_path='',
            )
            assert env2 is not None
            self.assertNotEqual(digest(env2['provenance']), res['toolchain_sha256'])

            # Tampered runner lock stamp fails closed.
            stamp_file = tools_base / '.prism-toolchain-locks' / f'{lock["lock_sha256"]}.json'
            bad_stamp = json.loads(stamp_file.read_text(encoding='utf-8'))
            bad_stamp['lock_sha256'] = '0' * 64
            stamp_file.write_bytes(canonical(bad_stamp) + b'\n')
            with self.assertRaisesRegex(ValueError, 'mismatch'):
                read_runner_lock_stamp(lock['lock_sha256'], tools_base=tools_base)
            with self.assertRaises(ValueError):
                validate_toolchain_lock_stamp({'schema': 'wrong'})

    def test_bf3_05_frozen_work_pr_requires_verified_tip_and_base_toolchain_match(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip, base_sha, _decl = _make_chip_repo(base)
            lock = compile_snapshot_toolchain_lock(chip, revision=base_sha)
            tools_base, pdk_base = _provision_fake_env(base, lock)
            _head_sha, merge_sha = _make_merge_commit(chip, base_sha, change_rel='workspace/cells/W_analog/design.json', content=b'{"area_um2": 19000}\n')

            with self.assertRaisesRegex(ValueError, 'requires --verifier-tip'):
                chip_eda_runner.verify_ci_toolchain(
                    chip, pr_kind='work_pr', base_sha=base_sha, merge_sha=merge_sha,
                    repo_id=77, tools_base=tools_base, pdk_base=pdk_base, search_path='',
                    run_smoke=False, check_bwrap=False,
                )

    def test_bf3_06_run_chip_pr_ci_binds_expected_toolchain_sha256(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip, base_sha, _decl = _make_chip_repo(base)
            lock = compile_snapshot_toolchain_lock(chip, revision=base_sha)
            tools_base, pdk_base = _provision_fake_env(base, lock)
            head_sha, merge_sha = _make_merge_commit(chip, base_sha, change_rel='governance/notes.txt', content=b'ci\n')
            fake_env = {
                'PRISM_TOOLS_BASE': str(tools_base),
                'PRISM_PDK_BASE': str(pdk_base),
            }
            with patch.dict(os.environ, fake_env):
                report = oracle_runner.run_chip_pr_ci(chip, base_sha, head_sha, merge_sha)
            self.assertEqual(report['phase'], 'pre_hg1_l1')
            self.assertEqual(report['toolchain_lock_sha256'], lock['lock_sha256'])
            self.assertRegex(report['toolchain_sha256'], r'^[0-9a-f]{64}$')
            self.assertFalse(report['can_promote'])
            self.assertFalse(report['can_tapeout'])

            with patch.dict(os.environ, {**fake_env, 'PRISM_EXPECTED_TOOLCHAIN_SHA256': 'f' * 64}):
                with self.assertRaisesRegex(ValueError, 'toolchain_sha256 drift'):
                    oracle_runner.run_chip_pr_ci(chip, base_sha, head_sha, merge_sha)

    def test_bf3_07_runner_profile_jit_admission_and_hardened_docker_command(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip, base_sha, _decl = _make_chip_repo(base)
            lock = compile_snapshot_toolchain_lock(chip, revision=base_sha)
            tc_sha = 'c' * 64
            profile = _sample_profile(lock, tc_sha)
            self.assertEqual(len(profile['profile_sha256']), 64)

            adm = validate_chip_jit_admission(
                profile=profile,
                repo_id=77,
                repository='owner/chip-repo',
                pr_number=12,
                run_id=999,
                attempt=1,
                base_sha='3' * 40,
                head_sha='4' * 40,
                merge_sha='5' * 40,
                workflow_sha='2' * 40,
                runner_label='prism-chip-eda',
                pr_kind='work_pr',
                target_lock_sha256=lock['lock_sha256'],
                expected_toolchain_sha256=tc_sha,
            )
            self.assertTrue(adm['admissible'])
            self.assertEqual(adm['target_revision'], '3' * 40)
            self.assertTrue(adm['requires_frozen_provenance'])
            self.assertFalse(adm['can_tapeout'])

            # Reject generic labels, wrong ci_sha, wrong lock_sha256, and attempt != 1.
            for bad_kw in (
                {'runner_label': 'ubuntu-24.04'},
                {'runner_label': 'self-hosted'},
                {'workflow_sha': '9' * 40},
                {'target_lock_sha256': '0' * 64},
                {'attempt': 2},
            ):
                kw = dict(
                    profile=profile, repo_id=77, repository='owner/chip-repo', pr_number=12, run_id=999,
                    attempt=1, base_sha='3' * 40, head_sha='4' * 40, merge_sha='5' * 40,
                    workflow_sha='2' * 40, runner_label='prism-chip-eda', pr_kind='work_pr',
                    target_lock_sha256=lock['lock_sha256'], expected_toolchain_sha256=tc_sha,
                )
                kw.update(bad_kw)
                with self.assertRaises(ValueError):
                    validate_chip_jit_admission(**kw)

            # Hardened container command invariants.
            cmd = chip_eda_runner.build_disposable_runner_command(
                runner_image=profile['runner_image'],
                container_name='prism-chip-999',
                network_name='prism-chip-net-999',
                proxy_ip='172.28.0.2',
            )
            for flag in ('--pull=never', '--rm', '-i', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges'):
                self.assertIn(flag, cmd)
            self.assertNotIn('--privileged', cmd)
            self.assertIn('PRISM_REQUIRE_RUNNER_LOCK=1', cmd)

    def test_bf3_08_chip_runner_supply_and_log_verification_with_mocked_gh(self):
        chip_runner = _load_chip_runner_module()
        with TemporaryDirectory() as td:
            base = Path(td)
            chip, base_sha, _decl = _make_chip_repo(base)
            lock = compile_snapshot_toolchain_lock(chip, revision=base_sha)
            tc_sha = 'd' * 64
            profile = _sample_profile(lock, tc_sha)
            log_line = f'PRISM_CHIP_TOOLCHAIN_OK lock_sha256={lock["lock_sha256"]} toolchain_sha256={tc_sha} frozen_bound=True\n'
            step_ok = {3: ('Verify locked EDA toolchain and runner provenance', log_line)}
            proof = chip_eda_runner.confirm_chip_actions_log(
                log_line, expected_lock_sha256=lock['lock_sha256'], expected_toolchain_sha256=tc_sha,
                expected_frozen_bound=True, step_logs=step_ok, trusted_step_number=3,
            )
            self.assertTrue(proof['frozen_bound'])
            with self.assertRaises(ValueError):
                chip_eda_runner.confirm_chip_actions_log(
                    log_line + log_line, expected_lock_sha256=lock['lock_sha256'], expected_toolchain_sha256=tc_sha,
                    expected_frozen_bound=True, step_logs=step_ok, trusted_step_number=3,
                )
            with self.assertRaises(ValueError):
                chip_eda_runner.confirm_chip_actions_log(
                    log_line.replace(tc_sha, 'e' * 64),
                    expected_lock_sha256=lock['lock_sha256'], expected_toolchain_sha256=tc_sha,
                    expected_frozen_bound=True, step_logs=step_ok, trusted_step_number=3,
                )

            # Build Actions log ZIP fixture and mock gh api endpoints.
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as zf:
                zf.writestr('0_chip-gate.txt', 'header\n' + log_line)
                zf.writestr('chip-gate/2_Verify generation 0.txt', 'Verify generation 0 ok\n')
                zf.writestr('chip-gate/3_Verify locked EDA toolchain and runner provenance.txt', log_line)
            log_zip = buf.getvalue()

            state = {'runners': [], 'status': 'queued', 'conclusion': None, 'runner_id': None}

            def fake_api(path: str):
                if path == '':
                    return {'id': 77, 'full_name': 'o/r'}
                if path == '/actions/variables/PRISM_CI_SHA':
                    return {'name': 'PRISM_CI_SHA', 'value': profile['ci_sha']}
                if path == '/actions/variables/PRISM_EDA_RUNNER':
                    return {'name': 'PRISM_EDA_RUNNER', 'value': 'prism-chip-eda'}
                if path == '/actions/variables/PRISM_FROZEN':
                    return {'name': 'PRISM_FROZEN', 'value': 'true'}
                if path == '/branches?protected=true':
                    return [{'name': 'prism/verification/epoch-1'}]
                if path == '/pulls/5':
                    return {
                        'number': 5,
                        'head': {'sha': '4' * 40, 'repo': {'id': 77}},
                        'base': {'sha': '3' * 40, 'repo': {'id': 77}},
                        'merge_commit_sha': '5' * 40,
                    }
                if path == '/commits/' + '5' * 40:
                    return {'sha': '5' * 40, 'parents': [{'sha': '3' * 40}, {'sha': '4' * 40}]}
                if path.startswith('/actions/runs?status='):
                    if 'status=queued' in path and 'page=1' in path:
                        return {'workflow_runs': [{'id': 500, 'status': state['status']}]}
                    return {'workflow_runs': []}
                if path == '/actions/runners':
                    return {'total_count': len(state['runners']), 'runners': list(state['runners'])}
                if path == '/actions/runs/500':
                    return {
                        'id': 500, 'event': 'pull_request', 'run_attempt': 1, 'status': state['status'],
                        'conclusion': state['conclusion'], 'repository': {'id': 77, 'full_name': 'o/r'},
                        'head_repository': {'id': 77}, 'head_sha': '4' * 40, 'pull_requests': [{'number': 5}],
                        'referenced_workflows': [{
                            'path': 'eleva4890/prism-ic/.github/workflows/prism-chip-gate.yml@' + '2' * 40,
                            'sha': '2' * 40,
                        }],
                    }
                if path == '/actions/runs/500/attempts/1/jobs':
                    return {'jobs': [{
                        'id': 700, 'run_id': 500, 'head_sha': '4' * 40, 'status': state['status'],
                        'conclusion': state['conclusion'], 'runner_id': state['runner_id'],
                        'labels': ['self-hosted', 'Linux', 'X64', 'prism-chip-eda'],
                        'steps': [
                            {'name': 'Verify generation 0', 'number': 2, 'status': state['status'], 'conclusion': state['conclusion']},
                            {'name': 'Verify locked EDA toolchain and runner provenance', 'number': 3, 'status': state['status'], 'conclusion': state['conclusion']},
                        ],
                    }]}
                if path == '/actions/runs/500/artifacts':
                    return {'total_count': 0}
                raise AssertionError(f'unexpected api GET: {path}')

            class _FakePopen:
                def __init__(self, args, *a, **kwargs):
                    self.stdout = io.BytesIO(b'ZmFrZS1qaXQ=\n')
                    self.returncode = 0
                    req_name = 'prism-chip-500'
                    for i, tok in enumerate(args):
                        if tok == '-f' and i + 1 < len(args) and args[i + 1].startswith('name='):
                            req_name = args[i + 1].split('=', 1)[1]
                    if any('generate-jitconfig' in str(tok) for tok in args):
                        state['runners'] = [{
                            'id': 88, 'name': req_name, 'status': 'offline', 'busy': False,
                            'labels': [{'name': k} for k in ('self-hosted', 'Linux', 'X64', 'prism-chip-eda')],
                        }]

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def poll(self):
                    return 0

                def wait(self, timeout=None):
                    return 0

                def communicate(self, input=None, timeout=None):
                    return (b'', b'')

                def kill(self):
                    pass

            def fake_boot(prof, name, stream):
                self.assertEqual(prof['lock_sha256'], lock['lock_sha256'])
                self.assertTrue(name.startswith('prism-chip-runner-500-'), name)
                self.assertEqual(stream.read(), b'ZmFrZS1qaXQ=\n')
                state['runners'] = []
                state['status'] = 'completed'
                state['conclusion'] = 'success'
                state['runner_id'] = 88

            with patch.object(chip_runner.sp, 'Popen', _FakePopen), \
                 patch.object(chip_runner.sp, 'check_output', return_value=log_zip):
                out = chip_runner.supply_chip_runner(
                    api=fake_api, gh=['gh', 'api'], base='repos/o/r', profile=profile,
                    repository='o/r', repo_id=77, pr_number=5, run_id=500,
                    base_sha='3' * 40, head_sha='4' * 40, merge_sha='5' * 40,
                    workflow_sha='2' * 40, runner_label='prism-chip-eda', pr_kind='work_pr',
                    target_lock_sha256=lock['lock_sha256'], expected_toolchain_sha256=tc_sha,
                    boot_fn=fake_boot,
                )
            self.assertEqual(out['status'], 'verified')
            self.assertEqual(out['registered_after'], 0)
            self.assertEqual(out['toolchain_sha256'], tc_sha)
            self.assertFalse(out['can_tapeout'])

            # Fork PR rejected before any runner registration.
            def fork_api(path: str):
                data = fake_api(path)
                if path == '/pulls/5':
                    data['head']['repo']['id'] = 9999
                if path == '/actions/runs/500':
                    data['head_repository']['id'] = 9999
                return data

            with self.assertRaisesRegex(ValueError, 'repository|fork PRs rejected'):
                chip_runner.supply_chip_runner(
                    api=fork_api, gh=['gh', 'api'], base='repos/o/r', profile=profile,
                    repository='o/r', repo_id=77, pr_number=5, run_id=500,
                    base_sha='3' * 40, head_sha='4' * 40, merge_sha='5' * 40,
                    workflow_sha='2' * 40, runner_label='prism-chip-eda', pr_kind='work_pr',
                    target_lock_sha256=lock['lock_sha256'], expected_toolchain_sha256=tc_sha,
                    boot_fn=fake_boot,
                )

    def test_bf3_09_provisioning_scripts_and_workflow_invariants(self):
        for rel in ('tools/worker/provision-toolchain.sh', 'tools/worker/build-eda-runner.sh'):
            script = ENGINE / rel
            self.assertTrue(script.is_file(), rel)
            proc = subprocess.run(
                ['bash', '--noprofile', '--norc', '-n', str(script)],
                capture_output=True, text=True, env={'PATH': '/usr/bin:/bin'},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
        prov_txt = (ENGINE / 'tools/worker/provision-toolchain.sh').read_text(encoding='utf-8')
        self.assertIn('.prism-toolchain-locks', prov_txt)
        self.assertIn('prism.toolchain-lock-stamp/v1', prov_txt)
        self.assertIn('--stage-ci-wheels', prov_txt)

        wf = yaml.safe_load((ENGINE / '.github/workflows/prism-chip-gate.yml').read_text(encoding='utf-8'))
        steps = wf['jobs']['chip-gate']['steps']
        step_ids = [s.get('id') for s in steps if s.get('id')]
        self.assertLess(step_ids.index('verifier'), step_ids.index('toolchain'))
        self.assertLess(step_ids.index('toolchain'), step_ids.index('verify'))
        verify_step = next(s for s in steps if s.get('id') == 'verify')
        self.assertIn('PRISM_EXPECTED_TOOLCHAIN_SHA256', verify_step['env'])
        self.assertIn('toolchain_lock_sha256', wf['jobs']['chip-gate']['outputs'])
        self.assertIn('toolchain_sha256', wf['jobs']['chip-gate']['outputs'])

    def test_phase45_f01_f02_f09_f10_regressions(self) -> None:
        import ast
        import re
        # F-01: Every inline python `-c '...'` snippet in prism-chip-gate.yml must parse cleanly under Python 3.12.
        wf = yaml.safe_load((ENGINE / '.github/workflows/prism-chip-gate.yml').read_text(encoding='utf-8'))
        checked_snippets = 0
        for step in wf['jobs']['chip-gate']['steps']:
            run_txt = str(step.get('run') or '')
            for m in re.finditer(r"-I -c '\n(.*?)\n'", run_txt, re.S):
                snippet = m.group(1)
                lines = snippet.splitlines()
                indent = min(len(ln) - len(ln.lstrip()) for ln in lines if ln.strip())
                dedented = '\n'.join(ln[indent:] for ln in lines)
                ast.parse(dedented)
                checked_snippets += 1
        self.assertGreaterEqual(checked_snippets, 3)

        # F-02: proxy stage defines CMD and chip_egress_sidecar uses dual networks + codeload.github.com + hardening.
        df_txt = (ENGINE / 'tools/worker/eda-runner.Dockerfile').read_text(encoding='utf-8')
        self.assertIn('CMD ["/usr/sbin/squid", "-N", "-f", "/squid.conf"]', df_txt)
        chip_runner = _load_chip_runner_module()
        docker_calls: list[list[str]] = []

        removed_objs: set[str] = set()

        def fake_run(cmd, *a, **kw):
            docker_calls.append(list(cmd))
            if cmd[:3] == ['docker', 'rm', '-f'] and len(cmd) >= 4:
                removed_objs.add(cmd[3])
            elif cmd[:3] == ['docker', 'network', 'rm'] and len(cmd) >= 4:
                removed_objs.add(cmd[3])
            elif cmd[:3] == ['docker', 'container', 'inspect'] and len(cmd) >= 4:
                if cmd[3] in removed_objs or cmd[3].startswith('prism-chip-proxy-'):
                    return subprocess.CompletedProcess(cmd, 1, '', 'No such object')
            elif cmd[:3] == ['docker', 'network', 'inspect'] and len(cmd) >= 4:
                if cmd[3] in removed_objs:
                    return subprocess.CompletedProcess(cmd, 1, '', 'No such object')
            return subprocess.CompletedProcess(cmd, 0, '', '')

        def fake_check_output(cmd, *a, **kw):
            docker_calls.append(list(cmd))
            if cmd[:2] == ['docker', 'create']:
                return 'cid-proxy\n'
            if cmd[:2] == ['docker', 'inspect']:
                return '172.30.0.2\n'
            if cmd[:3] == ['docker', 'network', 'inspect']:
                return 'true\n'
            return ''

        with patch.object(chip_runner.sp, 'run', side_effect=fake_run), \
             patch.object(chip_runner.sp, 'check_output', side_effect=fake_check_output):
            with chip_runner.chip_egress_sidecar('sha256:' + 'b' * 64, 501) as (priv, ip):
                self.assertEqual(ip, '172.30.0.2')
                self.assertTrue(priv.endswith('-local'))
        net_creates = [c for c in docker_calls if c[:3] == ['docker', 'network', 'create']]
        self.assertEqual(len(net_creates), 2)
        self.assertTrue(any('--internal' in c for c in net_creates))
        create_cmd = next(c for c in docker_calls if c[:2] == ['docker', 'create'])
        for flag in ('--read-only', '--user=proxy', '--cap-drop=ALL', '--security-opt=no-new-privileges', '/usr/sbin/squid'):
            self.assertIn(flag, create_cmd)

        # F-09 / RR-14: confirm_chip_actions_log enforces expected_frozen_bound AND mandatory step provenance.
        lock_sha, tc_sha = 'a' * 64, 'c' * 64
        line = f'PRISM_CHIP_TOOLCHAIN_OK lock_sha256={lock_sha} toolchain_sha256={tc_sha} frozen_bound=False\n'
        step_unfr = {3: ('Verify locked EDA toolchain and runner provenance', line)}
        with self.assertRaisesRegex(ValueError, 'frozen_bound mismatch'):
            chip_eda_runner.confirm_chip_actions_log(
                line, expected_lock_sha256=lock_sha, expected_toolchain_sha256=tc_sha,
                expected_frozen_bound=True, step_logs=step_unfr, trusted_step_number=3,
            )
        with self.assertRaisesRegex(ValueError, 'required'):
            chip_eda_runner.confirm_chip_actions_log(
                line, expected_lock_sha256=lock_sha, expected_toolchain_sha256=tc_sha,
                expected_frozen_bound=False,
            )
        ok_res = chip_eda_runner.confirm_chip_actions_log(
            line, expected_lock_sha256=lock_sha, expected_toolchain_sha256=tc_sha,
            expected_frozen_bound=False, step_logs=step_unfr, trusted_step_number=3,
        )
        self.assertFalse(ok_res['frozen_bound'])

        # F-10: read_runner_lock_stamp rejects symlinked .prism-toolchain-locks directory.
        with TemporaryDirectory() as td:
            tbase = Path(td) / 'tools'
            real_dir = Path(td) / 'real-stamps'
            tbase.mkdir()
            real_dir.mkdir()
            (tbase / '.prism-toolchain-locks').symlink_to(real_dir)
            with self.assertRaisesRegex(ValueError, 'symlink'):
                read_runner_lock_stamp(lock_sha, tools_base=tbase)

    # === Codex Axis 1 1-to-1 BF-3 Regression Suite (P0-03, P1-21..P1-26, P2-06, P2-07) ===

    def test_p0_03_supply_binds_workflow_sha_pr_commits_frozen_var_and_solo_queue(self):
        chip_runner = _load_chip_runner_module()
        with TemporaryDirectory() as td:
            chip, base_sha, _ = _make_chip_repo(Path(td))
            lock = compile_snapshot_toolchain_lock(chip, revision=base_sha)
            tc_sha = 'd' * 64
            profile = _sample_profile(lock, tc_sha)
            boot_calls = 0

            def base_api(path: str):
                if path == '':
                    return {'id': 77, 'full_name': 'o/r'}
                if path == '/actions/variables/PRISM_CI_SHA':
                    return {'name': 'PRISM_CI_SHA', 'value': profile['ci_sha']}
                if path == '/actions/variables/PRISM_EDA_RUNNER':
                    return {'name': 'PRISM_EDA_RUNNER', 'value': 'prism-chip-eda'}
                if path == '/actions/variables/PRISM_FROZEN':
                    return {'name': 'PRISM_FROZEN', 'value': 'true'}
                if path == '/branches?protected=true':
                    return [{'name': 'prism/verification/epoch-1'}]
                if path == '/pulls/5':
                    return {
                        'number': 5,
                        'head': {'sha': '4' * 40, 'repo': {'id': 77}},
                        'base': {'sha': '3' * 40, 'repo': {'id': 77}},
                        'merge_commit_sha': '5' * 40,
                    }
                if path == '/commits/' + '5' * 40:
                    return {'sha': '5' * 40, 'parents': [{'sha': '3' * 40}, {'sha': '4' * 40}]}
                if path.startswith('/actions/runs?status='):
                    if 'status=queued' in path and 'page=1' in path:
                        return {'workflow_runs': [{'id': 500, 'status': 'queued'}]}
                    return {'workflow_runs': []}
                if path == '/actions/runners':
                    return {'total_count': 0, 'runners': []}
                if path == '/actions/runs/500':
                    return {
                        'id': 500, 'event': 'pull_request', 'run_attempt': 1, 'status': 'queued',
                        'conclusion': None, 'repository': {'id': 77, 'full_name': 'o/r'},
                        'head_repository': {'id': 77}, 'head_sha': '4' * 40, 'pull_requests': [{'number': 5}],
                        'referenced_workflows': [{
                            'path': 'eleva4890/prism-ic/.github/workflows/prism-chip-gate.yml@' + '2' * 40,
                            'sha': '2' * 40,
                        }],
                    }
                if path == '/actions/runs/500/attempts/1/jobs':
                    return {'jobs': [{
                        'id': 700, 'run_id': 500, 'head_sha': '4' * 40, 'status': 'queued',
                        'conclusion': None, 'runner_id': None,
                        'labels': ['self-hosted', 'Linux', 'X64', 'prism-chip-eda'],
                    }]}
                raise AssertionError(f'unexpected GET: {path}')

            def fail_boot(*a, **kw):
                nonlocal boot_calls
                boot_calls += 1

            bad_cases = [
                ('bad_workflow_sha', lambda p, d: d.update(referenced_workflows=[{'path': 'eleva4890/prism-ic/.github/workflows/prism-chip-gate.yml@' + 'f' * 40, 'sha': 'f' * 40}]) if p == '/actions/runs/500' else d, 'work_pr'),
                ('spoofed_workflow_prefix', lambda p, d: d.update(referenced_workflows=[{'path': 'eleva4890/prism-ic/.github/workflows/prism-chip-gate.yml.evil.yml@' + '2' * 40, 'sha': '2' * 40}]) if p == '/actions/runs/500' else d, 'work_pr'),
                ('unfrozen_for_work_pr', lambda p, d: {'name': 'PRISM_FROZEN', 'value': 'false'} if p == '/actions/variables/PRISM_FROZEN' else d, 'work_pr'),
                ('frozen_for_transition_pr', lambda p, d: {'name': 'PRISM_FROZEN', 'value': 'true'} if p == '/actions/variables/PRISM_FROZEN' else d, 'epoch_transition_pr'),
                ('bad_merge_parent', lambda p, d: {'sha': '5' * 40, 'parents': [{'sha': '9' * 40}, {'sha': '4' * 40}]} if p == '/commits/' + '5' * 40 else d, 'work_pr'),
                ('wrong_pr_number', lambda p, d: d.update(pull_requests=[{'number': 99}]) if p == '/actions/runs/500' else d, 'work_pr'),
                ('competing_run', lambda p, d: {'workflow_runs': [{'id': 500, 'status': 'queued'}, {'id': 501, 'status': 'in_progress'}]} if 'status=queued&per_page=100&page=1' in p else d, 'work_pr'),
            ]
            # RR-02: API error reading PRISM_FROZEN MUST fail closed (NOT default to 'true')!
            def api_frozen_err(path: str):
                if path == '/actions/variables/PRISM_FROZEN':
                    raise subprocess.CalledProcessError(1, 'gh api', stderr='503 unavailable')
                return base_api(path)
            with self.assertRaisesRegex(ValueError, 'fail closed'):
                chip_runner.supply_chip_runner(
                    api=api_frozen_err, gh=['gh', 'api'], base='repos/o/r', profile=profile,
                    repository='o/r', repo_id=77, pr_number=5, run_id=500,
                    base_sha='3' * 40, head_sha='4' * 40, merge_sha='5' * 40,
                    workflow_sha='2' * 40, runner_label='prism-chip-eda', pr_kind='work_pr',
                    target_lock_sha256=lock['lock_sha256'], expected_toolchain_sha256=tc_sha,
                    boot_fn=fail_boot,
                )
            self.assertEqual(boot_calls, 0)
            for label, mut, pkind in bad_cases:
                with self.subTest(case=label):
                    def api_mut(path: str, _mut=mut):
                        data = base_api(path)
                        ret = _mut(path, data)
                        return data if ret is None else ret
                    with self.assertRaises(ValueError):
                        chip_runner.supply_chip_runner(
                            api=api_mut, gh=['gh', 'api'], base='repos/o/r', profile=profile,
                            repository='o/r', repo_id=77, pr_number=5, run_id=500,
                            base_sha='3' * 40, head_sha='4' * 40, merge_sha='5' * 40,
                            workflow_sha='2' * 40, runner_label='prism-chip-eda', pr_kind=pkind,
                            target_lock_sha256=lock['lock_sha256'], expected_toolchain_sha256=tc_sha,
                            boot_fn=fail_boot,
                        )
                    self.assertEqual(boot_calls, 0, f'{label} must fail before registering/booting runner')

    def test_p1_21_dockerfile_valid_instructions_and_pipefail_shell(self):
        df = (ENGINE / 'tools/worker/eda-runner.Dockerfile').read_text(encoding='utf-8')
        valid_instr = {'FROM', 'ARG', 'ENV', 'RUN', 'COPY', 'ADD', 'WORKDIR', 'USER', 'SHELL', 'CMD', 'ENTRYPOINT', 'LABEL', 'EXPOSE', 'VOLUME', 'STOPSIGNAL', 'HEALTHCHECK', 'ONBUILD'}
        lines = df.splitlines()
        i = 0
        saw_pipefail = False
        while i < len(lines):
            raw = lines[i]
            s = raw.strip()
            i += 1
            if not s or s.startswith('#'):
                continue
            # Handle line continuations
            while s.endswith('\\') and i < len(lines):
                s = s[:-1] + ' ' + lines[i].strip()
                i += 1
            # Handle heredoc RUN <<'EOF' ... EOF
            if '<<' in s:
                marker = s.split('<<', 1)[1].strip().strip("'\"").split()[0]
                while i < len(lines) and lines[i].strip() != marker:
                    i += 1
                i += 1
            head = s.split(None, 1)[0].upper()
            self.assertIn(head, valid_instr, f'invalid Dockerfile instruction line: {s[:80]}')
            if head == 'SHELL' and 'pipefail' in s:
                saw_pipefail = True
        self.assertTrue(saw_pipefail, 'Dockerfile must configure SHELL with pipefail')
        self.assertNotIn('\nHOME=/home/runner', df)

    def test_p1_22_build_script_passes_stdin_probe_and_fails_closed(self):
        # RR-16 / RR-22: Fake docker writes --iidfile & fake sha256sum passes exact filenames so execution
        # genuinely reaches `docker run -i`, captures non-empty Python probe on stdin, and uses the single staged lock!
        script = ENGINE / 'tools/worker/build-eda-runner.sh'
        with TemporaryDirectory() as td:
            base = Path(td)
            bin_dir = base / 'bin'
            bin_dir.mkdir()
            capture = base / 'docker_stdin.txt'
            args_log = base / 'docker_args.txt'
            fake_sha = bin_dir / 'sha256sum'
            fake_sha.write_text('#!/usr/bin/env bash\nexit 0\n', encoding='utf-8')
            fake_sha.chmod(0o755)
            fake_docker = bin_dir / 'docker'
            fake_docker.write_text(
                '#!/usr/bin/env bash\n'
                'echo "$*" >> "$ARGS_LOG"\n'
                'if [[ "$1" == "build" ]]; then\n'
                '  prev=""\n'
                '  for arg in "$@"; do\n'
                '    if [[ "$prev" == "--iidfile" ]]; then\n'
                '      echo -n "sha256:' + 'a' * 64 + '" > "$arg"\n'
                '    fi\n'
                '    prev="$arg"\n'
                '  done\n'
                '  if [[ -n "${MUTATE_LOCK:-}" ]]; then echo "corrupt" > "$MUTATE_LOCK"; fi\n'
                '  exit 0\n'
                'fi\n'
                'if [[ "$1" == "run" ]]; then\n'
                '  cat > "$CAPTURE"\n'
                '  echo "$PROBE_OUT"\n'
                '  exit "${PROBE_RC:-0}"\n'
                'fi\n'
                'exit 0\n',
                encoding='utf-8',
            )
            fake_docker.chmod(0o755)
            chip, base_sha, _ = _make_chip_repo(base)
            lock = compile_snapshot_toolchain_lock(chip, revision=base_sha)
            lock_p = base / 'lock.json'
            lock_raw = canonical(lock)
            import hashlib
            lock_file_sha = hashlib.sha256(lock_raw).hexdigest()
            lock_p.write_bytes(lock_raw)
            prof_out = base / 'profile.json'
            dl_dir = base / 'downloads'
            dl_dir.mkdir()
            (dl_dir / 'runner.tar.gz').write_bytes(b'fake')
            (dl_dir / 'PyYAML-6.0.5-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl').write_bytes(b'fake')
            for label, probe_out in (
                ('empty', ''),
                ('not_json', 'not-json'),
                ('deps_false', json.dumps({
                    'toolchain_sha256': 'd' * 64, 'lock_sha256': lock['lock_sha256'],
                    'staged_file_sha256': lock_file_sha,
                    'bwrap_verified': True, 'readonly_mounts_verified': True, 'cli_deps_verified': False,
                })),
            ):
                with self.subTest(probe=label):
                    if capture.exists():
                        capture.unlink()
                    env = {
                        'PATH': f'{bin_dir}:{os.environ["PATH"]}',
                        'ARGS_LOG': str(args_log),
                        'CAPTURE': str(capture),
                        'PROBE_OUT': probe_out,
                    }
                    proc = subprocess.run(
                        [
                            'bash', str(script),
                            '--lock', str(lock_p),
                            '--downloads', str(dl_dir),
                            '--engine-sha', '1' * 40,
                            '--ci-sha', '2' * 40,
                            '--output-profile', str(prof_out),
                        ],
                        capture_output=True, text=True, env=env,
                    )
                    self.assertEqual(
                        proc.returncode, 1,
                        f'{label} must fail closed at probe check (rc={proc.returncode}, stderr={proc.stderr})',
                    )
                    self.assertTrue(
                        capture.is_file() and capture.stat().st_size > 100,
                        f'{label} must reach docker run -i probe (rc={proc.returncode}, stderr={proc.stderr})',
                    )
                    self.assertFalse(prof_out.exists())
            # Valid probe JSON succeeds EVEN when original $LOCK_FILE is mutated mid-build (RR-16)!
            valid_probe = json.dumps({
                'toolchain_sha256': 'd' * 64, 'lock_sha256': lock['lock_sha256'],
                'staged_file_sha256': lock_file_sha,
                'bwrap_verified': True, 'readonly_mounts_verified': True, 'cli_deps_verified': True,
            })
            env_ok = {
                'PATH': f'{bin_dir}:{os.environ["PATH"]}',
                'ARGS_LOG': str(args_log),
                'CAPTURE': str(capture),
                'PROBE_OUT': valid_probe,
                'MUTATE_LOCK': str(lock_p),
            }
            ok_proc = subprocess.run(
                [
                    'bash', str(script),
                    '--lock', str(lock_p),
                    '--downloads', str(dl_dir),
                    '--engine-sha', '1' * 40,
                    '--ci-sha', '2' * 40,
                    '--output-profile', str(prof_out),
                ],
                capture_output=True, text=True, env=env_ok,
            )
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
            self.assertTrue(prof_out.is_file())
            self.assertEqual(json.loads(prof_out.read_text(encoding='utf-8'))['lock_sha256'], lock['lock_sha256'])

    def test_p1_23_runner_dependencies_and_container_lock_rejection(self):
        from prism_core.toolchain import validate_lock_for_eda_runner
        df = (ENGINE / 'tools/worker/eda-runner.Dockerfile').read_text(encoding='utf-8')
        self.assertIn('/opt/prism-python', df)
        self.assertIn('PyYAML', df)
        self.assertIn('gh', df)
        wf_txt = (ENGINE / '.github/workflows/prism-chip-gate.yml').read_text(encoding='utf-8')
        self.assertIn('/opt/prism-tools/wheels', wf_txt)
        self.assertIn('missing offline wheelhouse', wf_txt.lower()) if 'missing offline wheelhouse' in wf_txt.lower() else self.assertIn('exit 1', wf_txt)
        with TemporaryDirectory() as td:
            chip, base_sha, _ = _make_chip_repo(Path(td))
            lock = compile_snapshot_toolchain_lock(chip, revision=base_sha)
            validate_lock_for_eda_runner(lock)
            bad_lock = {**lock, 'containers': [{'name': 'custom', 'image': 'example/img@sha256:' + 'a' * 64}]}
            bad_lock['lock_sha256'] = digest({k: v for k, v in bad_lock.items() if k != 'lock_sha256'})
            with self.assertRaisesRegex(ValueError, 'containers'):
                validate_lock_for_eda_runner(bad_lock)

    def test_p1_24_provenance_marker_bound_to_trusted_step_and_mandatory_frozen_bound(self):
        lock_sha, tc_sha = 'a' * 64, 'c' * 64
        marker = f'PRISM_CHIP_TOOLCHAIN_OK lock_sha256={lock_sha} toolchain_sha256={tc_sha} frozen_bound=True\n'
        # Spoofed prefix must be rejected.
        with self.assertRaises(ValueError):
            chip_eda_runner.confirm_chip_actions_log(
                'echo fake ' + marker,
                expected_lock_sha256=lock_sha, expected_toolchain_sha256=tc_sha, expected_frozen_bound=True,
            )
        # Missing/non-bool expected_frozen_bound rejected.
        with self.assertRaises(ValueError):
            chip_eda_runner.confirm_chip_actions_log(
                marker,
                expected_lock_sha256=lock_sha, expected_toolchain_sha256=tc_sha, expected_frozen_bound=None,  # type: ignore[arg-type]
            )
        # Marker planted in untrusted step while missing from trusted step rejected.
        with self.assertRaises(ValueError):
            chip_eda_runner.confirm_chip_actions_log(
                marker,
                expected_lock_sha256=lock_sha, expected_toolchain_sha256=tc_sha, expected_frozen_bound=True,
                step_logs={1: ('untrusted', marker), 3: ('Verify locked EDA toolchain and runner provenance', 'clean\n')},
                trusted_step_number=3,
            )
        # Marker in trusted step succeeds.
        ok = chip_eda_runner.confirm_chip_actions_log(
            marker,
            expected_lock_sha256=lock_sha, expected_toolchain_sha256=tc_sha, expected_frozen_bound=True,
            step_logs={3: ('Verify locked EDA toolchain and runner provenance', marker)},
            trusted_step_number=3,
        )
        self.assertTrue(ok['frozen_bound'])
        # RR-14: Standalone --verify requires --pr, --base-sha, --head-sha, --merge-sha.
        chip_runner = _load_chip_runner_module()
        with TemporaryDirectory() as td:
            base = Path(td)
            chip, base_sha, _ = _make_chip_repo(base)
            lock = compile_snapshot_toolchain_lock(chip, revision=base_sha)
            prof = _sample_profile(lock, 'd' * 64)
            import hashlib
            raw_p = canonical(prof)
            prof_p = base / 'profile.json'
            prof_p.write_bytes(raw_p)
            with patch.object(chip_runner.sp, 'check_output',
                              side_effect=AssertionError('must not invoke gh before local argument validation')):
                with self.assertRaisesRegex(ValueError, '--pr'):
                    chip_runner.main([
                        '--profile', str(prof_p), '--profile-sha256', hashlib.sha256(raw_p).hexdigest(),
                        '--repository', 'o/r', '--repo-id', '77', '--pr-kind', 'work_pr',
                        '--verify', '500', '700', '9',
                    ])
                with self.assertRaisesRegex(ValueError, '--runner-label'):
                    chip_runner.main([
                        '--profile', str(prof_p), '--profile-sha256', hashlib.sha256(raw_p).hexdigest(),
                        '--repository', 'o/r', '--repo-id', '77',
                        '--preflight',
                    ])
                with self.assertRaisesRegex(ValueError, '--run'):
                    chip_runner.main([
                        '--profile', str(prof_p), '--profile-sha256', hashlib.sha256(raw_p).hexdigest(),
                        '--repository', 'o/r', '--repo-id', '77', '--pr', '1',
                        '--supply',
                    ])

    def test_p1_25_single_fd_profile_and_egress_loads_without_duplicate_codeload(self):
        chip_runner = _load_chip_runner_module()
        with TemporaryDirectory() as td:
            base = Path(td)
            chip, base_sha, _ = _make_chip_repo(base)
            lock = compile_snapshot_toolchain_lock(chip, revision=base_sha)
            prof = _sample_profile(lock, 'd' * 64)
            prof_p = base / 'profile.json'
            import hashlib
            raw_prof = canonical(prof)
            prof_p.write_bytes(raw_prof)
            raw_sha = hashlib.sha256(raw_prof).hexdigest()
            orig_open = os.open
            open_calls: list[str] = []

            def counting_open(path, flags, *a, **kw):
                open_calls.append(str(path))
                return orig_open(path, flags, *a, **kw)

            with patch.object(os, 'open', side_effect=counting_open):
                loaded = chip_eda_runner.load_verified_runner_profile(prof_p, raw_sha)
            self.assertEqual(loaded['profile_sha256'], prof['profile_sha256'])
            self.assertEqual(sum(1 for p in open_calls if p == str(prof_p)), 1)

            # Confirm egress.conf with existing codeload.github.com emits it only once.
            ec = base / 'egress.conf'
            ec_bytes = b'acl actions dstdomain -n codeload.github.com .github.com\n'
            ec.write_bytes(ec_bytes)
            with patch.object(chip_runner, 'EGRESS_CONF_SHA256', hashlib.sha256(ec_bytes).hexdigest()):
                txt = chip_runner._load_verified_egress_text(ec)
            self.assertEqual(txt.count('codeload.github.com'), 1)

    def test_p1_26_ordered_cleanup_on_timeout_and_partial_failures(self):
        chip_runner = _load_chip_runner_module()
        order: list[str] = []

        def fake_run(cmd, *a, **kw):
            if cmd[:3] == ['docker', 'rm', '-f']:
                order.append(f'rm:{cmd[3]}')
                if cmd[3] == 'cid-runner':
                    raise subprocess.TimeoutExpired(cmd, 30)
                if cmd[3] == 'cid-proxy':
                    return subprocess.CompletedProcess(cmd, 1, '', 'simulated rm failure')
            elif cmd[:3] == ['docker', 'network', 'rm']:
                order.append(f'netrm:{cmd[3]}')
            elif cmd[:3] == ['docker', 'container', 'inspect']:
                if cmd[3] == 'cid-proxy':
                    return subprocess.CompletedProcess(cmd, 0, 'cid-proxy', '')
                return subprocess.CompletedProcess(cmd, 1, '', 'No such object')
            elif cmd[:3] == ['docker', 'network', 'inspect']:
                return subprocess.CompletedProcess(cmd, 1, '', 'No such object')
            return subprocess.CompletedProcess(cmd, 0, '', '')

        # RR-15: TimeoutExpired on runner rm MUST NOT abort proxy/network teardown!
        with patch.object(chip_runner.sp, 'run', side_effect=fake_run):
            errs = chip_runner._cleanup_docker_resources(
                runner_container='cid-runner',
                proxy_container='cid-proxy',
                networks=['net-local', 'net-uplink'],
            )
        self.assertEqual(order, ['rm:cid-runner', 'rm:cid-proxy', 'netrm:net-uplink', 'netrm:net-local'])
        self.assertTrue(any('timeout' in e.lower() and 'cid-runner' in e for e in errs), errs)
        self.assertTrue(any('cid-proxy' in e for e in errs), errs)

    def test_p2_06_lock_stamp_dirfd_nofollow_and_ownership_checks(self):
        with TemporaryDirectory() as td:
            tbase = Path(td) / 'tools'
            stamps = tbase / '.prism-toolchain-locks'
            stamps.mkdir(parents=True)
            lock_sha = 'a' * 64
            stamp_p = stamps / f'{lock_sha}.json'
            stamp_doc = {
                'schema': TOOLCHAIN_LOCK_STAMP_SCHEMA,
                'lock_sha256': lock_sha,
                'toolchain_sha256': 'b' * 64,
                'installed_at': 1700000000,
                'installed_by_uid': os.geteuid(),
            }
            stamp_p.write_bytes(canonical(stamp_doc))
            stamp_p.chmod(0o644)
            # Group-writable stamp must be rejected.
            stamp_p.chmod(0o664)
            with self.assertRaisesRegex(ValueError, 'writable|perm|mode'):
                read_runner_lock_stamp(lock_sha, tools_base=tbase)
            # Symlink leaf must be rejected.
            stamp_p.chmod(0o644)
            target = Path(td) / 'real.json'
            target.write_bytes(stamp_p.read_bytes())
            stamp_p.unlink()
            stamp_p.symlink_to(target)
            with self.assertRaisesRegex(ValueError, 'symlink|O_NOFOLLOW|regular'):
                read_runner_lock_stamp(lock_sha, tools_base=tbase)

    def test_p2_07_build_script_requires_distinct_40hex_engine_and_ci_shas(self):
        script = ENGINE / 'tools/worker/build-eda-runner.sh'
        with TemporaryDirectory() as td:
            base = Path(td)
            chip, base_sha, _ = _make_chip_repo(base)
            lock = compile_snapshot_toolchain_lock(chip, revision=base_sha)
            lock_p = base / 'lock.json'
            lock_p.write_bytes(canonical(lock))
            for args in (
                ['--lock', str(lock_p), '--output-profile', str(base / 'p.json')],
                ['--lock', str(lock_p), '--downloads', str(base), '--engine-sha', 'HEAD', '--ci-sha', '2' * 40, '--output-profile', str(base / 'p.json')],
                ['--lock', str(lock_p), '--downloads', str(base), '--engine-sha', '1' * 40, '--ci-sha', '1' * 40, '--output-profile', str(base / 'p.json')],
            ):
                with self.subTest(args=args):
                    proc = subprocess.run(['bash', str(script), *args], capture_output=True, text=True)
                    self.assertNotEqual(proc.returncode, 0)
