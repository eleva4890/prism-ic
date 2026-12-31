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
            proof = chip_eda_runner.confirm_chip_actions_log(
                log_line, expected_lock_sha256=lock['lock_sha256'], expected_toolchain_sha256=tc_sha,
            )
            self.assertTrue(proof['frozen_bound'])
            with self.assertRaises(ValueError):
                chip_eda_runner.confirm_chip_actions_log(
                    log_line + log_line, expected_lock_sha256=lock['lock_sha256'], expected_toolchain_sha256=tc_sha,
                )
            with self.assertRaises(ValueError):
                chip_eda_runner.confirm_chip_actions_log(
                    log_line.replace(tc_sha, 'e' * 64),
                    expected_lock_sha256=lock['lock_sha256'], expected_toolchain_sha256=tc_sha,
                )

            # Build Actions log ZIP fixture and mock gh api endpoints.
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as zf:
                zf.writestr('0_chip-gate.txt', 'header\n' + log_line)
            log_zip = buf.getvalue()

            state = {'runners': [], 'status': 'queued', 'conclusion': None, 'runner_id': None}

            def fake_api(path: str):
                if path == '/actions/runners':
                    return {'total_count': len(state['runners']), 'runners': list(state['runners'])}
                if path == '/actions/runs/500':
                    return {
                        'id': 500, 'event': 'pull_request', 'run_attempt': 1, 'status': state['status'],
                        'conclusion': state['conclusion'], 'repository': {'id': 77, 'full_name': 'o/r'},
                        'head_repository': {'id': 77}, 'head_sha': '4' * 40, 'pull_requests': [{'number': 5}],
                    }
                if path == '/actions/runs/500/attempts/1/jobs':
                    return {'jobs': [{
                        'id': 700, 'run_id': 500, 'head_sha': '4' * 40, 'status': state['status'],
                        'conclusion': state['conclusion'], 'runner_id': state['runner_id'],
                        'labels': ['self-hosted', 'Linux', 'X64', 'prism-chip-eda'],
                    }]}
                if path == '/actions/runs/500/artifacts':
                    return {'total_count': 0}
                raise AssertionError(f'unexpected api GET: {path}')

            class _FakePopen:
                def __init__(self, *args, **kwargs):
                    self.stdout = io.BytesIO(b'ZmFrZS1qaXQ=\n')
                    state['runners'] = [{
                        'id': 88, 'name': 'prism-chip-500', 'status': 'offline', 'busy': False,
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

                def kill(self):
                    pass

            def fake_boot(prof, name, stream):
                self.assertEqual(prof['lock_sha256'], lock['lock_sha256'])
                self.assertEqual(name, 'prism-chip-500')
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
                if path == '/actions/runs/500':
                    data['head_repository']['id'] = 9999
                return data

            with self.assertRaisesRegex(ValueError, 'fork PRs rejected'):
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

        def fake_run(cmd, *a, **kw):
            docker_calls.append(list(cmd))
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

        # F-09: confirm_chip_actions_log enforces expected_frozen_bound.
        lock_sha, tc_sha = 'a' * 64, 'c' * 64
        line = f'PRISM_CHIP_TOOLCHAIN_OK lock_sha256={lock_sha} toolchain_sha256={tc_sha} frozen_bound=False\n'
        with self.assertRaisesRegex(ValueError, 'frozen_bound mismatch'):
            chip_eda_runner.confirm_chip_actions_log(
                line, expected_lock_sha256=lock_sha, expected_toolchain_sha256=tc_sha,
                expected_frozen_bound=True,
            )
        ok_res = chip_eda_runner.confirm_chip_actions_log(
            line, expected_lock_sha256=lock_sha, expected_toolchain_sha256=tc_sha,
            expected_frozen_bound=False,
        )
        self.assertFalse(ok_res['frozen_bound'])

        # F-10: read_runner_lock_stamp rejects symlinked .prism-toolchain-locks directory.
        with TemporaryDirectory() as td:
            tbase = Path(td) / 'tools'
            real_dir = Path(td) / 'real-stamps'
            tbase.mkdir()
            real_dir.mkdir()
            (tbase / '.prism-toolchain-locks').symlink_to(real_dir)
            with self.assertRaisesRegex(ValueError, 'must not be a symlink'):
                read_runner_lock_stamp(lock_sha, tools_base=tbase)
