"""Stage-1 Pre-HG1 interview session, answer/evidence ledgers, superseding, and clean export.

Runtime I/O module (chip/PDK-agnostic):
- Manages external `interview_log.jsonl`, `answer_ledger.jsonl`, and `evidence_ledger.jsonl`
  strictly outside the chip repository worktree.
- Supports `start`, `status`, `answer`, `diff`, `resume`, and `export` actions.
- Tracks `supersedes` chains so historical changes remain auditable in `answer_ledger.jsonl`
  while `export` emits only active final decisions and recalculates downstream stale dimensions.
"""
from __future__ import annotations

from .i18n import catalog, tr
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from prism_core.canonical import canonical, digest
from prism_core.pre_hg1 import (
    DIMENSION_DOWNSTREAM,
    DIMENSION_LABELS,
    DIMENSION_WEIGHTS,
    INTENT_SCHEMA,
    evaluate_interview_ambiguity,
    validate_intent_spec,
)

from .git_snapshot import require_external
from .progress import resolve_default_progress_path

ANSWER_LEDGER_SCHEMA = 'prism.interview-answer/v1'
EVIDENCE_LEDGER_SCHEMA = 'prism.interview-evidence/v1'


def resolve_default_interview_log_path(chip_root: Path | str) -> Path:
    """Resolve an external `interview_log.jsonl` path outside the chip worktree."""
    prog = resolve_default_progress_path(chip_root)
    if prog is not None:
        return prog.parent / 'interview_log.jsonl'
    slug = Path(chip_root).resolve().name or 'prism-chip'
    return Path('/tmp/prism-interview') / slug / 'interview_log.jsonl'


def resolve_answer_ledger_path(log_path: Path) -> Path:
    """Return the companion `answer_ledger.jsonl` path next to `interview_log.jsonl`."""
    return log_path.parent / 'answer_ledger.jsonl'


def resolve_evidence_ledger_path(log_path: Path) -> Path:
    """Return the companion `evidence_ledger.jsonl` path next to `interview_log.jsonl`."""
    return log_path.parent / 'evidence_ledger.jsonl'


