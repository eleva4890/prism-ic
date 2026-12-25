"""Thread-safe atomic live progress writer (`prism.chip-progress/v1`) for PRISM dashboard.

Strictly read-only/display telemetry: every emitted file sets `can_promote=False` and
`can_tapeout=False`, is validated by `dashboard_view.project`, and is written atomically
via same-directory temp file + `os.replace` so 1 s polling never sees torn JSON.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Any

from .dashboard_view import INVALID, project
from .documents import load_json
from .git_snapshot import require_external

PROGRESS_SCHEMA = 'prism.chip-progress/v1'
_UNAPPROVED_HG1 = frozenset({
    'ready_for_review', 'ready_for_checkpoint', 'awaiting_human_signature',
    'approved_pending_merge', 'rejected', 'blocked', 'vetoed', 'EXPLORATION_BLOCKED',
})
_CONTEXT_KEYS = ('undine_ui', 'xschem', 'schematic', 'signing', 'dossiers')


def _now_label() -> str:
    return datetime.now(timezone.utc).strftime('%H:%M:%S UTC')


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    fd_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode='wb',
            dir=target.parent,
            prefix='.prism-progress-',
            suffix='.tmp',
            delete=False,
        ) as handle:
            fd_path = Path(handle.name)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(fd_path, 0o600)
        os.replace(fd_path, target)
        fd_path = None
    finally:
        if fd_path is not None:
            try:
                fd_path.unlink()
            except OSError:
                pass


def write_progress_atomic(
    out_path: Path | str,
    payload: dict[str, Any],
    *,
    chip_root: Path | str | None = None,
) -> dict[str, Any]:
    """Validate against `dashboard_view.project` and atomically persist a progress snapshot."""
    target = Path(out_path)
    if chip_root is not None:
        require_external(Path(chip_root), target)
    safe_doc = {
        **payload,
        'schema': PROGRESS_SCHEMA,
        'domain': 'undine',
        'can_promote': False,
        'can_tapeout': False,
    }
    # Fail closed if any caller attempts an invalid phase combination or malformed metric.
    project('undine', safe_doc)
    _atomic_write_json(target, safe_doc)
    return safe_doc


def _load_same_epoch_context(target: Path, project_name: str, epoch: int | None) -> dict[str, Any]:
    if not target.is_file():
        return {}
    try:
        prev = load_json(target)
    except INVALID:
        return {}
    if not isinstance(prev, dict) or prev.get('schema') != PROGRESS_SCHEMA:
        return {}
    if prev.get('project') != project_name:
        return {}
    if epoch is not None and prev.get('epoch') is not None and prev.get('epoch') != epoch:
        # Epoch rollover (ECO): keep only visual/UI context, drop stale epoch-bound dossiers/signing.
        return {k: prev[k] for k in ('undine_ui', 'xschem', 'schematic') if k in prev}
    return {k: prev[k] for k in _CONTEXT_KEYS if k in prev}


def _safe_budget_charts(budget_doc: dict[str, Any] | None, b_node: dict[str, Any] | None) -> tuple[str, list[dict[str, Any]]]:
    if isinstance(b_node, dict) and isinstance(b_node.get('forecast'), dict):
        rows: list[dict[str, Any]] = []
        raw_alloc = b_node.get('allocated')
        allocated = raw_alloc if isinstance(raw_alloc, dict) else {}
        for metric, f_row in sorted(b_node['forecast'].items()):
            if not (isinstance(f_row, dict) and type(f_row.get('used_ceil')) is int and f_row['used_ceil'] >= 0):
                continue
            rem = f_row.get('remaining_floor', 0)
            cap_val: int | None = None
            if type(rem) is int and rem >= 0:
                cap_val = f_row['used_ceil'] + rem
            else:
                a_row = allocated.get(metric)
                if (isinstance(a_row, dict) and type(a_row.get('used_ceil')) is int
                        and type(a_row.get('remaining_floor')) is int and a_row['remaining_floor'] >= 0):
                    cap_val = a_row['used_ceil'] + a_row['remaining_floor']
            rows.append({'metric': str(metric)[:40], 'value': f_row['used_ceil'], 'limit': cap_val})
        if rows:
            return 'forecast', [{'label': 'Chip Budget', 'rows': rows}]
    if isinstance(budget_doc, dict) and isinstance(budget_doc.get('total'), dict):
        raw_est = budget_doc.get('estimates')
        est = raw_est if isinstance(raw_est, dict) else {}
        rows = []
        for metric, total_val in sorted(budget_doc['total'].items()):
            if type(total_val) is not int or total_val < 0:
                continue
            used = 0
            has_est = False
            for w_est in est.values():
                if isinstance(w_est, dict) and type(w_est.get(metric)) is int and w_est[metric] >= 0:
                    used += w_est[metric]
                    has_est = True
            rows.append({'metric': str(metric)[:40], 'value': used if has_est else None, 'limit': total_val})
        if rows:
            return 'allocation', [{'label': 'Budget Envelope', 'rows': rows}]
    return 'reference', []


def _extract_project_name(root_path: Path, contract_doc: dict[str, Any] | None = None) -> str:
    if isinstance(contract_doc, dict):
        for key in ('chip_name', 'project'):
            val = contract_doc.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:120]
    return (root_path.name or 'prism-chip')[:120]


class ProgressEmitter:
    """Thread-safe incremental progress publisher bound to a single external JSON file."""

    def __init__(
        self,
        out_path: Path | str,
        *,
        chip_root: Path | str,
        project_name: str,
        profile: str,
        commit_sha: str,
        work_nodes: list[str],
        work_waves: list[list[str]] | None = None,
        critical_path_works: list[str] | None = None,
        epoch: int | None = None,
        integration_label: str = 'I_top · 統合',
        dag_label: str = '',
        freeze_verified: bool = False,
        budget_doc: dict[str, Any] | None = None,
    ) -> None:
        self.out_path = Path(out_path)
        self.chip_root = Path(chip_root)
        require_external(self.chip_root, self.out_path)
        self.project_name = project_name[:120]
        self.profile = profile[:80]
        self.commit_sha = commit_sha
        self.work_nodes = list(work_nodes)
        self.work_waves = [list(wv) for wv in work_waves] if work_waves else [list(work_nodes)]
        self.critical_path_works = list(critical_path_works or [])
        self.epoch = epoch
        self.integration_label = integration_label[:80]
        self.dag_label = dag_label[:160]
        self.freeze_verified = bool(freeze_verified)
        self.budget_doc = budget_doc
        self._lock = Lock()
        self._context = _load_same_epoch_context(self.out_path, self.project_name, epoch)
        self._trajectory: list[dict[str, Any]] = []
        self._active_workers: dict[str, dict[str, Any]] = {}
        self._work_state: dict[str, str] = {w: 'Unverified' for w in self.work_nodes}
        self._states: dict[str, str] = {
            'skeleton': 'Pending',
            'hg1': 'frozen' if self.freeze_verified else 'observed',
            'freeze': 'frozen' if self.freeze_verified else 'unfrozen',
            'work': f'0 / {len(self.work_nodes)} ' + ('Valid' if self.freeze_verified else 'DryRun'),
            'budget': 'Pending',
            'physical': 'Unverified',
        }
        self._pre_hg1: dict[str, Any] | None = None
        self._frontier_trace: list[dict[str, Any]] = []
        self._basis, self._charts = _safe_budget_charts(budget_doc, None)

    def _safe_work_status(self, raw_status: str) -> str:
        if self.freeze_verified:
            return raw_status[:40]
        # Never claim Pass/Valid in the monitor while HG1 Freeze is unverified.
        if raw_status in ('Pass', 'Valid', 'measured', 'receipt_matched', 'external_matched'):
            return 'DryRunPass'
        return raw_status[:40]

    def _safe_budget_status(self, raw_status: str) -> str:
        if not self.freeze_verified and raw_status in ('Pass', 'Valid'):
            return 'Pending'
        return raw_status[:40]

    def _record_step(
        self,
        *,
        role: str,
        action: str,
        outcome: str,
        summary: str,
        start_s: int | None = None,
        duration_s: int = 1,
        node: str = 'skeleton',
        model: str = 'prism.runtime/v1',
    ) -> None:
        item: dict[str, Any] = {
            'ts': _now_label(),
            'role': role[:24],
            'model': model[:64],
            'action': action[:80],
            'outcome': outcome[:24],
            'summary': summary[:240],
            'duration_s': max(1, int(duration_s)),
            'node': node[:40],
        }
        if start_s is not None:
            item['start_s'] = max(0, int(start_s))
        self._trajectory.append(item)
        if len(self._trajectory) > 24:
            self._trajectory = self._trajectory[-24:]

    def _flush_locked(self) -> None:
        doc: dict[str, Any] = {
            **self._context,
            'project': self.project_name,
            'profile': self.profile,
            'commit_sha': self.commit_sha,
            'work_nodes': self.work_nodes,
            'work_waves': self.work_waves,
            'integration_label': self.integration_label,
            'states': dict(self._states),
            'work': dict(self._work_state),
            'basis': self._basis,
            'charts': self._charts,
            'workers': list(self._active_workers.values())[-16:],
        }
        if self.epoch is not None:
            doc['epoch'] = self.epoch
        if self.critical_path_works:
            doc['critical_path_works'] = self.critical_path_works
        if self.dag_label:
            doc['dag_label'] = self.dag_label
        if self._trajectory:
            doc['trajectory'] = list(self._trajectory)
        if self._frontier_trace:
            doc['frontier_trace'] = list(self._frontier_trace[-24:])
        if self._pre_hg1 is not None:
            doc['pre_hg1_summary'] = dict(self._pre_hg1)
        write_progress_atomic(self.out_path, doc, chip_root=self.chip_root)

    def start_dag(self, *, initial_dag: dict[str, Any] | None = None, label_suffix: str = '') -> None:
        with self._lock:
            if label_suffix:
                waves_txt = ' → '.join('[' + ', '.join(wv) + ']' for wv in self.work_waves)
                ep = f'Epoch {self.epoch} ' if self.epoch is not None else ''
                self.dag_label = f'{ep}{self.project_name} DAG · G1 → {waves_txt} → {label_suffix}'[:160]
            if isinstance(initial_dag, dict):
                nodes = initial_dag.get('nodes') or {}
                g1 = nodes.get('G1_walking_skeleton') or {}
                self._states['skeleton'] = self._safe_work_status(str(g1.get('status') or 'Pending'))
                for wid in self.work_nodes:
                    raw = str((nodes.get(wid) or {}).get('status') or 'Unverified')
                    self._work_state[wid] = self._safe_work_status(raw)
                b_node = nodes.get('A_budget_check') or {}
                self._basis, self._charts = _safe_budget_charts(self.budget_doc, b_node)
            self._record_step(
                role='Frontier',
                action='DAG Execution Started',
                outcome='RUNNING',
                summary=f'{len(self.work_nodes)} Works scheduled across {len(self.work_waves)} waves (freeze={self.freeze_verified})',
                start_s=0,
                duration_s=1,
                node='freeze' if self.freeze_verified else 'skeleton',
            )
            self._flush_locked()

    def mark_work_running(self, wid: str, *, elapsed_ms: int) -> None:
        with self._lock:
            self._work_state[wid] = 'Running'
            self._active_workers[wid] = {'id': wid[:16], 'role': 'oracle', 'state': 'running', 'node': f'work:{wid}'}
            self._states['work'] = f'実行中 {sum(1 for w in self._active_workers.values() if w["state"] == "running")} / {len(self.work_nodes)}'
            self._record_step(
                role='Frontier',
                action=f'{wid} dispatched',
                outcome='RUNNING',
                summary=f'Executing {wid} in isolated read-only /tmp sandbox',
                start_s=elapsed_ms // 1000,
                duration_s=1,
                node=f'work:{wid}',
                model='prism.frontier/v1',
            )
            self._flush_locked()

    def mark_work_resolution(
        self,
        wid: str,
        *,
        resolution: str,
        admitted_ms: int,
        completed_ms: int,
        on_critical_path: bool = False,
        quarantined_by: list[str] | None = None,
        reasons: list[str] | None = None,
    ) -> None:
        with self._lock:
            dur_ms = max(0, completed_ms - admitted_ms)
            self._frontier_trace.append({
                'work': wid,
                'resolution': resolution,
                'admitted_ms': admitted_ms,
                'completed_ms': completed_ms,
                'duration_ms': dur_ms,
                'on_critical_path': on_critical_path,
                'quarantined_by': list(quarantined_by or [])[:8],
            })
            if resolution == 'early_cutoff':
                self._work_state[wid] = self._safe_work_status('Valid')
                self._active_workers[wid] = {'id': wid[:16], 'role': 'cutoff', 'state': 'completed', 'node': f'work:{wid}'}
                outcome = '0ms CUTOFF'
                summary = f'{wid}: Merkle Early Cutoff reuse (0 ms)'
            elif resolution == 'quarantined':
                self._work_state[wid] = 'Quarantined'
                self._active_workers[wid] = {'id': wid[:16], 'role': 'quarantine', 'state': 'blocked', 'node': f'work:{wid}'}
                outcome = 'QUARANTINED'
                roots = ', '.join(quarantined_by or ['upstream'])
                summary = f'{wid}: Quarantined due to failed upstream ({roots})'
            elif resolution == 'executed_pass':
                self._work_state[wid] = self._safe_work_status('Valid')
                self._active_workers[wid] = {'id': wid[:16], 'role': 'oracle', 'state': 'completed', 'node': f'work:{wid}'}
                outcome = 'PASS' if self.freeze_verified else 'DRYRUN PASS'
                summary = f'{wid}: Oracle passed in {dur_ms} ms'
            else:
                self._work_state[wid] = 'Fail'
                self._active_workers[wid] = {'id': wid[:16], 'role': 'oracle', 'state': 'failed', 'node': f'work:{wid}'}
                outcome = 'FAIL'
                detail = ', '.join((reasons or ['check_failed'])[:3])
                summary = f'{wid}: Oracle failed in {dur_ms} ms ({detail})'
            done_ok = sum(1 for v in self._work_state.values() if v in ('Valid', 'DryRunPass'))
            suffix = 'Valid' if self.freeze_verified else 'DryRun'
            self._states['work'] = f'{done_ok} / {len(self.work_nodes)} {suffix}'
            self._record_step(
                role='EarlyCutoff' if resolution == 'early_cutoff' else ('Quarantine' if resolution == 'quarantined' else 'Frontier'),
                action=f'{wid}{" ★CP" if on_critical_path else ""}',
                outcome=outcome,
                summary=summary,
                start_s=admitted_ms // 1000,
                duration_s=max(1, (dur_ms + 999) // 1000),
                node=f'work:{wid}',
                model='prism.frontier/v1',
            )
            self._flush_locked()

    def finish_dag(self, *, final_dag: dict[str, Any], meso_count: int = 0) -> None:
        with self._lock:
            nodes = final_dag.get('nodes') or {}
            b_node = nodes.get('A_budget_check') or {}
            b_raw = str(b_node.get('verdict') or b_node.get('status') or 'Pending')
            self._states['budget'] = self._safe_budget_status(b_raw)
            integ_ids = [nid for nid, info in nodes.items() if nid != 'G1_walking_skeleton' and isinstance(info, dict) and info.get('kind') == 'Integration']
            if integ_ids:
                raw_phys = str((nodes.get(integ_ids[0]) or {}).get('status') or 'Unverified')
                self._states['physical'] = self._safe_work_status(raw_phys)
            for wid in self.work_nodes:
                raw_w = str((nodes.get(wid) or {}).get('status') or self._work_state.get(wid, 'Unverified'))
                self._work_state[wid] = self._safe_work_status(raw_w)
            done_ok = sum(1 for v in self._work_state.values() if v in ('Valid', 'DryRunPass'))
            self._states['work'] = f'{done_ok} / {len(self.work_nodes)} ' + ('Valid' if self.freeze_verified else 'DryRun')
            self._basis, self._charts = _safe_budget_charts(self.budget_doc, b_node)
            failed_cnt = sum(1 for v in self._work_state.values() if v == 'Fail')
            self._record_step(
                role='Budget',
                action='A_budget_check & DAG settled',
                outcome='FAIL' if failed_cnt else ('PASS' if self.freeze_verified else 'DRYRUN OK'),
                summary=f'{done_ok}/{len(self.work_nodes)} passed, failed={failed_cnt}, meso_proposals={meso_count}',
                duration_s=1,
                node='budget',
                model='prism.chip-dag/v1',
            )
            self._flush_locked()

    def update_pre_hg1_stage(
        self,
        *,
        stage_action: str,
        outcome: str,
        summary: str,
        skeleton_status: str | None = None,
        hg1_state: str | None = None,
        pre_hg1_summary: dict[str, Any] | None = None,
        elapsed_s: int = 0,
    ) -> None:
        with self._lock:
            if skeleton_status is not None:
                self._states['skeleton'] = skeleton_status[:40]
            if hg1_state is not None:
                if self._states.get('freeze') == 'frozen' and hg1_state in _UNAPPROVED_HG1:
                    self._states['freeze'] = 'unfrozen'
                self._states['hg1'] = hg1_state[:40]
            if pre_hg1_summary is not None:
                self._pre_hg1 = dict(pre_hg1_summary)
            self._record_step(
                role='Pre-HG1',
                action=stage_action,
                outcome=outcome,
                summary=summary,
                start_s=elapsed_s,
                duration_s=1,
                node='hg1' if hg1_state else 'skeleton',
                model='prism.pre-hg1/v1',
            )
            self._flush_locked()


def emit_hg1_dossier_progress(
    out_path: Path | str,
    *,
    chip_root: Path | str,
    manifest: dict[str, Any],
    ssot: dict[str, Any],
    review_md: str,
    work_nodes: list[str],
    work_waves: list[list[str]],
    critical_path_works: list[str] | None = None,
    budget_doc: dict[str, Any] | None = None,
    integration_label: str = 'I_top · 統合',
) -> dict[str, Any]:
    """Atomically publish HG1 PDR dossier review state to the live dashboard."""
    target = Path(out_path)
    root = Path(chip_root)
    ctx = _load_same_epoch_context(target, manifest['project'], manifest.get('epoch'))
    dossiers = dict(ctx.get('dossiers') or {})
    dossiers['hg1'] = review_md[:48000]
    ctx['dossiers'] = dossiers
    basis, charts = _safe_budget_charts(budget_doc, None)
    pms = ssot.get('pre_mortem') or []
    pm_bound = sum(1 for p in pms if isinstance(p, dict) and p.get('mitigation_ref'))
    res_pct = max(0, int(ssot.get('min_axis_reserve_permille', 0)) // 10)
    eff_works = work_nodes or ['W_core']
    waves_txt = ' → '.join('[' + ', '.join(wv) + ']' for wv in (work_waves or [eff_works]))
    feas_ev = ((ssot.get('evidence_graph') or {}).get('nodes') or [])
    feas_ok = any(n.get('kind') == 'Verification' and n.get('status') == 'Verified' for n in feas_ev) or bool(ssot.get('freeze_allowed'))
    doc: dict[str, Any] = {
        **ctx,
        'project': manifest['project'],
        'epoch': manifest.get('epoch'),
        'profile': 'prism.chip-dag-status/v1',
        'commit_sha': manifest['commit_sha'],
        'work_nodes': eff_works,
        'work_waves': work_waves or [eff_works],
        'critical_path_works': list(critical_path_works or []),
        'integration_label': integration_label[:80],
        'dag_label': f'Epoch {manifest.get("epoch", 1)} {manifest["project"]} DAG · G1 → {waves_txt} → {integration_label}'[:160],
        'states': {
            'skeleton': 'Valid' if ssot.get('freeze_allowed') else 'Unverified',
            'hg1': str(manifest['overall_status'])[:40],
            'freeze': 'unfrozen',
            'work': f'0 / {len(eff_works)} Pending',
            'budget': 'Pending',
            'physical': 'Unverified',
        },
        'work': {w: 'Unverified' for w in eff_works},
        'basis': basis,
        'charts': charts,
        'pre_hg1_summary': {
            'interview_clarity_pct': int(ssot.get('interview_clarity_permille', 0)) // 10,
            'feasibility_verdict': 'FEASIBLE' if feas_ok else 'INFEASIBLE',
            'ralplan_status': 'CONSENSUS_APPROVED' if ssot.get('freeze_allowed') else 'NEEDS_WORK',
            'ralplan_iteration': int(ssot.get('ralplan_iterations', manifest.get('ralplan_iterations', 0))),
            'ralplan_max_iterations': 5,
            'skeleton_status': 'PASS' if ssot.get('freeze_allowed') else 'PENDING',
            'options_compared': len(ssot.get('alternatives') or []),
            'pre_mortem_bound': pm_bound,
            'pre_mortem_total': len(pms),
            'min_reserve_pct': res_pct,
            'freeze_allowed': bool(ssot.get('freeze_allowed')),
        },
        'trajectory': [{
            'ts': _now_label(),
            'role': 'HG1',
            'model': str(manifest.get('reviewer_model') or 'prism.pre-hg1/v1')[:64],
            'action': f'HG1 PDR Dossier (Epoch {manifest.get("epoch", 1)})',
            'outcome': str(manifest['overall_status'])[:24],
            'summary': f'freeze_allowed={bool(ssot.get("freeze_allowed"))}, blockers={len(ssot.get("hard_blockers") or [])}, pending={len(ssot.get("pending_checks") or [])}',
            'start_s': 0,
            'duration_s': 1,
            'node': 'hg1',
        }],
    }
    return write_progress_atomic(target, doc, chip_root=root)


def emit_hg2_dossier_progress(
    out_path: Path | str,
    *,
    manifest: dict[str, Any],
    ssot: dict[str, Any],
    audit_md: str,
    review_md: str,
    trials: list[dict[str, Any]] | None = None,
    chip_root: Path | str | None = None,
) -> dict[str, Any]:
    """Atomically publish HG2 TRR dossier state and fresh Spec/Evidence/Regret metrics."""
    target = Path(out_path)
    epoch_num = (manifest.get('parent_hg1') or {}).get('epoch')
    ctx = _load_same_epoch_context(target, manifest['project'], epoch_num if isinstance(epoch_num, int) else None)
    dossiers = dict(ctx.get('dossiers') or {})
    dossiers['reviewer_audit'] = audit_md[:48000]
    dossiers['hg2'] = review_md[:48000]
    ctx['dossiers'] = dossiers

    # Extract real work node IDs and states directly from Layer-0 manifest nodes.
    layer0 = manifest.get('layer0_ci') or {}
    layer1 = manifest.get('layer1_reviewer') or {}
    raw_nodes = layer0.get('nodes') or []
    work_ids = [str(n['id']) for n in raw_nodes if isinstance(n, dict) and isinstance(n.get('id'), str) and n['id'].startswith('W_')]
    if not work_ids:
        work_ids = ['W_top']
    work_map = {
        str(n['id']): ('Valid' if n.get('can_tapeout') is True else 'Fail')
        for n in raw_nodes
        if isinstance(n, dict) and n.get('id') in work_ids
    }
    valid_cnt = sum(1 for v in work_map.values() if v == 'Valid')
    wt_ref = str(manifest.get('worktree_ref') or '')
    sha_cand = wt_ref.rsplit('@', 1)[-1] if '@' in wt_ref else ''
    commit = sha_cand if len(sha_cand) == 40 and all(c in '0123456789abcdef' for c in sha_cand) else '0' * 40
    # Respect dashboard_view freeze invariant: HG2 dossier only exists post-HG1 freeze.
    hg1_ok = layer0.get('hg1_freeze_intact') is True
    all_pass = bool(ssot.get('tapeout_allowed')) and hg1_ok

    scorecard = ssot.get('derived_scorecard') or []
    near_cliffs: list[dict[str, Any]] = []
    spec_margins: list[dict[str, Any]] = []
    for row in scorecard:
        if not isinstance(row, dict):
            continue
        passed = row.get('passed') is True
        tone = 'pass' if passed else 'fail'
        if len(near_cliffs) < 3:
            near_cliffs.append({
                'name': str(row.get('metric') or row.get('contract_id') or '')[:60],
                'measured': str(row.get('worst_measured') or '')[:32],
                'limit': str(row.get('must_limit') or '')[:32],
                'margin': str(row.get('margin_text') or row.get('margin') or '')[:32],
                'corner': str(row.get('worst_corner') or '')[:40],
                'tone': tone,
            })
        meas_val = _parse_first_number(str(row.get('worst_measured') or ''))
        lim_str = str(row.get('must_limit') or '')
        lim_val = _parse_first_number(lim_str)
        if meas_val is not None and lim_val is not None:
            spec_margins.append({
                'name': str(row.get('metric') or row.get('contract_id') or '')[:60],
                'unit': _extract_unit(lim_str),
                'measured': meas_val,
                'limit': lim_val,
                'direction': 'min' if '>=' in lim_str else 'max',
                'corner': str(row.get('worst_corner') or '')[:32],
                'status': 'PASS' if passed else 'FAIL',
            })

    eg = ssot.get('evidence_graph') or {}
    eg_nodes = eg.get('nodes') or []
    lp = ssot.get('loop_posterior') or {}
    reg_act = ((lp.get('regret') or {}).get('actions') or {})
    trial_rows = []
    for tr in (trials or [])[-8:]:
        if not isinstance(tr, dict):
            continue
        trial_rows.append({
            'trial_id': str(tr.get('trial_id') or 'trial')[:40],
            'work': str(tr.get('work') or 'Top')[:40],
            'result': 'Pass' if tr.get('result') == 'Pass' else 'Fail',
            'dut_short': str(tr.get('dut_sha256') or '')[:12],
            'summary': str(tr.get('summary') or '')[:140],
            'resolution': str(tr.get('resolution') or '')[:140],
            'is_current': tr.get('is_current') is True,
        })

    doc: dict[str, Any] = {
        **ctx,
        'project': manifest['project'],
        'epoch': epoch_num if isinstance(epoch_num, int) else 1,
        'profile': 'prism.chip-dag-status/v1',
        'commit_sha': commit,
        'work_nodes': work_ids,
        'work_waves': [work_ids],
        'integration_label': 'I_top · HG2 Signoff',
        'dag_label': f'Epoch {epoch_num or 1} {manifest["project"]} · HG2 {manifest["escalation_state"]}'[:160],
        'states': {
            'skeleton': 'Valid' if hg1_ok else 'Unverified',
            'hg1': 'frozen' if hg1_ok else 'unfrozen',
            'freeze': 'frozen' if hg1_ok else 'unfrozen',
            'work': f'{valid_cnt} / {len(work_ids)} Valid' if hg1_ok else f'0 / {len(work_ids)} Pending',
            'budget': 'Pass' if (hg1_ok and not ssot.get('hard_blockers')) else 'Fail',
            'physical': 'Valid' if all_pass else 'Fail',
            'hg2': str(manifest['escalation_state'])[:40],
        },
        'work': work_map if hg1_ok else {w: 'Unverified' for w in work_ids},
        'basis': 'measured',
        'charts': [],
        'evidence_summary': {
            'claims_verified': sum(1 for n in eg_nodes if n.get('kind') == 'Claim' and n.get('status') == 'Verified'),
            'claims_total': sum(1 for n in eg_nodes if n.get('kind') == 'Claim'),
            'unverified_assumptions': sum(1 for n in eg_nodes if n.get('kind') == 'Assumption' and n.get('status') != 'Verified'),
            'dut_equivalence_ok': bool(ssot.get('dut_equivalence_ok', True)),
            'hard_blockers': len(ssot.get('hard_blockers') or []),
            'pending_checks': len(ssot.get('pending_checks') or []),
            'near_cliffs': near_cliffs,
            'trials': trial_rows,
            'regret_summary': {
                'recommended_transition': str((lp.get('decision') or {}).get('recommended_transition') or '')[:48],
                'dominant_uncertainty': str((lp.get('uncertainty') or {}).get('dominant_source') or '')[:40],
                'joint_defect_risk_ppm': int((lp.get('uncertainty') or {}).get('joint_defect_risk_ppm') or 0),
                'stop_loss_cents': int((lp.get('regret') or {}).get('stop_loss_cents') or 0),
                'verify_net_cents': int((reg_act.get('verify_pending') or {}).get('net_regret_reduction_cents') or 0),
                'micro_net_cents': int((reg_act.get('micro_continue') or {}).get('net_regret_reduction_cents') or 0),
                'meso_net_cents': int((reg_act.get('meso_transfer') or {}).get('net_regret_reduction_cents') or 0),
                'macro_net_cents': int((reg_act.get('macro_explore_or_eco') or {}).get('net_regret_reduction_cents') or 0),
                'rationale': str((lp.get('decision') or {}).get('rationale') or '')[:200],
            },
        },
        'trajectory': [{
            'ts': _now_label(),
            'role': 'HG2',
            'model': str(layer1.get('model_id') or 'prism.hg2-dossier/v1')[:64],
            'action': f'HG2 Signoff ({manifest.get("candidate_id", "cand")})',
            'outcome': str(manifest['escalation_state'])[:24],
            'summary': f'tapeout_allowed={all_pass}, blockers={len(ssot.get("hard_blockers") or [])}, pending={len(ssot.get("pending_checks") or [])}',
            'start_s': 0,
            'duration_s': 1,
            'node': 'hg2',
        }],
    }
    if spec_margins:
        doc['spec_margins'] = spec_margins
    return write_progress_atomic(target, doc, chip_root=chip_root)


def _parse_first_number(text: str) -> int | None:
    import re
    m = re.search(r'-?\d+(?:\.\d+)?', text)
    if not m:
        return None
    try:
        return int(round(float(m.group(0))))
    except ValueError:
        return None


def _extract_unit(text: str) -> str:
    import re
    m = re.search(r'-?\d+(?:\.\d+)?\s*([A-Za-zµμ%°]+)', text)
    return m.group(1)[:20] if m else ''
