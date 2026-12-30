"""Thread-safe atomic live progress writer (`prism.chip-progress/v1`) for PRISM dashboard.

Strictly read-only/display telemetry: every emitted file sets `can_promote=False` and
`can_tapeout=False`, is validated by `dashboard_view.project`, and is written atomically
via same-directory temp file + `os.replace` so 1 s polling never sees torn JSON.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Any

from .dashboard_documents import publish_documents
from .dashboard_progress import compute_stop_label
from .dashboard_view import INVALID, project
from .documents import load_json
from .git_snapshot import require_external

PROGRESS_SCHEMA = 'prism.chip-progress/v1'
_UNAPPROVED_HG1 = frozenset({
    'ready_for_review', 'ready_for_checkpoint', 'awaiting_human_signature',
    'approved_pending_merge', 'rejected', 'blocked', 'vetoed', 'EXPLORATION_BLOCKED',
})
_CONTEXT_KEYS = (
    'undine_ui', 'xschem', 'schematic', 'signing', 'dossiers', 'dossier_index',
    'interview_meta', 'interview_detail', 'ralplan_iterations', 'role_models',
)


def default_progress_path(chip_root: Path | str) -> Path:
    """Deterministic out-of-chip progress path shared between CLI runs and Pi sessions."""
    root = Path(chip_root).resolve()
    env_state = os.environ.get('PRISM_STATE_DIR', '').strip()
    if env_state and Path(env_state).is_absolute():
        base = Path(env_state)
    else:
        xdg = os.environ.get('XDG_STATE_HOME', '').strip()
        base = (Path(xdg) if xdg and Path(xdg).is_absolute() else (Path.home() / '.local' / 'state')) / 'prism'
    safe_name = re.sub(r'[^a-zA-Z0-9._-]+', '-', root.name or 'chip').strip('-')[:48] or 'chip'
    slug = f'{safe_name}-{sha256(str(root).encode("utf-8")).hexdigest()[:8]}'
    return base / 'chips' / slug / 'progress.json'


def resolve_default_progress_path(chip_root: Path | str) -> Path | None:
    """Return `default_progress_path(chip_root)` only when it is safely external to the chip Git tree."""
    try:
        root = Path(chip_root).resolve(strict=True)
        cand = default_progress_path(root)
        require_external(root, cand)
        return cand
    except (OSError, ValueError):
        return None


def _detect_domain(chip_root: Path | str | None, payload: dict[str, Any], explicit: str | None) -> str:
    if explicit in ('chip', 'undine', 'mock'):
        return explicit
    if payload.get('domain') in ('chip', 'undine', 'mock'):
        return str(payload['domain'])
    if chip_root is not None:
        cfg = Path(chip_root) / 'prism.json'
        if cfg.is_file():
            try:
                doc = load_json(cfg)
                if isinstance(doc, dict) and doc.get('mode') in ('chip', 'undine', 'mock'):
                    return str(doc['mode'])
            except INVALID:
                pass
    return 'chip'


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
    domain: str | None = None,
) -> dict[str, Any]:
    """Validate against `dashboard_view.project` and atomically persist a progress snapshot."""
    target = Path(out_path)
    if chip_root is not None:
        require_external(Path(chip_root), target)
    eff_domain = _detect_domain(chip_root, payload, domain)
    safe_doc = {
        **payload,
        'schema': PROGRESS_SCHEMA,
        'domain': eff_domain,
        'updated_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'can_promote': False,
        'can_tapeout': False,
    }
    # Fail closed if any caller attempts an invalid phase combination or malformed metric.
    project(eff_domain, safe_doc)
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
    totals = (budget_doc.get('total') if isinstance(budget_doc, dict) and isinstance(budget_doc.get('total'), dict) else {}) or {}
    if isinstance(b_node, dict) and isinstance(b_node.get('forecast'), dict):
        rows: list[dict[str, Any]] = []
        raw_alloc = b_node.get('allocated')
        allocated = raw_alloc if isinstance(raw_alloc, dict) else {}
        for metric, f_row in sorted(b_node['forecast'].items()):
            if not (isinstance(f_row, dict) and type(f_row.get('used_ceil')) is int and f_row['used_ceil'] >= 0):
                continue
            rem = f_row.get('remaining_floor')
            cap_val: int | None = None
            if type(rem) is int and (f_row['used_ceil'] + rem) > 0:
                cap_val = f_row['used_ceil'] + rem
            else:
                a_row = allocated.get(metric)
                if isinstance(a_row, dict) and type(a_row.get('used_ceil')) is int and type(a_row.get('remaining_floor')) is int:
                    cand = a_row['used_ceil'] + a_row['remaining_floor']
                    if cand > 0:
                        cap_val = cand
            if cap_val is None and type(totals.get(metric)) is int and totals[metric] > 0:
                cap_val = totals[metric]
            rows.append({'metric': str(metric)[:40], 'value': f_row['used_ceil'], 'limit': cap_val})
        if rows:
            return 'forecast', [{'label': 'Chip Budget', 'rows': rows}]
    if isinstance(budget_doc, dict) and isinstance(budget_doc.get('total'), dict):
        raw_est = budget_doc.get('estimates')
        est = raw_est if isinstance(raw_est, dict) else {}
        raw_allocs = budget_doc.get('allocations')
        allocs = raw_allocs if isinstance(raw_allocs, dict) else {}
        rows = []
        for metric, total_val in sorted(budget_doc['total'].items()):
            if type(total_val) is not int or total_val < 0:
                continue
            used = 0
            has_val = False
            src_map = allocs if allocs else est
            for w_map in src_map.values():
                if isinstance(w_map, dict) and type(w_map.get(metric)) is int and w_map[metric] >= 0:
                    used += w_map[metric]
                    has_val = True
            rows.append({'metric': str(metric)[:40], 'value': used if has_val else None, 'limit': total_val})
        if rows:
            return 'allocation', [{'label': 'Budget Envelope', 'rows': rows}]
    return 'reference', []


def emit_interview_progress(
    out_path: Path | str,
    *,
    chip_root: Path | str,
    report: dict[str, Any],
    commit_sha: str,
    work_nodes: list[str],
    work_waves: list[list[str]] | None = None,
    budget_doc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist `interview-check` results into the chip progress file so clarity % is never lost."""
    target = Path(out_path)
    root = Path(chip_root)
    proj = str(report.get('project') or root.name or 'prism-chip')[:120]
    ep = report.get('epoch') if isinstance(report.get('epoch'), int) else 1
    ctx = _load_same_epoch_context(target, proj, ep)
    clarity_pm = int(report.get('weighted_clarity_permille') or 0)
    raw_sb = report.get('scored_by')
    sb: dict[str, Any] = raw_sb if isinstance(raw_sb, dict) else {}
    sb_str = f'{sb.get("role", "unspecified")}/{sb.get("agent", "unspecified")}'
    interview_meta = {
        'clarity_permille': clarity_pm,
        'interview_skipped': bool(report.get('interview_skipped')),
        'scored_by': sb_str[:80],
        'independent': bool(sb.get('independent')),
        'ready_for_ralplan': bool(report.get('ready_for_ralplan')),
    }
    dims_detail: list[dict[str, Any]] = []
    raw_dim_scores = report.get('dimension_scores')
    if isinstance(raw_dim_scores, dict):
        for dim_key, d in raw_dim_scores.items():
            if isinstance(dim_key, str) and isinstance(d, dict):
                dims_detail.append({
                    'id': dim_key[:40],
                    'label': str(d.get('label') or dim_key)[:48],
                    'clarity_permille': int(
                        d.get('effective_clarity_permille', d.get('clarity_permille', 0)) or 0
                    ),
                    'open_questions': int(
                        d.get('open_question_count', d.get('open_questions_count', 0)) or 0
                    ),
                })
    else:
        for d in (report.get('dimensions') or []):
            if isinstance(d, dict) and isinstance(d.get('dimension'), str):
                dims_detail.append({
                    'id': d['dimension'][:40],
                    'label': str(d.get('label') or d['dimension'])[:48],
                    'clarity_permille': int(d.get('clarity_permille') or 0),
                    'open_questions': int(d.get('open_questions_count') or 0),
                })
    raw_nq_full = report.get('next_question')
    nq_detail = (
        {'dimension': str(raw_nq_full.get('dimension') or '')[:48], 'question': str(raw_nq_full.get('question') or '')[:240]}
        if isinstance(raw_nq_full, dict) and isinstance(raw_nq_full.get('question'), str)
        else None
    )
    missing_ess = [m for m in (report.get('missing_essentials') or []) if isinstance(m, dict)]
    missing_by_field = {str(m.get('field') or ''): m for m in missing_ess}
    essential_defs = [
        ('pdk', '対象 PDK / プロセス'),
        ('tile_boundary', 'タイル・面積境界'),
        ('must_specs', '必須仕様（Hard Spec / must）'),
        ('pvt_conditions', 'PVT コーナー・検証条件'),
        ('interface_tradeoff', 'インターフェース・トレードオフ方針'),
    ]
    essentials_detail = [
        {
            'field': fld,
            'label': lbl,
            'ok': fld not in missing_by_field,
            'detail': (
                str(missing_by_field[fld].get('next_action') or '未設定')[:120]
                if fld in missing_by_field else '確認済'
            ),
        }
        for fld, lbl in essential_defs
    ] if report.get('interview_skipped') else []
    interview_detail = {
        'skipped': bool(report.get('interview_skipped')),
        'ready_for_ralplan': bool(report.get('ready_for_ralplan')),
        'clarity_permille': None if report.get('interview_skipped') else clarity_pm,
        'self_scored_warning': bool(report.get('self_scored_warning')),
        'self_scored_notice': str(report.get('self_scored_notice') or '')[:220],
        'scored_by': {
            'role': str(sb.get('role') or 'unspecified')[:40],
            'agent': str(sb.get('agent') or 'unspecified')[:64],
            'independent': bool(sb.get('independent')),
        },
        'dimensions': dims_detail,
        'next_question': nq_detail,
        'essentials': essentials_detail,
    }
    ctx['interview_meta'] = interview_meta
    ctx['interview_detail'] = interview_detail
    basis, charts = _safe_budget_charts(budget_doc, None)
    blocked: list[dict[str, Any]] = []
    if not report.get('ready_for_ralplan'):
        if report.get('interview_skipped') and missing_ess:
            for m in missing_ess:
                blocked.append({
                    'code': 'INTERVIEW_ESSENTIALS_MISSING',
                    'target': str(m.get('label') or m.get('field') or 'Specification')[:48],
                    'node': 'interview',
                    'actual': '未設定',
                    'threshold': '計画必須項目',
                    'next_action': str(m.get('next_action') or 'governance/ に必須項目を記入してください')[:200],
                    'owner': 'human',
                })
        else:
            raw_nq = report.get('next_question')
            nq = raw_nq if isinstance(raw_nq, dict) else {}
            amb_pm = int(report.get('ambiguity_permille', max(0, 1000 - clarity_pm)))
            max_amb_pm = int(report.get('max_ambiguity_permille', 150))
            blocked.append({
                'code': 'INTERVIEW_INCOMPLETE',
                'target': str(nq.get('dimension') or 'Specification')[:48],
                'node': 'interview',
                'actual': f'曖昧度 {amb_pm // 10}.{amb_pm % 10}%（明確度 {clarity_pm // 10}.{clarity_pm % 10}%）',
                'threshold': f'曖昧度 <= {max_amb_pm // 10}.{max_amb_pm % 10}%',
                'next_action': str(nq.get('question') or 'prism-interview で未確定の仕様項目を明確化して intent_spec.json を更新し、再実行してください')[:200],
                'owner': 'human',
            })
    eff_works = work_nodes or ['W_core']
    doc: dict[str, Any] = {
        **ctx,
        'project': proj,
        'epoch': ep,
        'profile': 'prism.chip-dag-status/v1',
        'commit_sha': commit_sha,
        'work_nodes': eff_works,
        'work_waves': work_waves or [eff_works],
        'states': {
            'interview': 'skipped' if report.get('interview_skipped') else ('Pass' if report.get('ready_for_ralplan') else 'Fail'),
            'ralplan': 'Pending',
            'skeleton': 'Pending',
            'hg1': 'plan_incomplete',
            'freeze': 'unfrozen',
            'work': f'0 / {len(eff_works)} Pending',
            'budget': 'Pending',
            'physical': 'Unverified',
        },
        'work': {w: 'Unverified' for w in eff_works},
        'basis': basis,
        'charts': charts,
        'blocked_reasons': blocked,
        'interview_detail': interview_detail,
        'pre_hg1_pipeline': {
            'stages': [
                {'id': 'interview', 'label': '聞き取り（曖昧なら必須）', 'optional': True,
                 'status': 'skipped' if report.get('interview_skipped') else ('done' if report.get('ready_for_ralplan') else 'stopped'),
                 **({'detail': report['next_step']['detail']} if report.get('next_step') else {})},
                {'id': 'plan', 'label': '計画（HG1 必須）', 'required': True, 'status': 'not_run'},
                {'id': 'evidence', 'label': '機械検査', 'status': 'not_run'},
                {'id': 'challenge', 'label': '反論', 'status': 'not_run'},
                {'id': 'critic', 'label': '監査（別ベンダー）', 'status': 'not_run'},
                {'id': 'consensus', 'label': '合意', 'status': 'not_run'},
                {'id': 'hg1_dossier', 'label': 'HG1 の資料', 'status': 'not_run'},
            ],
        },
        'pre_hg1_summary': {
            'interview_clarity_pct': clarity_pm // 10,
            'interview_clarity_permille': clarity_pm,
            'interview_skipped': bool(report.get('interview_skipped')),
            'interview_scored_by': sb_str[:80],
            'feasibility_verdict': 'PENDING',
            'ralplan_status': 'READY_FOR_RALPLAN' if report.get('ready_for_ralplan') else 'INTERVIEW_INCOMPLETE',
            'ralplan_iteration': 0,
            'ralplan_max_iterations': 5,
            'skeleton_status': 'PENDING',
            'options_compared': 0,
            'pre_mortem_bound': 0,
            'pre_mortem_total': 0,
            'min_reserve_pct': None,
            'min_reserve_permille': None,
            'required_reserve_permille': 150,
            'freeze_allowed': False,
        },
        'trajectory': [{
            'ts': _now_label(),
            'role': 'Pre-HG1',
            'model': 'prism.interview-check/v1',
            'action': 'Interview Clarity Check',
            'outcome': 'PASS' if report.get('ready_for_ralplan') else 'BLOCKED',
            'summary': f'clarity={clarity_pm // 10}.{clarity_pm % 10}% (ready={bool(report.get("ready_for_ralplan"))})',
            'start_s': 0,
            'duration_s': 1,
            'node': 'skeleton',
        }],
    }
    return write_progress_atomic(target, doc, chip_root=root)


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
            'hg1': 'frozen' if self.freeze_verified else 'pre_hg1',
            'freeze': 'frozen' if self.freeze_verified else 'unfrozen',
            'work': f'0 / {len(self.work_nodes)} ' + ('Valid' if self.freeze_verified else 'DryRun'),
            'budget': 'Pending',
            'physical': 'Unverified',
        }
        self._pre_hg1: dict[str, Any] | None = None
        self._blocked_reasons: list[dict[str, Any]] = []
        self._frontier_trace: list[dict[str, Any]] = []
        self._basis, self._charts = _safe_budget_charts(budget_doc, None)

    def interview_context(self) -> dict[str, Any]:
        meta = self._context.get('interview_meta')
        return dict(meta) if isinstance(meta, dict) else {}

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
        replaced = False
        if item['outcome'] != 'RUNNING':
            for idx in range(len(self._trajectory) - 1, -1, -1):
                prev = self._trajectory[idx]
                if prev.get('outcome') == 'RUNNING' and prev.get('node') == item['node']:
                    self._trajectory[idx] = item
                    replaced = True
                    break
        if not replaced:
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
        if self._blocked_reasons:
            if len(self._blocked_reasons) > 16:
                doc['blocked_reason_count'] = len(self._blocked_reasons)
            doc['blocked_reasons'] = list(self._blocked_reasons[:16])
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

    def finish_dag(self, *, final_dag: dict[str, Any], meso_count: int = 0,
                   compute_status: dict[str, Any] | None = None, stopped_works: list[str] | None = None) -> None:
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
            budget_failed = b_raw == 'Fail'
            stopped = compute_stop_label(compute_status, stopped_works)
            if stopped:
                self._states['budget'] = stopped
                for wid in stopped_works or []:
                    if wid in self._work_state:
                        self._work_state[wid] = stopped
            self._record_step(
                role='Budget',
                action='A_budget_check & DAG settled',
                outcome=stopped or ('FAIL' if (failed_cnt or budget_failed) else ('PASS' if self.freeze_verified else 'DRYRUN OK')),
                summary=f'{done_ok}/{len(self.work_nodes)} passed, failed={failed_cnt}, budget={stopped or b_raw}, meso_proposals={meso_count}',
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
        budget_status: str | None = None,
        budget_node: dict[str, Any] | None = None,
        work_states: dict[str, str] | None = None,
        pre_hg1_summary: dict[str, Any] | None = None,
        blocked_reasons: list[dict[str, Any]] | None = None,
        elapsed_s: int = 0,
    ) -> None:
        with self._lock:
            if skeleton_status is not None:
                self._states['skeleton'] = skeleton_status[:40]
            if hg1_state is not None:
                if self._states.get('freeze') == 'frozen' and hg1_state in _UNAPPROVED_HG1:
                    self._states['freeze'] = 'unfrozen'
                self._states['hg1'] = hg1_state[:40]
            if budget_status is not None:
                self._states['budget'] = self._safe_budget_status(budget_status)
            if budget_node is not None:
                self._basis, self._charts = _safe_budget_charts(self.budget_doc, budget_node)
            if isinstance(work_states, dict):
                for wid, w_st in work_states.items():
                    if wid in self._work_state:
                        self._work_state[wid] = self._safe_work_status(str(w_st))
                ok_cnt = sum(1 for v in self._work_state.values() if v in ('Valid', 'DryRunPass', 'ControlsPass'))
                fail_cnt = sum(1 for v in self._work_state.values() if v in ('Fail', 'ControlsFail'))
                if fail_cnt:
                    self._states['work'] = f'{fail_cnt} / {len(self.work_nodes)} Fail'
                else:
                    self._states['work'] = f'{ok_cnt} / {len(self.work_nodes)} DryRun'
            if pre_hg1_summary is not None:
                self._pre_hg1 = dict(pre_hg1_summary)
            if blocked_reasons is not None:
                self._blocked_reasons = list(blocked_reasons)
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
    basis, charts = _safe_budget_charts(budget_doc, None)
    pms = ssot.get('pre_mortem') or []
    pm_bound = sum(1 for p in pms if isinstance(p, dict) and p.get('mitigation_ref'))
    eff_works = work_nodes or ['W_core']
    waves_txt = ' → '.join('[' + ', '.join(wv) + ']' for wv in (work_waves or [eff_works]))
    from .review_decision import preparation_view
    draft = preparation_view(ssot, manifest)
    feas_ev = ((ssot.get('evidence_graph') or {}).get('nodes') or [])
    feas_ok = any(n.get('kind') == 'Verification' and n.get('status') == 'Verified' for n in feas_ev) or bool(ssot.get('freeze_allowed'))
    min_raw_pm = int(ssot.get('min_raw_reserve_permille', ssot.get('min_axis_reserve_permille', 0)))
    req_pm = int(ssot.get('required_min_reserve_permille', 150))
    iv_skipped = bool(ssot.get('interview_skipped'))
    iv_pm = None if iv_skipped else int(ssot.get('interview_clarity_permille', 0))
    iv_sb = ssot.get('interview_scored_by') or {}
    iv_sb_txt = f'{iv_sb.get("role", "unspecified")}/{iv_sb.get("agent", "unspecified")}'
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
            'interview': 'skipped' if iv_skipped else 'Pass',
            'ralplan': 'Pass' if ssot.get('freeze_allowed') else 'Pending',
            'skeleton': 'Valid' if ssot.get('freeze_allowed') else 'Unverified',
            'hg1': str(manifest['overall_status'])[:40] if draft.get('freeze_allowed') else 'plan_incomplete',
            'freeze': 'unfrozen',
            'work': f'0 / {len(eff_works)} Pending',
            'budget': 'Pending',
            'physical': 'Unverified',
        },
        'work': {w: 'Unverified' for w in eff_works},
        'basis': basis,
        'charts': charts,
        'pre_hg1_pipeline': {
            'stages': [
                {'id': 'interview', 'label': '聞き取り（曖昧なら必須）', 'optional': True, 'status': 'skipped' if iv_skipped else 'done'},
                {'id': 'plan', 'label': '計画（HG1 必須）', 'required': True, 'status': 'done'},
                {'id': 'evidence', 'label': '機械検査', 'status': 'done' if feas_ok else 'stopped'},
                {'id': 'challenge', 'label': '反論', 'status': 'done' if ssot.get('freeze_allowed') else 'revised'},
                {'id': 'critic', 'label': '監査（別ベンダー）', 'status': 'done' if ssot.get('freeze_allowed') else 'revised'},
                {'id': 'consensus', 'label': '合意', 'status': 'done' if ssot.get('freeze_allowed') else 'stopped'},
                {'id': 'hg1_dossier', 'label': 'HG1 の資料', 'status': 'done'},
            ],
        },
        'pre_hg1_summary': {
            'interview_clarity_pct': (iv_pm // 10) if iv_pm is not None else None,
            'interview_clarity_permille': iv_pm,
            'interview_skipped': iv_skipped,
            'interview_scored_by': iv_sb_txt[:80],
            'feasibility_verdict': 'FEASIBLE' if feas_ok else 'INFEASIBLE',
            'ralplan_status': 'REVIEW_COMPLETE' if (ssot.get('review_status') or {}).get('independent') == 'complete' else 'BLOCKED',
            'review_status': ssot.get('review_status') or {},
            'ralplan_iteration': int(ssot.get('ralplan_iterations', manifest.get('ralplan_iterations', 0))),
            'ralplan_max_iterations': 5,
            'skeleton_status': 'PASS' if ssot.get('freeze_allowed') else 'PENDING',
            'options_compared': len(ssot.get('alternatives') or []),
            'pre_mortem_bound': pm_bound,
            'pre_mortem_total': len(pms),
            'min_reserve_pct': max(0, min_raw_pm // 10),
            'min_reserve_permille': min_raw_pm,
            'required_reserve_permille': req_pm,
            'freeze_allowed': bool(draft.get('freeze_allowed')),
        },
        'trajectory': [{
            'ts': _now_label(),
            'role': 'HG1',
            'model': str(manifest.get('reviewer_model') or 'prism.pre-hg1/v1')[:64],
            'action': f'HG1 PDR Dossier (Epoch {manifest.get("epoch", 1)})',
            'outcome': str(manifest['overall_status'])[:24],
            'summary': f'freeze_allowed={bool(draft.get("freeze_allowed"))}, blockers={len(ssot.get("hard_blockers") or [])}, pending={len(ssot.get("pending_checks") or [])}',
            'start_s': 0,
            'duration_s': 1,
            'node': 'hg1',
        }],
    }
    if root is not None:
        require_external(Path(root), target)
    publish_documents(target, doc, {'hg1': review_md}, manifest, draft, _atomic_write_json)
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
    sha_cand = wt_ref.rsplit('@', 1)[-1]
    commit = sha_cand if len(sha_cand) == 40 and all(c in '0123456789abcdef' for c in sha_cand) else '0' * 40
    # Respect dashboard_view freeze invariant: HG2 dossier only exists post-HG1 freeze.
    hg1_ok = layer0.get('hg1_freeze_intact') is True
    from prism_core.hg2_dossier import evaluate_compute_budget_compliance
    budget = layer0.get('budget_accounting')
    budget_state = ('Fail' if evaluate_compute_budget_compliance(budget) else 'Pass') if budget and hg1_ok else 'Unverified'
    all_pass = bool(ssot.get('tapeout_allowed')) and hg1_ok

    from .review_measurements import contract_results, coverage_availability, coverage_counts, manifest_layer
    measures = contract_results(manifest_layer(manifest), ssot.get('coverage', []))
    passed_count, total_count = coverage_counts(measures)[-1]
    scorecard = ssot.get('derived_scorecard') or []
    priority = [dict(name=r['name'], measured=r['display_value'], limit=r['display_limit'],
                     margin=r['margin_text'], corner=r['corner'], tone=r['tone'])
                for r in scorecard if 'display_value' in r and (r['tone'] == 'fail' or r.get('at_limit'))]
    near_cliffs: list[dict[str, Any]] = []
    spec_margins: list[dict[str, Any]] = []
    for row in scorecard:
        if not isinstance(row, dict):
            continue
        if 'tone' in row:
            measured, limit = float(row['measured']), float(row['limit'])
            if max(abs(measured), abs(limit)) <= 1e12:
                spec_margins.append({'name': row['name'], 'unit': row.get('unit', ''),
                                     'measured': str(row['measured']), 'limit': str(row['limit']), 'direction': row['direction'],
                                     'corner': row.get('corner', ''), 'status': row['tone'].upper(),
                                     **({'physical_margin': row['margin_text'], 'display_limit': row['display_limit'],
                                         'display_value': row['display_value'], 'at_limit': row.get('at_limit', False)}
                                        if 'display_limit' in row else {})})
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

    if 'near_cliff_top3' in ssot:
        near_cliffs = [dict(name=r['name'], measured=r['measured_str'], limit=r['limit_str'],
                            margin=r['margin_text'], corner=r['corner'], tone=r['tone'])
                       for r in ssot['near_cliff_top3']]
    cliffs = priority + [r for r in near_cliffs if not any(p['name'] == r['name'] for p in priority)]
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
            'budget': budget_state,
            'physical': 'Valid' if raw_nodes and all(n.get('can_tapeout') for n in raw_nodes) else 'Unverified',
            'hg2': str(manifest['escalation_state'])[:40],
        },
        'work': work_map if hg1_ok else {w: 'Unverified' for w in work_ids},
        'basis': 'measured',
        'charts': [],
        'evidence_summary': {
            'claims_verified': sum(1 for n in eg_nodes if n.get('kind') == 'Claim' and n.get('status') == 'Verified'),
            'claims_total': sum(1 for n in eg_nodes if n.get('kind') == 'Claim'),
            'unverified_assumptions': sum(1 for n in eg_nodes if n.get('kind') == 'Assumption' and n.get('status') != 'Verified'),
            'dut_equivalence_ok': ssot.get('dut_equivalence_ok'),
            'hard_blockers': len(ssot.get('hard_blockers') or []),
            'pending_checks': len(ssot.get('pending_checks') or []),
            'near_cliffs': cliffs[:3],
            'remaining_cliffs': max(0, len(priority) - 3),
            **({'requirements_passed': passed_count, 'requirements_total': total_count}
               if coverage_availability(measures)[2] else {'requirements_unverified': True}),
            'trials': trial_rows,
            'regret_summary': {
                'recommended_transition': str((lp.get('decision') or {}).get('recommended_transition') or '')[:48],
                'dominant_uncertainty': str((lp.get('uncertainty') or {}).get('dominant_source') or '')[:40],
                'joint_defect_risk_ppm': int((lp.get('uncertainty') or {}).get('joint_defect_risk_ppm') or 0),
                'stop_loss_points': int((lp.get('regret') or {}).get('stop_loss_points') or 0),
                'verify_net_points': int((reg_act.get('verify_pending') or {}).get('net_regret_reduction_points') or 0),
                'micro_net_points': int((reg_act.get('micro_continue') or {}).get('net_regret_reduction_points') or 0),
                'meso_net_points': int((reg_act.get('meso_transfer') or {}).get('net_regret_reduction_points') or 0),
                'macro_net_points': int((reg_act.get('macro_explore_or_eco') or {}).get('net_regret_reduction_points') or 0),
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
    if chip_root is not None:
        require_external(Path(chip_root), target)
    publish_documents(target, doc, {'reviewer_audit': audit_md, 'hg2': review_md}, manifest, ssot, _atomic_write_json)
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
