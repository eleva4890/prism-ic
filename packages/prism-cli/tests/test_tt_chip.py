"""Offline acceptance tests for Tiny Tapeout chip integration (P1-A, P1-B, P1-C)."""
from __future__ import annotations

from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import yaml

from prism_core import dac_submission as policy
from prism_core.repo_identity import evaluate_github_repo_metadata, evaluate_repo_rename, parse_origin_url, validate_repo_name
from prism_core.tt_evidence import validate_precheck_xml
from prism_core.tt_shuttle import get_shuttle_profile, resolve_precheck_revision, validate_analog_interface, validate_tt_info_yaml
from prism_runtime import cli, personal
from prism_runtime.github import diagnose_origin, require_origin
from prism_runtime.tt_archive import pack


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        'GIT_AUTHOR_NAME': 'PRISM Test',
        'GIT_AUTHOR_EMAIL': 'test@example.invalid',
        'GIT_COMMITTER_NAME': 'PRISM Test',
        'GIT_COMMITTER_EMAIL': 'test@example.invalid',
    }
    return subprocess.run(['git', '-C', str(cwd), *args], env=env, capture_output=True, text=True, check=True).stdout.strip()


def _run_cli(argv: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(argv)
    return rc, json.loads(buf.getvalue())


def _pinout_base(*, ua: dict[int, str] | None = None) -> dict[str, str]:
    out = {}
    for bank in ('ui', 'uo', 'uio'):
        for i in range(8):
            out[f'{bank}[{i}]'] = f'{bank}_{i}'
    if ua is not None:
        for i, label in ua.items():
            out[f'ua[{i}]'] = label
    return out


def _digital_verilog(top: str) -> str:
    return f"""`default_nettype none
module {top} (
    input  wire [7:0] ui_in,
    output wire [7:0] uo_out,
    input  wire [7:0] uio_in,
    output wire [7:0] uio_out,
    output wire [7:0] uio_oe,
    input  wire       ena,
    input  wire       clk,
    input  wire       rst_n
);
  assign uo_out = ui_in;
  assign uio_out = 8'b0;
  assign uio_oe = 8'b0;
endmodule
"""


def _analog_verilog(top: str, *, uses_vapwr: bool) -> str:
    vapwr_line = '    input  wire       VAPWR,\n' if uses_vapwr else ''
    return f"""`default_nettype none
module {top} (
    input  wire       VGND,
    input  wire       VDPWR,
{vapwr_line}    input  wire [7:0] ui_in,
    output wire [7:0] uo_out,
    input  wire [7:0] uio_in,
    output wire [7:0] uio_out,
    output wire [7:0] uio_oe,
    inout  wire [7:0] ua,
    input  wire       ena,
    input  wire       clk,
    input  wire       rst_n
);
endmodule
"""


def _analog_lef(top: str, *, uses_vapwr: bool, ua_indices: list[int]) -> str:
    pins = ['VGND', 'VDPWR', *(['VAPWR'] if uses_vapwr else []), *(f'ua[{i}]' for i in ua_indices)]
    body = '\n'.join(f'  PIN {p}\n    DIRECTION INOUT ;\n  END {p}' for p in pins)
    return f'VERSION 5.7 ;\nMACRO {top}\n{body}\nEND {top}\nEND LIBRARY\n'


def _precheck_xml(checks: tuple[str, ...], *, fail: str | None = None, error: str | None = None, skip: str | None = None) -> str:
    parts = ['<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="precheck">']
    for name in checks:
        esc = name.replace('&', '&amp;')
        if name == fail:
            parts.append(f'<testcase name="{esc}"><failure message="failed"/></testcase>')
        elif name == error:
            parts.append(f'<testcase name="{esc}"><error message="boom"/></testcase>')
        elif name == skip:
            parts.append(f'<testcase name="{esc}"><skipped/></testcase>')
        else:
            parts.append(f'<testcase name="{esc}"/>')
    parts.append('</testsuite></testsuites>')
    return ''.join(parts)


def _make_tt_digital_repo(root: Path, *, top: str = 'tt_um_demo_digital') -> str:
    _git(root, 'init', '-b', 'main')
    _git(root, 'remote', 'add', 'origin', 'https://github.com/eleva4890/tt-sky27a-demo-digital.git')
    (root / 'src').mkdir(parents=True)
    (root / 'docs').mkdir(parents=True)
    info = {
        'yaml_version': 6,
        'project': {
            'title': 'Demo Digital',
            'author': 'eleva',
            'language': 'Verilog',
            'clock_hz': 10_000_000,
            'tiles': '1x1',
            'top_module': top,
            'source_files': ['project.v'],
        },
        'pinout': _pinout_base(),
    }
    (root / 'info.yaml').write_text(yaml.safe_dump(info, sort_keys=False), encoding='utf-8')
    (root / 'docs/info.md').write_text('# Demo Digital\n', encoding='utf-8')
    (root / 'LICENSE').write_text('Apache-2.0\n', encoding='utf-8')
    (root / 'src/project.v').write_text(_digital_verilog(top), encoding='utf-8')
    _git(root, 'add', '.')
    _git(root, 'commit', '-m', 'init digital TT repo')
    return _git(root, 'rev-parse', 'HEAD')


def _minimal_gds_bytes(top_cell: str, *, subcells: tuple[str, ...] = ()) -> bytes:
    """Build a valid minimal GDSII binary stream containing `top_cell` (referencing optional `subcells`)."""
    def _rec(tag: int, payload: bytes = b'') -> bytes:
        return struct.pack('>HH', 4 + len(payload), tag) + payload

    def _str(tag: int, text: str) -> bytes:
        raw = text.encode('ascii')
        if len(raw) % 2:
            raw += b'\x00'
        return _rec(tag, raw)

    ts = b'\x00' * 24
    parts = [
        _rec(0x0002, struct.pack('>H', 600)),  # HEADER v6
        _rec(0x0102, ts),                      # BGNLIB
        _str(0x0206, 'PRISMLIB'),              # LIBNAME
        _rec(0x0305, b'\x00' * 16),            # UNITS
    ]
    for sub in subcells:
        parts.extend([_rec(0x0502, ts), _str(0x0606, sub), _rec(0x0700)])
    parts.extend([_rec(0x0502, ts), _str(0x0606, top_cell)])
    for sub in subcells:
        parts.extend([_rec(0x0A00), _str(0x1206, sub), _rec(0x1003, b'\x00' * 8), _rec(0x1100)])
    parts.extend([_rec(0x0700), _rec(0x0400)])  # ENDSTR, ENDLIB
    return b''.join(parts)


def _make_tt_analog_repo(root: Path, *, top: str = 'tt_um_eleva_ccro_adc', uses_vapwr: bool = True, analog_pins: int = 4) -> str:
    _git(root, 'init', '-b', 'main')
    _git(root, 'remote', 'add', 'origin', 'https://github.com/eleva4890/tt-sky26e-ccro-adc.git')
    for d in ('src', 'docs', 'lef', 'gds'):
        (root / d).mkdir(parents=True)
    info = {
        'yaml_version': 6,
        'project': {
            'title': 'CCRO ADC',
            'author': 'eleva',
            'language': 'Analog',
            'clock_hz': 0,
            'tiles': '1x2',
            'top_module': top,
            'analog_pins': analog_pins,
            'uses_vapwr': uses_vapwr,
            'source_files': ['project.v'],
        },
        'pinout': _pinout_base(ua={i: f'ain_{i}' for i in range(analog_pins)}),
    }
    (root / 'info.yaml').write_text(yaml.safe_dump(info, sort_keys=False), encoding='utf-8')
    (root / 'docs/info.md').write_text('# CCRO ADC\n', encoding='utf-8')
    (root / 'LICENSE').write_text('Apache-2.0\n', encoding='utf-8')
    (root / 'src/project.v').write_text(_analog_verilog(top, uses_vapwr=uses_vapwr), encoding='utf-8')
    (root / f'lef/{top}.lef').write_text(
        _analog_lef(top, uses_vapwr=uses_vapwr, ua_indices=list(range(analog_pins))),
        encoding='utf-8',
    )
    (root / f'gds/{top}.gds').write_bytes(_minimal_gds_bytes(top))
    _git(root, 'add', '.')
    _git(root, 'commit', '-m', 'init analog TT repo')
    return _git(root, 'rev-parse', 'HEAD')


class TinyTapeoutChipTests(unittest.TestCase):
    def test_p1a_207_style_tt_names_origin_validation_and_token_redaction(self):
        """Acceptance #1: 207 diverse TT repo names pass offline chip-mode name checks; protected/mock/token URLs fail closed."""
        # Build a 207-entry representative corpus covering uppercase, underscores, dots, hyphens, and 143 distinct owners
        names_207: list[str] = [
            'eleva4890/phy-stage3cd',
            'eleva4890/prism-phy-stage3cd',
            'eleva4890/tt-sky26e-ccro-adc',
            'eleva4890/prism-tt_gpio',
            'eleva4890/prism-Demo',
            'eleva4890/prism-' + 'a' * 64,
            'eleva4890/prism-' + 'a' * 65,
            'example/prism-demo',
        ]
        for idx in range(len(names_207), 207):
            owner = f'user-{idx % 143:03d}'
            if idx % 3 == 0:
                repo = f'tt_um_Proj_{idx:03d}'
            elif idx % 3 == 1:
                repo = f'TT-Sky26e.Block-{idx:03d}'
            else:
                repo = f'analog_sensor_v{idx:03d}'
            names_207.append(f'{owner}/{repo}')
        self.assertEqual(len(set(names_207)), 207)

        with TemporaryDirectory(prefix='prism-tt-207-', dir='/tmp') as td:
            repo_dir = Path(td)
            _git(repo_dir, 'init', '-q')
            _git(repo_dir, 'remote', 'add', 'origin', 'https://github.com/example/placeholder.git')

            for full in names_207:
                _git(repo_dir, 'remote', 'set-url', 'origin', f'https://github.com/{full}.git')
                require_origin(repo_dir, full, mode='chip')
                res = validate_repo_name(full, mode='chip', role='chip_dev')
                self.assertTrue(res['ok'], res)

            # Protected PRISM engine/templates & reserved prism-mock-* MUST be rejected in chip mode
            for blocked in (
                'eleva4890/prism',
                'eleva4890/prism-ic',
                'eleva4890/prism-chip-template',
                'eleva4890/prism-chip-template-public',
                'eleva4890/prism-mock-demo',
            ):
                _git(repo_dir, 'remote', 'set-url', 'origin', f'https://github.com/{blocked}.git')
                with self.assertRaises(ValueError, msg=f'expected reject for {blocked}'):
                    require_origin(repo_dir, blocked, mode='chip')

            # Allowed owner restriction rejects foreign owners cleanly
            chk_owner = validate_repo_name('otheruser/tt-sky26e-ccro-adc', mode='chip', role='chip_dev', allowed_owners=('eleva4890',))
            self.assertFalse(chk_owner['ok'])
            self.assertEqual(chk_owner['code'], 'owner_not_allowed')

            # Embedded token URL must fail closed and NEVER echo the secret token
            secret_tok = 'ghp_SUPERSECRETTOKEN987654'
            _git(repo_dir, 'remote', 'set-url', 'origin', f'https://{secret_tok}@github.com/eleva4890/phy-stage3cd.git')
            parsed = parse_origin_url(f'https://{secret_tok}@github.com/eleva4890/phy-stage3cd.git')
            self.assertFalse(parsed['ok'])
            self.assertEqual(parsed['code'], 'token_in_origin_url')
            self.assertNotIn(secret_tok, json.dumps(parsed))
            diag = diagnose_origin(repo_dir, mode='chip')
            self.assertFalse(diag['ok'])
            self.assertNotIn(secret_tok, json.dumps(diag))

    def test_p1a_metadata_roles_rename_and_personal_ledger_alias_preserves_owner_and_signatures(self):
        """Acceptance #2: role-based metadata, rename vs repo-ID reuse, owner transfer, org, fork, archive, and immutable ledger."""
        sha = '093442b9ca5e3d4070d49ebb095b6b8bf120e4ae'
        base_meta = {
            'id': 1511961551,
            'full_name': 'eleva4890/prism-phy-stage3cd',
            'owner': {'id': 359151946, 'login': 'eleva4890', 'type': 'User'},
            'private': True,
            'visibility': 'private',
            'fork': False,
            'archived': False,
            'default_branch': 'main',
            'permissions': {'admin': True, 'push': True, 'pull': True},
        }
        # Normal rename (same ID, same owner ID, same SHA)
        rn_ok = evaluate_repo_rename(
            old_repo='eleva4890/phy-stage3cd',
            old_repo_id=1511961551,
            old_owner_id=359151946,
            old_origin_url='https://github.com/eleva4890/phy-stage3cd.git',
            new_origin_url='https://github.com/eleva4890/prism-phy-stage3cd.git',
            new_meta=base_meta,
            target_sha=sha,
            current_branch_sha=sha,
            is_submission_repo=True,
        )
        self.assertTrue(rn_ok['ok'], rn_ok)
        self.assertTrue(rn_ok['preserve_old_evidence'])
        self.assertFalse(rn_ok['mutates_existing_signatures'])
        self.assertTrue(rn_ok['impacts']['tt_resubmit_required'])
        self.assertIn('change-project-repo', rn_ok['impacts']['tt_change_repo_guide'])

        # Different repo ID reusing same name -> rejected
        rn_bad_id = evaluate_repo_rename(
            old_repo='eleva4890/phy-stage3cd',
            old_repo_id=1511961551,
            old_owner_id=359151946,
            old_origin_url='https://github.com/eleva4890/phy-stage3cd.git',
            new_origin_url='https://github.com/eleva4890/prism-phy-stage3cd.git',
            new_meta={**base_meta, 'id': 999999999},
            target_sha=sha,
            current_branch_sha=sha,
        )
        self.assertFalse(rn_bad_id['ok'])
        self.assertIn('repo_id_mismatch', [v['code'] for v in rn_bad_id['violations']])

        # Owner transfer -> rejected
        rn_transfer = evaluate_repo_rename(
            old_repo='eleva4890/phy-stage3cd',
            old_repo_id=1511961551,
            old_owner_id=359151946,
            old_origin_url='https://github.com/eleva4890/phy-stage3cd.git',
            new_origin_url='https://github.com/otherorg/prism-phy-stage3cd.git',
            new_meta={**base_meta, 'full_name': 'otherorg/prism-phy-stage3cd', 'owner': {'id': 777, 'login': 'otherorg', 'type': 'Organization'}},
            target_sha=sha,
            current_branch_sha=sha,
        )
        self.assertFalse(rn_transfer['ok'])
        self.assertIn('owner_transfer_detected', [v['code'] for v in rn_transfer['violations']])

        # Public read-only import & Organization ownership accepted for tt_read_import; fork/archive blocked by default
        org_public = {
            'id': 42,
            'full_name': 'TinyTapeout/ttsky-analog-template',
            'owner': {'id': 99, 'login': 'TinyTapeout', 'type': 'Organization'},
            'private': False,
            'visibility': 'public',
            'fork': False,
            'archived': False,
            'default_branch': 'main',
            'permissions': {'pull': True, 'push': False},
        }
        pub_read = evaluate_github_repo_metadata(org_public, role='tt_read_import', mode='chip')
        self.assertTrue(pub_read['ok'], pub_read)
        fork_bad = evaluate_github_repo_metadata({**base_meta, 'fork': True}, role='chip_dev', mode='chip')
        self.assertIn('fork_not_allowed', [v['code'] for v in fork_bad['violations']])
        arch_bad = evaluate_github_repo_metadata({**base_meta, 'archived': True}, role='chip_dev', mode='chip')
        self.assertIn('archived_not_allowed', [v['code'] for v in arch_bad['violations']])
        same_id_sub = evaluate_github_repo_metadata(base_meta, role='tt_submission', mode='chip', dev_repo_id=1511961551)
        self.assertIn('same_repo_id_as_dev', [v['code'] for v in same_id_sub['violations']])

        # Real Personal ledger rename alias keeps owner.json bytes 100% immutable!
        with TemporaryDirectory(prefix='prism-tt-alias-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            _git(repo, 'init', '-b', 'main')
            _git(repo, 'remote', 'add', 'origin', 'https://github.com/eleva4890/phy-stage3cd.git')
            (repo / 'README.md').write_text('chip\n', encoding='utf-8')
            _git(repo, 'add', '.')
            _git(repo, 'commit', '-m', 'init')
            head = _git(repo, 'rev-parse', 'HEAD')
            meta_file = base / 'renamed_meta.json'
            meta_file.write_text(json.dumps(base_meta), encoding='utf-8')

            with patch.dict(os.environ, {'HOME': str(fake_home)}):
                personal.register_owner(
                    repo,
                    {'schema': personal.TRUSTFUL, 'repo': 'eleva4890/phy-stage3cd', 'repo_id': 1511961551, 'approver': 'eleva'},
                    mode='chip',
                )
                folder = personal.directory(repo, 1511961551)
                owner_bytes_before = (folder / 'owner.json').read_bytes()

                # Simulate GitHub rename on local remote
                _git(repo, 'remote', 'set-url', 'origin', 'https://github.com/eleva4890/prism-phy-stage3cd.git')
                with self.assertRaises(ValueError):
                    with personal.locked(repo, 1511961551, mode='chip'):
                        pass

                # Record confirmed append-only alias via CLI
                rc, rn_out = _run_cli([
                    'tt-rename-check', '--root', str(repo), '--mode', 'chip',
                    '--old-repo', 'eleva4890/phy-stage3cd', '--new-repo', 'eleva4890/prism-phy-stage3cd',
                    '--repo-id', '1511961551', '--owner-id', '359151946',
                    '--sha', head, '--meta', str(meta_file),
                    '--apply-alias', '--confirm-alias', '--confirmed-by', 'eleva', '--json',
                ])
                self.assertEqual(rc, 0, rn_out)
                self.assertIn('alias_recorded', rn_out)
                # Ledger opens cleanly with renamed origin AND owner.json was never altered!
                with personal.locked(repo, 1511961551, mode='chip') as (_, owner_after):
                    self.assertEqual(owner_after['repo'], 'eleva4890/phy-stage3cd')
                self.assertEqual((folder / 'owner.json').read_bytes(), owner_bytes_before)

    def test_p1b_p1c_sky_digital_and_analog_3v3_e2e_and_negative_controls(self):
        """Acceptance #3, #4, #5: SKY digital + analog 3.3 V E2E offline, all negative cases, zero side effects."""
        with TemporaryDirectory(prefix='prism-tt-e2e-', dir='/tmp') as td:
            base = Path(td)
            dig_repo = base / 'tt-digital'
            ana_repo = base / 'tt-analog'
            dig_repo.mkdir()
            ana_repo.mkdir()

            dig_sha = _make_tt_digital_repo(dig_repo)
            ana_sha = _make_tt_analog_repo(ana_repo, uses_vapwr=True, analog_pins=4)
            def_sha = sha256(b'SKY130A-1x2-3V3-DEF-VAPWR').hexdigest()
            def_binding_path = base / 'def_3v3.json'
            def_binding_path.write_text(json.dumps({
                'tiles': '1x2',
                'def_sha256': def_sha,
                'supports_3v3': True,
                'power_rails': ['VGND', 'VDPWR', 'VAPWR'],
            }), encoding='utf-8')

            # 1. Digital E2E (ttsky27a, 19 checks, no rename)
            rc_di, di_doc = _run_cli([
                'tt-chip-import', '--source', str(dig_repo), '--shuttle', 'ttsky27a', '--flow', 'digital', '--json',
            ])
            self.assertEqual(rc_di, 0, di_doc)
            self.assertTrue(di_doc['ok'])
            self.assertEqual(di_doc['info_check']['top_uniqueness'], 'unverified')
            self.assertTrue(di_doc['pre_push_warnings'])

            dig_stage_dir = base / 'dig-stage'
            rc_ds, ds_doc = _run_cli([
                'tt-chip-stage', '--source', str(dig_repo), '--output', str(dig_stage_dir),
                '--shuttle', 'ttsky27a', '--flow', 'digital', '--json',
            ])
            self.assertEqual(rc_ds, 0, ds_doc)
            self.assertEqual(ds_doc['state'], 'preview_zip')
            self.assertFalse(ds_doc['can_publish'])
            self.assertTrue((dig_stage_dir / 'preview_sources.zip').is_file())

            # Build official-style digital tt_submission ZIP + 19-check results.xml
            dig_sub_sha = '2' * 40
            dig_top = 'tt_um_demo_digital'
            dig_gds = b'DIG-GDS-BYTES'
            dig_zip_bytes = pack({
                'info.yaml': (dig_repo / 'info.yaml').read_bytes(),
                'LICENSE': (dig_repo / 'LICENSE').read_bytes(),
                'docs/info.md': (dig_repo / 'docs/info.md').read_bytes(),
                'src/project.v': (dig_repo / 'src/project.v').read_bytes(),
                f'tt_submission/{dig_top}.gds': dig_gds,
                f'tt_submission/{dig_top}.oas': b'DIG-OAS-BYTES',
                f'tt_submission/{dig_top}.lef': b'MACRO tt_um_demo_digital\nEND tt_um_demo_digital\n',
                f'tt_submission/{dig_top}.v': (dig_repo / 'src/project.v').read_bytes(),
                'tt_submission/resolved.json': b'{"tiles":"1x1"}',
                f'tt_submission/{dig_top}.spef': b'*SPEF\n',
                'tt_submission/pdk.json': json.dumps({'PDK': 'sky130A'}).encode('utf-8'),
                'tt_submission/commit_id.json': json.dumps({
                    'app': 'tt-gds-action',
                    'repo': 'https://github.com/eleva4890/tt-sky27a-demo-digital',
                    'commit': dig_sub_sha,
                    'workflow_url': 'https://github.com/eleva4890/tt-sky27a-demo-digital/actions/runs/5001',
                }).encode('utf-8'),
            })
            dig_zip_path = base / 'dig_submission.zip'
            dig_zip_path.write_bytes(dig_zip_bytes)
            checks_27a = resolve_precheck_revision('ttsky27a', policy.PREVIEW_TOOLS)['checks']
            self.assertEqual(len(checks_27a), 19)
            dig_xml_path = base / 'dig_results.xml'
            dig_xml_path.write_text(_precheck_xml(checks_27a), encoding='utf-8')
            dig_md_path = base / 'dig_results.md'
            dig_md_path.write_text('# Precheck OK\n', encoding='utf-8')

            rc_dv, dv_doc = _run_cli([
                'tt-chip-verify', '--submission', str(dig_zip_path), '--shuttle', 'ttsky27a', '--flow', 'digital',
                '--repo', 'eleva4890/tt-sky27a-demo-digital', '--design-sha', dig_sha, '--submission-sha', dig_sub_sha,
                '--run-id', '5001', '--artifact-id', '9001', '--artifact-sha256', sha256(dig_zip_bytes).hexdigest(),
                '--tools-sha', policy.PREVIEW_TOOLS, '--precheck-xml', str(dig_xml_path),
                '--precheck-gds-sha256', sha256(dig_gds).hexdigest(),
                '--precheck-md', str(dig_md_path), '--json',
            ])
            self.assertEqual(rc_dv, 0, dv_doc)
            self.assertEqual(dv_doc['state'], 'official_actions_artifact')
            self.assertTrue(dv_doc['official_actions_verified'])
            self.assertFalse(dv_doc['can_tapeout'])
            self.assertFalse(dv_doc['precheck_sufficient_for_tapeout'])
            self.assertIn('tt_submission/resolved.json', dv_doc['archive_layout']['digital_extra_artifacts'])

            # 2. Analog 3.3 V custom_gds E2E (ttsky26e, 18 checks + shuttle_recorded commit_id.json)
            rc_ai, ai_doc = _run_cli([
                'tt-chip-import', '--source', str(ana_repo), '--shuttle', 'ttsky26e', '--flow', 'custom_gds',
                '--def-binding', str(def_binding_path), '--json',
            ])
            self.assertEqual(rc_ai, 0, ai_doc)
            self.assertTrue(ai_doc['ok'])
            self.assertEqual(ai_doc['interface_check']['analog_pins'], {
                'declared': 4, 'wired_indices': [0, 1, 2, 3], 'wired_count': 4, 'reserved': 4, 'max_usable': 6,
            })

            ana_stage_dir = base / 'ana-stage'
            rc_as, as_doc = _run_cli([
                'tt-chip-stage', '--source', str(ana_repo), '--output', str(ana_stage_dir),
                '--shuttle', 'ttsky26e', '--flow', 'custom_gds', '--def-binding', str(def_binding_path), '--json',
            ])
            self.assertEqual(rc_as, 0, as_doc)
            self.assertIn('uses_vapwr: true', (ana_stage_dir / 'info.canonical.yaml').read_text(encoding='utf-8'))

            ana_sub_sha = '1a6ce07d11fdc8749b88b75985eef0fd3fcd7687'
            ana_top = 'tt_um_eleva_ccro_adc'
            ana_gds = (ana_repo / f'gds/{ana_top}.gds').read_bytes()
            ana_zip_bytes = pack({
                'info.yaml': (ana_repo / 'info.yaml').read_bytes(),
                'LICENSE': (ana_repo / 'LICENSE').read_bytes(),
                'docs/info.md': (ana_repo / 'docs/info.md').read_bytes(),
                f'tt_submission/{ana_top}.gds': ana_gds,
                f'tt_submission/{ana_top}.oas': b'ANA-OAS',
                f'tt_submission/{ana_top}.lef': (ana_repo / f'lef/{ana_top}.lef').read_bytes(),
                f'tt_submission/{ana_top}.v': (ana_repo / 'src/project.v').read_bytes(),
                'tt_submission/pdk.json': json.dumps({'PDK': 'sky130A'}).encode('utf-8'),
                'tt_submission/commit_id.json': json.dumps({
                    'app': 'custom_gds action',
                    'repo': 'https://github.com/eleva4890/tt-sky26e-ccro-adc',
                    'commit': ana_sub_sha,
                    'workflow_url': 'https://github.com/eleva4890/tt-sky26e-ccro-adc/actions/runs/45494197290',
                }).encode('utf-8'),
            })
            ana_zip_path = base / 'ana_submission.zip'
            ana_zip_path.write_bytes(ana_zip_bytes)
            checks_26e = resolve_precheck_revision('ttsky26e', policy.TOOLS)['checks']
            self.assertEqual(len(checks_26e), 18)
            ana_xml_path = base / 'ana_results.xml'
            ana_xml_path.write_text(_precheck_xml(checks_26e), encoding='utf-8')
            shuttle_rec_path = base / 'shuttle_commit_id.json'
            shuttle_rec_path.write_text(json.dumps({
                'app': 'custom_gds action',
                'repo': 'https://github.com/eleva4890/tt-sky26e-ccro-adc',
                'commit': ana_sub_sha,
                'workflow_url': 'https://github.com/eleva4890/tt-sky26e-ccro-adc/actions/runs/45494197290',
                'project_id': 6627,
            }), encoding='utf-8')

            rc_av, av_doc = _run_cli([
                'tt-chip-verify', '--submission', str(ana_zip_path), '--shuttle', 'ttsky26e', '--flow', 'custom_gds',
                '--repo', 'eleva4890/tt-sky26e-ccro-adc', '--design-sha', ana_sha, '--submission-sha', ana_sub_sha,
                '--run-id', '45494197290', '--artifact-id', '9002', '--artifact-sha256', sha256(ana_zip_bytes).hexdigest(),
                '--tools-sha', policy.TOOLS, '--def-sha256', def_sha,
                '--precheck-xml', str(ana_xml_path), '--precheck-gds-sha256', sha256(ana_gds).hexdigest(),
                '--shuttle-record', str(shuttle_rec_path),
                '--project-id', '6627', '--shuttle-commit-sha', '1816fd0156413e1be7092f6015c6816a485aa2a0', '--json',
            ])
            self.assertEqual(rc_av, 0, av_doc)
            self.assertEqual(av_doc['state'], 'shuttle_recorded')
            self.assertEqual(av_doc['shuttle_record']['project_id'], 6627)
            self.assertFalse(av_doc['can_tapeout'])

            # 3. Unsupported shuttle / PDK fails closed (SKY rules never reused for IHP/GF)
            for unsup in ('ttihp26a', 'ttgf26g'):
                with self.assertRaises(ValueError) as ctx:
                    get_shuttle_profile(unsup)
                self.assertIn('SKY rules are never reused', str(ctx.exception))

            # 4. Negative controls (Section 3 bullet 4)
            # 4a. Cross-shuttle reuse: 27a tools_sha rejected under ttsky26e; 26e tools_sha rejected under ttsky27a
            with self.assertRaises(ValueError) as ctx_26:
                validate_precheck_xml(_precheck_xml(checks_27a), shuttle='ttsky26e', tools_sha=policy.PREVIEW_TOOLS)
            self.assertIn('shuttle_profile_mismatch', str(ctx_26.exception))
            with self.assertRaises(ValueError) as ctx_27:
                validate_precheck_xml(_precheck_xml(checks_26e), shuttle='ttsky27a', tools_sha=policy.TOOLS)
            self.assertIn('shuttle_profile_mismatch', str(ctx_27.exception))
            # 4b. Unknown support-tools revision fails closed
            with self.assertRaises(ValueError) as ctx_unk:
                validate_precheck_xml(_precheck_xml(checks_27a), shuttle='ttsky27a', tools_sha='18d837117bb87eb958fb0bd8702b498aed1652f7')
            self.assertIn('unknown precheck revision', str(ctx_unk.exception))
            # 4c. 19 checks passed to 26e tools_sha rejected; missing/failed/skipped/stale GDS SHA rejected
            bad_19_on_26 = validate_precheck_xml(_precheck_xml(checks_27a), shuttle='ttsky26e', tools_sha=policy.TOOLS)
            self.assertFalse(bad_19_on_26['ok'])
            self.assertIn('Special CL check', bad_19_on_26['unexpected'])
            bad_missing = validate_precheck_xml(_precheck_xml(checks_26e[:-1]), shuttle='ttsky26e', tools_sha=policy.TOOLS)
            self.assertFalse(bad_missing['ok'])
            self.assertIn('missing_precheck_items', [e['code'] for e in bad_missing['errors']])
            bad_fail = validate_precheck_xml(_precheck_xml(checks_26e, fail='Magic DRC'), shuttle='ttsky26e', tools_sha=policy.TOOLS)
            self.assertIn('precheck_failure', [e['code'] for e in bad_fail['errors']])
            bad_skip = validate_precheck_xml(_precheck_xml(checks_26e, skip='Pin check'), shuttle='ttsky26e', tools_sha=policy.TOOLS)
            self.assertIn('precheck_skipped', [e['code'] for e in bad_skip['errors']])
            bad_gds = validate_precheck_xml(
                _precheck_xml(checks_26e), shuttle='ttsky26e', tools_sha=policy.TOOLS,
                input_gds_sha256='1' * 64, expected_gds_sha256='f' * 64,
            )
            self.assertIn('precheck_gds_sha_mismatch', [e['code'] for e in bad_gds['errors']])

            # 4d. Conflicting power keys (uses_vapwr vs legacy uses_3v3) rejected
            conflict_info = yaml.safe_load((ana_repo / 'info.yaml').read_text(encoding='utf-8'))
            conflict_info['project']['uses_3v3'] = False
            conf_res = validate_tt_info_yaml(conflict_info, shuttle='ttsky26e', flow='custom_gds')
            self.assertIn('conflicting_power_keys', [e['code'] for e in conf_res['errors']])

            # 4e. Top mismatch, ua pin count exceeded, non-contiguous ua, unexpected VAPWR rejected
            bad_ana = validate_analog_interface(
                shuttle='ttsky26e',
                expected_top=ana_top,
                uses_vapwr=False,
                declared_analog_pins=2,
                verilog_stub=_analog_verilog('tt_um_wrong_name', uses_vapwr=True),
                lef_text=_analog_lef(ana_top, uses_vapwr=True, ua_indices=[0, 2]),
                gds_top_cell='tt_um_other_gds',
            )
            bad_codes = {e['code'] for e in bad_ana['errors']}
            self.assertTrue({'verilog_top_mismatch', 'gds_top_mismatch', 'unexpected_vapwr_pin', 'ua_pin_exceeds_declared', 'non_contiguous_ua_pins'} <= bad_codes)

            # 4f. Wrong run ID & PR merge SHA substituted for design_sha rejected via CLI
            rc_wrong_run, _ = _run_cli([
                'tt-chip-verify', '--submission', str(ana_zip_path), '--shuttle', 'ttsky26e', '--flow', 'custom_gds',
                '--repo', 'eleva4890/tt-sky26e-ccro-adc', '--design-sha', ana_sha, '--submission-sha', ana_sub_sha,
                '--run-id', '999999', '--json',
            ])
            self.assertEqual(rc_wrong_run, 2)
            rc_merge_sub, _ = _run_cli([
                'tt-chip-verify', '--submission', str(ana_zip_path), '--shuttle', 'ttsky26e', '--flow', 'custom_gds',
                '--repo', 'eleva4890/tt-sky26e-ccro-adc', '--design-sha', ana_sha, '--submission-sha', ana_sub_sha,
                '--run-id', '45494197290', '--pr-merge-sha', ana_sha, '--json',
            ])
            self.assertEqual(rc_merge_sub, 2)

            # 5. Source repositories were never modified or renamed during offline flows
            self.assertEqual(_git(dig_repo, 'status', '--porcelain'), '')
            self.assertEqual(_git(ana_repo, 'status', '--porcelain'), '')


if __name__ == '__main__':
    unittest.main()