def build_starter_intent_spec(
    *,
    project: str,
    process_pdk: str,
    summary: str = '',
    epoch: int = 1,
) -> dict[str, Any]:
    """Build an initial starter `prism.intent-spec/v3` ready for turn-by-turn `prism interview`."""
    starter_qs = {
        'process_shuttle_boundary': ['対象シャトル・ダイ/タイル面積枠・パッケージ境界は何ですか？'],
        'power_clock_interface': ['電源ドメイン・入力電圧・クロック・外部ピン／ケルビン接続の条件は？'],
        'hard_must_vs_target_specs': ['絶対に割ってはいけない Hard Spec と最適化目標（Target）の境界は？'],
        'pvt_mc_verification_scope': ['PVT コーナー・温度範囲・Monte Carlo 試行数・Post-PEX 検証範囲は？'],
        'tradeoff_hierarchy': ['面積・電力・性能・マージンの優先順位と AI へ委任する範囲は？'],
    'resource_abort_policy': ['各Workの試行上限と、設計を見直す条件は何ですか？'],
    }
    doc: dict[str, Any] = {
        'schema': INTENT_SCHEMA,
        'project': project.strip() or 'prism-chip',
        'epoch': epoch,
        'process_pdk': process_pdk.strip() or 'generic-pdk',
        'summary': summary.strip() or f'{project.strip() or "prism-chip"} mixed-signal IC specification interview',
        'dimensions': {
            k: {
                'clarity_permille': 0,
                'summary': '',
                'open_questions': list(starter_qs[k]),
            }
            for k in DIMENSION_WEIGHTS
        },
        'specifications': [],
        'tradeoff_hierarchy': {
            'non_negotiable': [],
            'acceptable_compromises': [],
            'delegated_to_ai': [],
            'frozen_at_hg1': [],
        },
        'exclusions': [],
        'decision_provenance': [],
    }
    canonical(doc)
    return doc


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding='utf-8').split('\n'):
        s = line.strip()
        if not s:
            continue
        obj = json.loads(s)
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def append_jsonl(path: Path, *, chip_root: Path, row: dict[str, Any]) -> None:
    require_external(chip_root, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as fh:
        fh.write(canonical(row).decode('utf-8') + '\n')


def compute_effective_decisions(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Resolve `supersedes` chains while preserving full audit history."""
    superseded_ids: set[str] = set()
    superseded_by: dict[str, str] = {}
    for row in entries:
        sup = str(row.get('supersedes') or '').strip()
        rid = str(row.get('decision_id') or row.get('id') or '').strip()
        if sup:
            superseded_ids.add(sup)
            if rid:
                superseded_by[sup] = rid

    active: list[dict[str, Any]] = []
    superseded: list[dict[str, Any]] = []
    active_by_dim: dict[str, list[dict[str, Any]]] = {}
    for row in entries:
        rid = str(row.get('decision_id') or row.get('id') or '').strip()
        if rid and rid in superseded_ids:
            superseded.append(row)
        else:
            active.append(row)
            dim = str(row.get('dimension') or 'general')
            active_by_dim.setdefault(dim, []).append(row)

    return {
        'history_count': len(entries),
        'active_count': len(active),
        'superseded_count': len(superseded),
        'superseded_ids': sorted(superseded_ids),
        'superseded_by': superseded_by,
        'active_decisions': active,
        'superseded_decisions': superseded,
        'active_by_dimension': active_by_dim,
    }


def compute_stale_dimensions(changed_dimension: str) -> list[str]:
    """Return downstream interview dimensions invalidated when `changed_dimension` is revised."""
    return list(DIMENSION_DOWNSTREAM.get(changed_dimension, ()))


def _active_summaries(intent, entries):
    """Rebuild only ledger-backed summaries. Keep original answer text external."""
    effective = compute_effective_decisions(entries)
    by_id = {r.get('id'): r for r in intent.get('decision_provenance', [])}
    touched = {r.get('dimension') for r in entries}
    for rid in effective['superseded_ids']:
        if rid in by_id:
            touched.add(by_id[rid].get('dimension'))
    ledger_ids = {r.get('decision_id') or r.get('id') for r in entries}
    kept = [r for rid, r in by_id.items() if rid not in ledger_ids and rid not in effective['superseded_ids']]
    active = kept + effective['active_decisions']
    summaries, omitted = {}, []
    for dim in intent['dimensions']:
        if dim not in touched:
            continue
        rows = [r for r in reversed(active) if r.get('dimension') == dim]
        parts = [str(r.get('decision') or r.get('answer') or '').strip() for r in rows]
        joined = ' / '.join(p for p in parts if p)
        if len(joined) > 300 or any(len(' '.join(str(r.get('raw_human_text', '')).split())) > 300 for r in rows):
            omitted.append(dim)
        summaries[dim] = joined[:300].rstrip()
    return summaries, omitted


def _summary_notice(omitted):
    return {'summary_truncated_dimensions': omitted} if omitted else {}


def export_clean_intent(
    intent: dict[str, Any],
    answer_entries: list[dict[str, Any]],
    evidence_entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compile clean IntentSpec containing only active (non-superseded) decisions and deduplicated evidence refs."""
    eff = compute_effective_decisions(answer_entries)
    exported = json.loads(json.dumps(intent))
    active_rows = eff['active_decisions']

    if active_rows:
        superseded_set = set(eff['superseded_ids'])
        # D-4 (K-06): Preserve existing non-superseded decision_provenance entries rather than overwriting.
        prov_by_id: dict[str, dict[str, Any]] = {}
        for prev in (exported.get('decision_provenance') or []):
            if isinstance(prev, dict) and prev.get('id'):
                pid = str(prev['id'])
                if pid not in superseded_set:
                    prov_by_id[pid] = prev
        for idx, row in enumerate(active_rows, 1):
            src = str(row.get('decision_source') or row.get('source') or 'human')
            if src not in ('human', 'ai_recommended', 'delegated'):
                src = 'human'
            dim = str(row.get('dimension') or 'general')
            if dim not in DIMENSION_WEIGHTS:
                dim = 'general'
            item: dict[str, Any] = {
                'id': str(row.get('decision_id') or row.get('id') or f'DEC-{idx:02d}')[:48],
                'dimension': dim,
                'source': src,
                'answer': str(row.get('decision') or row.get('answer') or '')[:300],
            }
            q_str = str(row.get('question') or '').strip()
            if q_str:
                item['question'] = q_str[:240]
            ts_str = str(row.get('ts') or '').strip()
            if ts_str:
                item['ts'] = ts_str[:64]
            prov_by_id[item['id']] = item
        exported['decision_provenance'] = list(prov_by_id.values())

        summaries, _ = _active_summaries(intent, answer_entries)
        for dim_key, summary in summaries.items():
            exported['dimensions'][dim_key]['summary'] = summary

    if evidence_entries:
        seen_ev: dict[str, dict[str, Any]] = {}
        for er in list(exported.get('evidence_refs') or []) + list(evidence_entries):
            if isinstance(er, dict) and er.get('id') and er.get('sha256') and er.get('kind'):
                clean_er = {k: er[k] for k in ('id', 'kind', 'sha256', 'url', 'commit', 'summary', 'metrics') if k in er and er[k] is not None}
                seen_ev[str(clean_er['id'])] = clean_er
        if seen_ev:
            exported['evidence_refs'] = [seen_ev[k] for k in sorted(seen_ev)]

    validate_intent_spec(exported)
    return exported


def diff_interview_ledger(answer_entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize superseded decisions, active final decisions, and affected downstream dimensions."""
    eff = compute_effective_decisions(answer_entries)
    replacements: list[dict[str, Any]] = []
    stale_dims: set[str] = set()
    by_id = {str(r.get('decision_id') or r.get('id') or ''): r for r in answer_entries}
    for old_id, new_id in sorted(eff['superseded_by'].items()):
        old_r = by_id.get(old_id) or {}
        new_r = by_id.get(new_id) or {}
        dim = str(new_r.get('dimension') or old_r.get('dimension') or 'general')
        down = compute_stale_dimensions(dim)
        stale_dims.update(down)
        replacements.append({
            'superseded_id': old_id,
            'replaced_by_id': new_id,
            'dimension': dim,
            'old_answer': str(old_r.get('answer') or ''),
            'new_answer': str(new_r.get('answer') or ''),
            'rationale': str(new_r.get('rationale') or ''),
            'downstream_stale_dimensions': down,
        })
    return {
        'history_count': eff['history_count'],
        'active_count': eff['active_count'],
        'superseded_count': eff['superseded_count'],
        'replacements': replacements,
        'downstream_stale_dimensions': sorted(stale_dims),
        'active_decision_ids': [str(r.get('decision_id') or r.get('id') or '') for r in eff['active_decisions']],
    }


def run_interview_turn(
    intent_path: Path,
    *,
    chip_root: Path,
    action: str | None = None,
    answer: str | None = None,
    dimension: str | None = None,
    question_id: str | None = None,
    rationale: str | None = None,
    supersedes: str | None = None,
    affected_spec_ids: list[str] | None = None,
    evidence_refs: list[str] | None = None,
    decision_source: str = 'human',
    answer_lang: str | None = None,
    readback: dict[str, Any] | None = None,
    who: str = 'human',
    clarity_permille: int | None = None,
    evidence_basis: str | None = None,
    keep_question: bool = False,
    log_path: Path | None = None,
    export_out: Path | None = None,
    max_ambiguity_permille: int | None = None,
    min_dimension_clarity_permille: int | None = None,
) -> dict[str, Any]:
    """Execute one deterministic `prism interview` lifecycle action with external JSONL ledgers."""
    if decision_source not in ('human', 'ai_recommended', 'delegated'):
        raise ValueError('decision_source must be human, ai_recommended, or delegated')

    eff_action = action or ('answer' if answer is not None else 'status')
    if eff_action not in ('start', 'status', 'answer', 'diff', 'resume', 'export'):
        raise ValueError(f'unsupported interview action: {eff_action!r}')

    intent = json.loads(intent_path.read_text(encoding='utf-8'))
    before_report = evaluate_interview_ambiguity(
        intent,
        max_ambiguity_permille=max_ambiguity_permille,
        min_dimension_clarity_permille=min_dimension_clarity_permille,
        allow_skipped=False,
    )
    eff_log = log_path if log_path is not None else resolve_default_interview_log_path(chip_root)
    ans_ledger_path = resolve_answer_ledger_path(eff_log)
    ev_ledger_path = resolve_evidence_ledger_path(eff_log)
    prior_answers = load_jsonl(ans_ledger_path)
    prior_evidence = load_jsonl(ev_ledger_path)
    if readback is not None:
        # Same object as the evaluated turn; keep this side channel out of the machine report.
        readback['intent'] = intent
        readback['originals'] = sum(isinstance(r.get('raw_human_text'), str) for r in prior_answers)
        readback['legacy'] = sum(r.get('decision_source') == 'human' and 'raw_human_text' not in r for r in prior_answers)

    if eff_action in ('start', 'status', 'resume'):
        eff = compute_effective_decisions(prior_answers)
        return {
            **before_report,
            **_summary_notice(_active_summaries(intent, prior_answers)[1]),
            'action': eff_action,
            'turn_logged': False,
            'log_path': str(eff_log),
            'answer_ledger_path': str(ans_ledger_path),
            'evidence_ledger_path': str(ev_ledger_path),
            'ledger_history_count': eff['history_count'],
            'ledger_active_count': eff['active_count'],
            'ledger_superseded_count': eff['superseded_count'],
            'decision_provenance_count': len(intent.get('decision_provenance') or []),
        }

    if eff_action == 'diff':
        d_rep = diff_interview_ledger(prior_answers)
        return {
            **before_report,
            'action': 'diff',
            'turn_logged': False,
            'log_path': str(eff_log),
            'answer_ledger_path': str(ans_ledger_path),
            'diff': d_rep,
            'decision_provenance_count': len(intent.get('decision_provenance') or []),
        }

    if eff_action == 'export':
        exported = export_clean_intent(intent, prior_answers, prior_evidence)
        exp_report = evaluate_interview_ambiguity(
            exported,
            max_ambiguity_permille=max_ambiguity_permille,
            min_dimension_clarity_permille=min_dimension_clarity_permille,
            allow_skipped=False,
        )
        if export_out is not None:
            require_external(chip_root, export_out)
            export_out.parent.mkdir(parents=True, exist_ok=True)
            tmp_exp = export_out.with_suffix(export_out.suffix + '.tmp')
            tmp_exp.write_text(json.dumps(exported, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            tmp_exp.replace(export_out)
        eff = compute_effective_decisions(prior_answers)
        return {
            **exp_report,
            **_summary_notice(_active_summaries(intent, prior_answers)[1]),
            'action': 'export',
            'turn_logged': False,
            'exported_intent': exported,
            'exported_intent_sha256': digest(exported),
            'export_path': str(export_out) if export_out is not None else '',
            'log_path': str(eff_log),
            'answer_ledger_path': str(ans_ledger_path),
            'ledger_history_count': eff['history_count'],
            'ledger_active_count': eff['active_count'],
            'ledger_superseded_count': eff['superseded_count'],
            'decision_provenance_count': len(exported.get('decision_provenance') or []),
        }

    # eff_action == 'answer'
    if answer is None:
        raise ValueError('interview --action answer requires --answer <text>')
    ans_clean = ' '.join(answer.split()).strip()[:300]
    if not ans_clean:
        raise ValueError('interview --answer must be non-empty')

    target_dim = dimension
    if not target_dim:
        nq = before_report.get('next_question')
        target_dim = str(nq['dimension']) if isinstance(nq, dict) and nq.get('dimension') else 'hard_must_vs_target_specs'
    if target_dim not in DIMENSION_WEIGHTS:
        raise ValueError(f'unknown interview dimension: {target_dim!r}')

    dim_entry = intent['dimensions'][target_dim]
    prev_qs = list(dim_entry.get('open_questions') or [])
    nq_prev = before_report.get('next_question') or {}
    answered_q_obj = prev_qs[0] if prev_qs else None
    if isinstance(answered_q_obj, dict):
        answered_q = str(answered_q_obj.get('question') or DIMENSION_LABELS[target_dim])
        eff_qid = question_id or str(answered_q_obj.get('id') or nq_prev.get('question_id') or '')
    elif isinstance(answered_q_obj, str):
        answered_q = answered_q_obj
        eff_qid = question_id or str(nq_prev.get('question_id') or '')
    else:
        answered_q = str(nq_prev.get('question') or DIMENSION_LABELS[target_dim])
        eff_qid = question_id or str(nq_prev.get('question_id') or f'Q-{target_dim[:6].upper()}-01')

    stale_dimensions: list[str] = []
    if supersedes:
        known_ids = {str(r.get('decision_id') or r.get('id') or '') for r in prior_answers}
        known_ids |= {str(p.get('id') or '') for p in (intent.get('decision_provenance') or [])}
        if supersedes not in known_ids:
            raise ValueError(f'supersedes target {supersedes!r} not found in prior decisions')
        stale_dimensions = compute_stale_dimensions(target_dim)
        # Re-open stale downstream dimensions so PVT/pin/oracle assumptions are re-verified after upstream revision.
        for s_dim in stale_dimensions:
            s_entry = intent['dimensions'][s_dim]
            if int(s_entry.get('clarity_permille') or 0) >= 700:
                s_entry['clarity_permille'] = 600
                stale_q = {
                    'id': f'Q-STALE-{s_dim[:6].upper()}',
                    'question': f'上流次元 ({target_dim}) が {supersedes} から更新されたため、{DIMENSION_LABELS[s_dim]} の前提を再確認してください。',
                    'kind': 'blocking',
                    'field': s_dim,
                    'depends_on': [target_dim],
                }
                existing_ids = {
                    (q.get('id') if isinstance(q, dict) else '') for q in (s_entry.get('open_questions') or [])
                }
                if stale_q['id'] not in existing_ids:
                    s_entry.setdefault('open_questions', []).append(stale_q)

    if evidence_basis is not None and evidence_basis.strip():
        dim_entry['evidence_basis'] = ' '.join(evidence_basis.split()).strip()[:240]
    if not keep_question and prev_qs:
        dim_entry['open_questions'] = prev_qs[1:]

    if clarity_permille is not None:
        if type(clarity_permille) is not int or not (0 <= clarity_permille <= 1000):
            raise ValueError('clarity_permille must be an integer in [0, 1000]')
        dim_entry['clarity_permille'] = clarity_permille
    elif not any(
        (q.get('kind', 'blocking') == 'blocking') if isinstance(q, dict) else True
        for q in (dim_entry.get('open_questions') or [])
    ):
        dim_entry['clarity_permille'] = max(int(dim_entry.get('clarity_permille') or 0), 850)

    prov_list = list(intent.get('decision_provenance') or [])
    next_seq = max(len(prov_list), len(prior_answers)) + 1
    dec_id = f'DEC-{next_seq:02d}'
    ts_utc = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    prov_list.append({
        'id': dec_id,
        'dimension': target_dim,
        'source': decision_source,
        'question': answered_q[:240],
        'answer': ans_clean,
        'ts': ts_utc,
    })
    intent['decision_provenance'] = prov_list
    pending = {**prov_list[-1], 'supersedes': supersedes}
    summaries, omitted = _active_summaries(intent, [*prior_answers, pending])
    if target_dim not in omitted and len(' '.join(answer.split())) > 300:
        omitted.append(target_dim)
    for key, summary in summaries.items():
        intent['dimensions'][key]['summary'] = summary

    after_report = evaluate_interview_ambiguity(
        intent,
        max_ambiguity_permille=max_ambiguity_permille,
        min_dimension_clarity_permille=min_dimension_clarity_permille,
        allow_skipped=False,
    )
    tmp_intent = intent_path.with_suffix(intent_path.suffix + '.tmp')
    tmp_intent.write_text(json.dumps(intent, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    tmp_intent.replace(intent_path)

    log_row = {
        'schema': 'prism.interview-turn/v1',
        'ts': ts_utc,
        'project': after_report['project'],
        'decision_id': dec_id,
        'question_id': eff_qid[:48],
        'dimension': target_dim,
        'question': answered_q[:240],
        'answer': ans_clean,
        'who': ' '.join(who.split()).strip()[:64] or decision_source,
        'decision_source': decision_source,
        'clarity_before': before_report['dimension_scores'][target_dim]['effective_clarity_permille'],
        'clarity_after': after_report['dimension_scores'][target_dim]['effective_clarity_permille'],
        'ambiguity_before': before_report['ambiguity_permille'],
        'ambiguity_after': after_report['ambiguity_permille'],
        'ready_after': after_report['ready_for_ralplan'],
        'intent_sha256_after': after_report['intent_sha256'],
        **({'supersedes': supersedes} if supersedes else {}),
        **({'stale_dimensions': stale_dimensions} if stale_dimensions else {}),
    }
    append_jsonl(eff_log, chip_root=chip_root, row=log_row)

    answer_row = {
        'schema': ANSWER_LEDGER_SCHEMA,
        'ts': ts_utc,
        'decision_id': dec_id,
        'question_id': eff_qid[:48],
        'dimension': target_dim,
        'question': answered_q[:240],
        'answer': ans_clean,
        'decision': ans_clean,
        'rationale': ' '.join((rationale or '').split()).strip()[:240],
        'affected_spec_ids': list(affected_spec_ids or []),
        'supersedes': supersedes or '',
        'answerer': ' '.join(who.split()).strip()[:64] or decision_source,
        'decision_source': decision_source,
        'evidence_refs': list(evidence_refs or []),
        'stale_dimensions': stale_dimensions,
        'intent_sha256_after': after_report['intent_sha256'],
    }
    # This is the submitted answer only. Never propagate it through Intent, progress, or AI input.
    if decision_source == 'human':
        answer_row['raw_human_text'] = answer
        if readback is not None:
            readback['originals'] += 1
        if answer_lang in ('ja', 'en'):
            answer_row['human_locale'] = answer_lang
    append_jsonl(ans_ledger_path, chip_root=chip_root, row=answer_row)

    return {
        **after_report,
        **_summary_notice(omitted),
        'action': 'answer',
        'decision_id': dec_id,
        'supersedes': supersedes or '',
        'stale_dimensions': stale_dimensions,
        'turn_logged': True,
        'log_path': str(eff_log),
        'answer_ledger_path': str(ans_ledger_path),
        'decision_provenance_count': len(prov_list),
    }


INTERVIEW_PREPARATION = (
    'チップ固有の governance/・verify/、良品・不良品の対照例、'
    '必須仕様・目標仕様の検証先を確認し、許可範囲内で準備してください。'
)


def interview_output(report: dict[str, Any]) -> dict[str, Any]:
    """Add host guidance to the CLI projection only, outside the scored intent."""
    output = {**report, 'can_promote': False, 'can_approve_from_file': False}
    if report.get('ready_for_ralplan'):
        output['next_step'] = {
            'id': 'prepare_evidence',
            'owner': 'host',
            'detail': INTERVIEW_PREPARATION,
        }
    return output


def _display_question(question):
    # Only stock questions and structural messages have localized equivalents.
    for key in ['interview.question.process', 'interview.question.power', 'interview.question.requirements', 'interview.question.verification', 'interview.question.tradeoffs', 'interview.question.budget',
                'interview.missing.hard', 'interview.missing.trade', 'interview.missing.budget']:
        if question == catalog('ja').get(key):
            return tr(key)
    return question


def format_interview_report_text(report: dict[str, Any]) -> str:
    """Format a human-readable multi-line interview table with self-scored warnings and remaining open questions."""
    preparation = tr('interview.prepare') + tr('interview.next')
    if report.get('interview_skipped'):
        status = 'READY_FOR_RALPLAN' if report.get('ready_for_ralplan') else 'MISSING_ESSENTIALS'
        return f'INTERVIEW SKIPPED · {report["project"]} · {status}' + ('\n' + preparation if report.get('ready_for_ralplan') else '')
    clar_pct = report['weighted_clarity_permille'] / 10.0
    amb_pct = report['ambiguity_permille'] / 10.0
    max_amb_pct = report['max_ambiguity_permille'] / 10.0
    st = 'READY_FOR_RALPLAN' if report['ready_for_ralplan'] else 'NEEDS_CLARIFICATION'
    pol_sha = str(report.get('interview_policy_sha256') or '')[:12]
    pol_sfx = f' · policy={pol_sha}' if pol_sha else ''
    lines = [
        f'INTERVIEW CHECK · {report["project"]} · {st} · ambiguity={amb_pct:.1f}% (limit <= {max_amb_pct:.1f}%, clarity={clar_pct:.1f}%){pol_sfx}',
    ]
    if report.get('summary_truncated_dimensions'):
        lines.append(tr('interview.summary_truncated') + ' · ' + ', '.join(report['summary_truncated_dimensions']))
    if report.get('self_scored_warning'):
        lines.append(
            report.get('self_scored_notice')
            or 'WARNING [SELF-SCORED]: clarity_permille is self-scored (scored_by.independent=false); verify each dimension.'
        )
    dim_scores = report.get('dimension_scores') or {}
    if isinstance(dim_scores, dict) and dim_scores:
        lines.append('  Tier | Dimension                    | Wt  | Raw   | Eff   | BlkQ | Status')
        lines.append('  -----+------------------------------+-----+-------+-------+------+------------------')
        for dk, row in dim_scores.items():
            raw_p = f'{row["raw_clarity_permille"] / 10.0:5.1f}%'
            eff_p = f'{row["effective_clarity_permille"] / 10.0:5.1f}%'
            wt_p = f'{row["weight_permille"] // 10:2d}%'
            oq_cnt = int(row.get('open_question_count', 0))
            tier = int(row.get('dependency_tier', 0))
            st_d = 'PASS' if row.get('passing') else ('BLOCK:' + ','.join(row.get('clamp_reasons') or ['low_clarity']))
            lines.append(f'  T{tier}   | {dk:<28} | {wt_p} | {raw_p} | {eff_p} | {oq_cnt:4d} | {st_d}')
    contradictions = report.get('contradictions') or []
    if contradictions:
        lines.append(f'CONTRADICTIONS DETECTED ({len(contradictions)}):')
        for c in contradictions:
            lines.append(f'  - [{c["code"]}] {c["summary"]}')
    meas_issues = report.get('measurement_issues') or []
    if meas_issues:
        lines.append(f'MISSING MEASUREMENT DEFINITIONS ({len(meas_issues)}):')
        for m in meas_issues:
            lines.append(f'  - [{m["code"]}] {m["question"]}')
    remaining_qs: list[tuple[str, str]] = []
    for dk, row in (dim_scores.items() if isinstance(dim_scores, dict) else ()):
        for q in (row.get('open_questions') or []):
            remaining_qs.append((dk, _display_question(str(q))))
    if remaining_qs:
        lines.append(f'REMAINING OPEN QUESTIONS (blocking: {len(remaining_qs)}):')
        for dk, q in remaining_qs[:12]:
            lines.append(f'  - [{dk}] {q}')
    nq = report.get('next_question')
    if isinstance(nq, dict):
        qid = f' ({nq["question_id"]})' if nq.get('question_id') else ''
        question = nq['question']
        agent, structural = nq.get('agent_question'), nq.get('structural_reason')
        combined = agent and structural and question == f'{agent} 【構造不足: {structural}】'
        if combined:
            question = agent
        lines.append(f'{tr("cli.question")} [{nq["dimension"]}]{qid}: {_display_question(question)}')
        if combined:
            lines.append(tr('interview.missing_field') + _display_question(structural))
        reason = nq.get('reason')
        if reason:
            question_tier, label = nq.get('dependency_tier'), nq.get('label')
            known = {
                f'必須構造の欠落および未回答の blocking 質問（依存階層 Tier {question_tier}）。': 'combined',
                f'未回答の blocking 質問（依存階層 Tier {question_tier}: {label}）。': 'question',
                f'必須構造が未定義（依存階層 Tier {question_tier}）。': 'field',
            }
            why = tr('interview.reason.' + known[reason], tier=question_tier, label=label) if reason in known else reason
            lines.append(tr('interview.reason') + why)
    if report.get('ready_for_ralplan'):
        lines.append(preparation)
    return '\n'.join(lines)
