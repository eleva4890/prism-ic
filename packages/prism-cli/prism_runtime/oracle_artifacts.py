"""Deterministic artifact archiving, manifest generation, and live DAG progress/trace helpers."""
from __future__ import annotations

from collections.abc import Sequence
from hashlib import sha256
import os
from pathlib import Path
from typing import Any

from prism_core.canonical import canonical, digest
from .documents import parse_json
from .git_snapshot import require_external
from .progress import ProgressEmitter

ARTIFACT_MANIFEST_SCHEMA = 'prism.artifact-manifest/v1'
_MAX_ARTIFACT_FILES = 64
_MAX_ARTIFACT_FILE_BYTES = 64 * 1024 * 1024
_MAX_ARTIFACT_TOTAL_BYTES = 256 * 1024 * 1024


def validate_artifacts_out_dir(root_path: Path, artifacts_out: Path | str | None) -> Path | None:
    """Resolve and validate that an optional external artifacts directory lies outside the chip repo."""
    if artifacts_out is None:
        return None
    art_out_path = Path(artifacts_out)
    require_external(root_path, art_out_path)
    return art_out_path


def _scan_emitted_artifacts(artifacts_scratch: Path, owner_label: str) -> list[tuple[str, Path]]:
    """Walk ``artifacts_scratch`` without following symlinks and enforce path safety and file count caps."""
    emitted: list[tuple[str, Path]] = []
    if not artifacts_scratch.is_dir():
        return emitted
    for dirpath, dirnames, filenames in os.walk(artifacts_scratch, followlinks=False):
        dirnames.sort()
        filenames.sort()
        cur = Path(dirpath)
        for dname in list(dirnames):
            if (cur / dname).is_symlink():
                raise ValueError(f'symlink forbidden in PRISM_ARTIFACTS_DIR: {dname}')
        for fname in filenames:
            fpath = cur / fname
            if fpath.is_symlink() or not fpath.is_file():
                raise ValueError(f'non-regular file forbidden in PRISM_ARTIFACTS_DIR: {fname}')
            rel = fpath.relative_to(artifacts_scratch).as_posix()
            if rel.startswith('/') or '..' in Path(rel).parts:
                raise ValueError(f'unsafe artifact relative path: {rel}')
            emitted.append((rel, fpath))
    if len(emitted) > _MAX_ARTIFACT_FILES:
        raise ValueError(f'too many artifacts emitted by {owner_label} (max {_MAX_ARTIFACT_FILES})')
    return emitted


def _verify_declared_artifact_digest(rel: str, digest_hex: str, declared: dict[str, Any], owner_label: str) -> None:
    """Cross-verify an emitted file digest against any matching key in ``measurement.artifacts``."""
    stem = Path(rel).stem
    fname = Path(rel).name
    for cand_key in (rel, fname, stem):
        if cand_key in declared and declared[cand_key] != digest_hex:
            raise ValueError(
                f'archived artifact {owner_label}/{rel} sha256 ({digest_hex[:12]}) '
                f'disagrees with measurement.artifacts[{cand_key!r}] ({declared[cand_key][:12]})'
            )


def _collect_and_archive_artifacts(
    artifacts_scratch: Path,
    dest_dir: Path,
    measurement: dict[str, Any],
    *,
    owner_label: str,
) -> dict[str, Any]:
    """Deterministically hash and archive files emitted into $PRISM_ARTIFACTS_DIR (F-23)."""
    declared = measurement.get('artifacts') if isinstance(measurement, dict) else {}
    if not isinstance(declared, dict):
        declared = {}

    emitted = _scan_emitted_artifacts(artifacts_scratch, owner_label)
    dest_dir.mkdir(parents=True, exist_ok=True)
    archived_files: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    for rel, src in emitted:
        raw = src.read_bytes()
        size = len(raw)
        if size > _MAX_ARTIFACT_FILE_BYTES:
            raise ValueError(f'artifact {rel} exceeds 64 MiB limit')
        total_bytes += size
        if total_bytes > _MAX_ARTIFACT_TOTAL_BYTES:
            raise ValueError(f'total artifacts for {owner_label} exceed 256 MiB limit')
        digest_hex = sha256(raw).hexdigest()
        _verify_declared_artifact_digest(rel, digest_hex, declared, owner_label)

        target = dest_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        archived_files[rel] = {
            'sha256': digest_hex,
            'bytes': size,
            'relpath': f'{owner_label}/{rel}',
        }

    return {
        'owner': owner_label,
        'files': archived_files,
        'file_count': len(archived_files),
        'total_bytes': total_bytes,
    }


def collect_archived_artifacts_by_node(
    work_results: dict[str, dict[str, Any]],
    integration_results: dict[str, dict[str, Any]],
    *,
    require_dict: bool = True,
) -> dict[str, dict[str, Any]]:
    """Collect archived artifact summaries across Work and Integration nodes in deterministic sorted order."""
    archived_by_node: dict[str, dict[str, Any]] = {}
    for wid, wres in sorted(work_results.items()):
        art = wres.get('archived_artifacts')
        if (isinstance(art, dict) if require_dict else ('archived_artifacts' in wres)):
            archived_by_node[wid] = wres['archived_artifacts']
    for nid, ires in sorted(integration_results.items()):
        art = ires.get('archived_artifacts')
        if (isinstance(art, dict) if require_dict else ('archived_artifacts' in ires)):
            archived_by_node[nid] = ires['archived_artifacts']
    return archived_by_node


def write_artifact_manifest(
    *,
    art_out_path: Path,
    frozen_commit: str,
    candidate_commit: str,
    oracle_tree_sha256: str,
    plan_sha256: str,
    work_results: dict[str, dict[str, Any]],
    integration_results: dict[str, dict[str, Any]],
) -> tuple[str, str]:
    """Write canonical ``artifact_manifest.json`` and return ``(path_str, canonical_sha256)``."""
    art_nodes = collect_archived_artifacts_by_node(work_results, integration_results, require_dict=False)
    manifest_doc = {
        'schema': ARTIFACT_MANIFEST_SCHEMA,
        'frozen_commit': frozen_commit,
        'candidate_commit': candidate_commit,
        'oracle_tree_sha256': oracle_tree_sha256,
        'plan_sha256': plan_sha256,
        'nodes': art_nodes,
    }
    art_out_path.mkdir(parents=True, exist_ok=True)
    m_path = art_out_path / 'artifact_manifest.json'
    m_path.write_bytes(canonical(manifest_doc) + b'\n')
    return str(m_path), digest(manifest_doc)


def init_progress_emitter(
    *,
    progress_emitter: ProgressEmitter | None,
    progress_out: Path | str | None,
    root_path: Path,
    frozen_files: dict[str, bytes],
    nodes: Sequence[Any],
    work_ids: list[str],
    compiled_graph: dict[str, Any],
    plan: dict[str, Any],
    budget: dict[str, Any],
    candidate_commit: str,
    freeze_verified: bool,
    initial_dag: dict[str, Any],
) -> ProgressEmitter | None:
    """Create (when requested) and initialize the live DAG progress emitter."""
    emitter = progress_emitter
    integ_nodes = [n.id for n in nodes if n.kind == 'Integration' and n.id != 'G1_walking_skeleton']
    if emitter is None and progress_out is not None:
        contract_doc = parse_json(frozen_files['governance/contract.json']) if 'governance/contract.json' in frozen_files else None
        p_name = (
            str(contract_doc.get('chip_name') or contract_doc.get('project') or '')[:120]
            if isinstance(contract_doc, dict) else ''
        ) or root_path.name or 'prism-chip'
        emitter = ProgressEmitter(
            progress_out,
            chip_root=root_path,
            project_name=p_name,
            profile='prism.chip-dag-status/v1',
            commit_sha=candidate_commit,
            work_nodes=work_ids,
            work_waves=compiled_graph['parallel_waves'],
            critical_path_works=compiled_graph['critical_path_works'],
            epoch=plan['epoch'],
            integration_label=f'{integ_nodes[0]} · 統合' if integ_nodes else 'I_top · 統合',
            freeze_verified=freeze_verified,
            budget_doc=budget,
        )
    if emitter is not None:
        emitter.start_dag(initial_dag=initial_dag, label_suffix=f'A_budget_check / {integ_nodes[0] if integ_nodes else "I_top"} → HG2')
    return emitter


def record_frontier_trace_event(
    frontier_trace: list[dict[str, Any]],
    *,
    compiled_graph: dict[str, Any],
    work_id: str,
    resolution: str,
    admitted_ms: int,
    completed_ms: int,
    quarantined_by: list[str] | None = None,
    emitter: ProgressEmitter | None = None,
    reasons: list[str] | None = None,
) -> None:
    """Append a structured frontier trace entry and mirror it to the live progress emitter when active."""
    work_meta = compiled_graph['works'].get(work_id)
    crit = bool(work_meta['on_critical_path']) if isinstance(work_meta, dict) else False
    q_list = list(quarantined_by or [])
    frontier_trace.append({
        'work': work_id,
        'resolution': resolution,
        'admitted_ms': admitted_ms,
        'completed_ms': completed_ms,
        'duration_ms': max(0, completed_ms - admitted_ms) if resolution.startswith('executed_') else 0,
        'on_critical_path': crit,
        'quarantined_by': q_list,
    })
    if emitter is None:
        return
    if resolution == 'quarantined':
        emitter.mark_work_resolution(
            work_id, resolution=resolution, admitted_ms=admitted_ms,
            completed_ms=completed_ms, on_critical_path=crit, quarantined_by=q_list,
        )
    elif resolution in ('executed_pass', 'executed_fail'):
        emitter.mark_work_resolution(
            work_id, resolution=resolution, admitted_ms=admitted_ms,
            completed_ms=completed_ms, on_critical_path=crit, reasons=reasons,
        )
    else:
        emitter.mark_work_resolution(
            work_id, resolution=resolution, admitted_ms=admitted_ms,
            completed_ms=completed_ms, on_critical_path=crit,
        )
