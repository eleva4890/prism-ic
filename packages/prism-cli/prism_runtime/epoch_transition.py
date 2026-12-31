"""Crash-resumable, idempotent generic-chip Epoch 1 -> 2 transition ledger orchestration.

Retires Epoch 1 working authority via an explicit `EpochTransition` ledger record (distinct from `Revoke`)
backed by the owner's signed Epoch 1 HG2 `NextEpoch` / `EarlyPivot` ballot.
Never deletes or mutates Epoch 1 Freeze, signed ballots, or measurement originals.
Zero hardcoded PDK identifiers.
"""
from __future__ import annotations

import os
from pathlib import Path
from time import time
from typing import Any

from prism_core import hg1
from prism_core.canonical import canonical, commit_sha, digest, hex_digest
from prism_core.chip_epoch import (
    EPOCH_HANDOFF_SCHEMA,
    EPOCH_TRANSITION_CERT_SCHEMA,
    MAX_RELEASED_CHIP_EPOCH,
    chip_epoch_transition_admissible,
)
from prism_core.obligations import contract_items
from prism_core.plan import PLAN_PATH

from . import approval, personal
from .documents import load_json, parse_json, safe_path
from .git_snapshot import Revision, require_external
from .hg2_chip import _hg2_records
from .oracle_amendment_runner import _pub_fingerprint, _sign_bytes, _verify_bytes

EPOCH_TRANSITION_RECORD_SCHEMA = personal.EPOCH_TRANSITION_RECORD_SCHEMA
EPOCH_TRANSITION_BINDING_SCHEMA = 'prism.hg2-epoch-transition/v1'
EPOCH_TRANSITION_FILENAME = personal.EPOCH_TRANSITION_FILENAME
load_active_epoch_transition = personal.load_active_epoch_transition


def _extract_formal_obligations(
    prior_plan: dict[str, Any],
    hg1_manifest: dict[str, Any],
    layer0: dict[str, Any],
) -> list[dict[str, Any]]:
    ob_results = ((layer0.get('review_evidence') or {}).get('obligation_results') or {})
    by_id: dict[str, dict[str, Any]] = {}
    raw_dc = prior_plan.get('design_contract')
    dc: dict[str, Any] = raw_dc if isinstance(raw_dc, dict) else {}
    for item in contract_items(dc):
        oid = str(item.get('obligation_id') or '')
        if not oid:
            continue
        by_id[oid] = {
            'obligation_id': oid,
            'node': str(item.get('node') or ''),
            'check': str(item.get('check') or ''),
            'summary': str(item.get('summary') or item.get('description') or ''),
            'source': 'design_contract.obligations',
            'prior_status': 'closed' if ob_results.get(oid) == 'closed' else 'unclosed',
        }
    for item in hg1_manifest.get('hg2_closure_items') or []:
        if not isinstance(item, dict):
            continue
        oid = str(item.get('obligation_id') or item.get('id') or '')
        if not oid or oid in by_id:
            continue
        by_id[oid] = {
            'obligation_id': oid,
            'node': str(item.get('node') or ''),
            'check': str(item.get('check') or ''),
            'summary': str(item.get('summary') or ''),
            'source': 'hg1_manifest.hg2_closure_items',
            'prior_status': 'closed' if ob_results.get(oid) == 'closed' else 'unclosed',
        }
    return [by_id[k] for k in sorted(by_id)]


def build_epoch_handoff(
    *,
    repo_id: int,
    prior_frozen_commit: str,
    prior_plan: dict[str, Any],
    prior_contract: dict[str, Any],
    hg1_manifest: dict[str, Any],
    layer0: dict[str, Any],
    audit: dict[str, Any],
    ballot: dict[str, Any],
    evidence_graph: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the 6-category read-only handoff packet from the 4 authoritative Epoch 1 records."""
    ballot_sha = digest(ballot)
    manifest_sha = str(ballot.get('subject', {}).get('hg2_manifest_sha256') or '')
    raw_dc = prior_plan.get('design_contract')
    dc: dict[str, Any] = raw_dc if isinstance(raw_dc, dict) else {}

    formal_obligations = _extract_formal_obligations(prior_plan, hg1_manifest, layer0)

    accepted_waivers = sorted(
        {str(w) for w in (ballot.get('accepted_waiver_ids') or []) if str(w)}
        | {str(w) for w in (layer0.get('stage_waiver_ids') or []) if str(w)}
    )

    major_objections: list[dict[str, Any]] = []
    for item in hg1_manifest.get('review_dissent') or []:
        if isinstance(item, dict):
            major_objections.append({
                'source': 'epoch1_hg1_review_dissent',
                'id': str(item.get('id') or ''),
                'state': str(item.get('state') or ''),
                'summary': str(item.get('summary') or item.get('category') or ''),
            })
    for finding in audit.get('findings') or []:
        if isinstance(finding, dict) and finding.get('severity') in ('P0', 'P1'):
            major_objections.append({
                'source': f'epoch1_hg2_{finding["severity"]}',
                'id': str(finding.get('id') or ''),
                'node': str(finding.get('node') or ''),
                'category': str(finding.get('category') or ''),
                'summary': str(finding.get('summary') or ''),
                'evidence_ref': str(finding.get('evidence_ref') or ''),
            })
    if isinstance(evidence_graph, dict):
        for node in evidence_graph.get('nodes') or []:
            if isinstance(node, dict) and node.get('kind') == 'Risk':
                rc = str((node.get('attrs') or {}).get('risk_class') or '')
                if rc == 'HARD_BLOCKER':
                    major_objections.append({
                        'source': 'epoch1_evidence_graph_hard_blocker',
                        'id': str((node.get('attrs') or {}).get('code') or node.get('id') or ''),
                        'scope': str(node.get('scope') or ''),
                        'summary': str(node.get('summary') or ''),
                    })

    owner_assumptions = [
        dict(x) for x in (hg1_manifest.get('owner_assumptions') or []) if isinstance(x, dict)
    ]
    for blk in layer0.get('hard_blockers') or []:
        btxt = str(blk)
        if btxt.startswith('assumption_violated_stale_work:'):
            owner_assumptions.append({'source': 'epoch1_measured_violation', 'summary': btxt[:200]})

    ai_advisories: list[dict[str, Any]] = []
    for item in hg1_manifest.get('unconfirmed_items') or []:
        if isinstance(item, dict):
            ai_advisories.append({'source': 'epoch1_hg1_unconfirmed_item', 'summary': str(item.get('summary') or '')})
    for item in hg1_manifest.get('advisories') or []:
        if isinstance(item, dict):
            ai_advisories.append({'source': 'epoch1_hg1_advisory', 'summary': str(item.get('summary') or '')})
    for finding in audit.get('findings') or []:
        if isinstance(finding, dict) and finding.get('severity') == 'P2':
            ai_advisories.append({
                'source': 'epoch1_hg2_P2',
                'id': str(finding.get('id') or ''),
                'summary': str(finding.get('summary') or ''),
            })

    handoff = {
        'schema': EPOCH_HANDOFF_SCHEMA,
        'repository_id': int(repo_id),
        'from_epoch': 1,
        'to_epoch': 2,
        'transition_decision': str(ballot.get('decision') or ''),
        'source_ballot_sha256': ballot_sha,
        'source_manifest_sha256': manifest_sha,
        'prior_frozen_commit': commit_sha(prior_frozen_commit),
        'prior_plan_sha256': digest(prior_plan),
        'prior_contract_sha256': digest(prior_contract),
        'prior_requirements_digest': digest(dc.get('requirements') or {}),
        'prior_pdk': prior_contract.get('pdk'),
        'formal_obligations': formal_obligations,
        'accepted_waivers': accepted_waivers,
        'major_objections': major_objections,
        'prior_owner_assumptions': owner_assumptions,
        'ai_advisories': ai_advisories,
        'prior_measurements_reference_only': True,
        'can_release': False,
        'can_tapeout': False,
    }
    canonical(handoff)
    return handoff


def _build_transition_event_row(
    *,
    owner: dict[str, Any],
    prior_vote: dict[str, Any],
    prior_freeze_sha256: str,
    hg2_rec: dict[str, Any],
    now: int,
) -> dict[str, Any]:
    ballot = hg2_rec['ballot']
    ballot_sha = digest(ballot)
    eff_now = max(int(prior_vote['issued_at']), int(now))
    vote = {
        'schema': 'prism.personal-hg1/v1',
        'decision': 'EpochTransition',
        'issued_at': eff_now,
        'sequence': int(prior_vote['sequence']) + 1,
        'previous': digest(prior_vote),
        'repository_id': int(owner['repo_id']),
        'from_epoch': 1,
        'to_epoch': 2,
        'hg2_sequence': int(ballot['sequence']),
        'hg2_ballot_sha256': ballot_sha,
        'retired_freeze_sha256': prior_freeze_sha256,
    }
    binding = {
        'schema': EPOCH_TRANSITION_BINDING_SCHEMA,
        'owner_sha256': digest(owner),
        'nonce': digest({'schema': EPOCH_TRANSITION_BINDING_SCHEMA, 'ballot_sha256': ballot_sha}),
        'checkpoint_sha256': None,
        'brief_sha256': None,
        'display_sha256': ballot_sha,
        'hg2_auth_mode': hg2_rec['auth_mode'],
        'hg2_ballot': ballot,
        'hg2_proof': hg2_rec['proof'],
    }
    return {
        'response': {'signed': vote, 'binding': binding},
        'recorded_at': eff_now,
        'checkpoint': None,
    }


def _sign_transition_cert(
    *,
    amendments_folder: Path,
    prior_plan: dict[str, Any],
    repo_id: int,
    prior_frozen_commit: str,
    ballot_sha: str,
    manifest_sha: str,
    now: int,
) -> dict[str, Any]:
    dist = ((prior_plan.get('design_contract') or {}).get('distribution') or {})
    expected_signer = hex_digest(dist.get('signer_sha256'), 'verification signer')
    key_path = safe_path(amendments_folder, 'oracle-amendment-signer')
    pub_path = safe_path(amendments_folder, 'oracle-amendment-signer.pub')
    if not key_path.is_file() or not pub_path.is_file():
        raise ValueError('amendments folder missing oracle-amendment-signer keypair for transition certificate')
    public = ' '.join(pub_path.read_text(encoding='ascii').split()[:2])
    if _pub_fingerprint(public) != expected_signer:
        raise ValueError('transition certificate signer differs from Epoch 1 distribution signer')
    cert = {
        'schema': EPOCH_TRANSITION_CERT_SCHEMA,
        'repository_id': int(repo_id),
        'from_epoch': 1,
        'to_epoch': 2,
        'retired_frozen_commit': commit_sha(prior_frozen_commit),
        'retired_plan_sha256': digest(prior_plan),
        'parent_hg2_ballot_sha256': ballot_sha,
        'parent_hg2_manifest_sha256': manifest_sha,
        'issued_at': int(now),
    }
    sig = _sign_bytes(key_path, canonical(cert))
    _verify_bytes(public, canonical(cert), sig)
    return {'record': cert, 'public_key': public, 'signature': sig}


def _write_external_json(root: Path, out_path: Path, payload: dict[str, Any]) -> None:
    require_external(root, out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f'.{out_path.name}.tmp.{os.getpid()}')
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o644), 'wb') as stream:
        stream.write(canonical(payload) + b'\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, out_path)


def run_epoch_transition(
    root: Path,
    repo_id: int,
    *,
    hg1_manifest_path: Path,
    layer0_path: Path,
    audit_path: Path,
    evidence_graph_path: Path | None = None,
    amendments_folder: Path | None = None,
    handoff_out: Path | None = None,
    transition_cert_out: Path | None = None,
    now_override: int | None = None,
) -> dict[str, Any]:
    """Commit/resume the Epoch 1 -> 2 transition under the exclusive Personal lock.

    Order guarantees crash-resumability without ever reviving Epoch 1 authority (E2-12, E2-25, E2-30):
    1. Validate signed HG2 NextEpoch/EarlyPivot ballot and Epoch 1 Freeze record.
    2. Persist `epoch-transition-00000002.json` (immutable intent record).
    3. Append `event-<N>.json` (`decision="EpochTransition"`) retiring Epoch 1 Freeze (phase -> clear).
    4. Invalidate exported Worker `freeze-attestation.json` files & update Gate-signed revocation list.
    5. Export read-only `epoch_handoff.json` and optional owner-signed public `epoch_transition.json`.
    """
    root_path = root.resolve(strict=True)
    for p in (hg1_manifest_path, layer0_path, audit_path):
        require_external(root_path, p)
    if evidence_graph_path is not None:
        require_external(root_path, evidence_graph_path)
    if amendments_folder is not None:
        require_external(root_path, amendments_folder)

    hg1_manifest = load_json(hg1_manifest_path)
    layer0 = load_json(layer0_path)
    audit = load_json(audit_path)
    evidence_graph = load_json(evidence_graph_path) if evidence_graph_path is not None else None
    now = int(time()) if now_override is None else int(now_override)

    with personal.locked(root_path, repo_id, mode='chip') as (folder, owner):
        if owner['schema'] not in hg1.MODES:
            raise ValueError('legacy Ed25519 history is read-only')
        hg2_records = _hg2_records(folder, owner)
        if not hg2_records:
            raise ValueError('no signed Epoch 1 HG2 decision found; cannot transition to Epoch 2')
        latest_hg2 = hg2_records[-1]
        ballot = latest_hg2['ballot']
        if ballot.get('effect') != 'NextEpoch' or ballot.get('decision') not in ('SCRAP_AND_REBUILD', 'ECO_ROLLBACK_TO_HG1'):
            raise ValueError(f'latest HG2 decision ({ballot.get("decision")!r}) does not authorize Epoch 2 transition')
        ballot_sha = digest(ballot)
        subject = ballot['subject']
        if digest(layer0) != subject.get('layer0_sha256') or digest(audit) != subject.get('audit_sha256'):
            raise ValueError('layer0 or audit differs from signed Epoch 1 HG2 ballot subject')

        prior_frozen_commit = commit_sha(subject['hg1_merged_sha'])
        prior_files = Revision.at(root_path, prior_frozen_commit).read_head()
        prior_plan = parse_json(prior_files[PLAN_PATH])
        prior_contract = parse_json(prior_files['governance/contract.json'])
        from_epoch = int(prior_plan.get('epoch', 1))
        to_epoch = from_epoch + 1

        if from_epoch != 1 or to_epoch != MAX_RELEASED_CHIP_EPOCH:
            raise ValueError(
                f'PND-MACRO-EPOCH: chip transition {from_epoch} -> {to_epoch} is not released '
                f'(only 1 -> {MAX_RELEASED_CHIP_EPOCH} is permitted)'
            )

        tr_path = safe_path(folder, EPOCH_TRANSITION_FILENAME)
        existing_tr = load_json(tr_path) if tr_path.is_file() else None
        last_hg1, _, phase = personal.history(folder, owner)
        if last_hg1 is None:
            raise ValueError('no Epoch 1 HG1 approval found in Personal ledger')
        prior_vote = last_hg1['response']['signed']

        resumed = False
        if existing_tr is not None:
            if existing_tr.get('hg2_ballot_sha256') != ballot_sha:
                raise ValueError('duplicate or conflicting Epoch 2 transition already committed')
            if prior_vote.get('decision') == 'EpochTransition' and prior_vote.get('hg2_ballot_sha256') == ballot_sha:
                resumed = True
            elif prior_vote.get('decision') == 'Approve' and int(prior_vote.get('sequence', -1)) != int(existing_tr.get('retired_hg1_sequence', -2)):
                raise ValueError('duplicate Epoch 2 transition refused: Epoch 2 Freeze is already active')
            elif prior_vote.get('decision') != 'Approve':
                raise ValueError('duplicate Epoch 2 transition refused after ledger moved past Epoch 1 approval')
            else:
                resumed = True
        else:
            if prior_vote.get('decision') != 'Approve':
                raise ValueError('cannot transition without an active Epoch 1 Approve record')

        parent_ok = (
            ballot.get('effect') == 'NextEpoch'
            and ballot.get('decision') in ('SCRAP_AND_REBUILD', 'ECO_ROLLBACK_TO_HG1')
        )
        prior_retired_ok = (
            prior_vote.get('decision') == 'Approve'
            or (prior_vote.get('decision') == 'EpochTransition' and prior_vote.get('hg2_ballot_sha256') == ballot_sha)
        )
        obligations_ok = isinstance(audit, dict) and isinstance(layer0, dict)
        dup_flag = existing_tr is not None and not resumed
        if not chip_epoch_transition_admissible(
            from_epoch=from_epoch,
            to_epoch=to_epoch,
            parent_next_epoch=parent_ok,
            prior_retired=prior_retired_ok,
            obligations_accounted=obligations_ok,
            duplicate_transition=dup_flag,
        ):
            raise ValueError('PND-MACRO-EPOCH: transition denied by Epoch policy kernel')

        if existing_tr is not None:
            prior_freeze_sha256 = str(existing_tr['retired_freeze_sha256'])
            handoff = dict(existing_tr['handoff'])
            retired_hg1_seq = int(existing_tr['retired_hg1_sequence'])
        else:
            retired_hg1_seq = int(prior_vote['sequence'])
            freeze_anchor = approval.verify_oracle_freeze_locked(folder, owner, prior_frozen_commit, work_id=None)
            if freeze_anchor.get('hg1_manifest_sha256') and freeze_anchor['hg1_manifest_sha256'] != digest(hg1_manifest):
                raise ValueError('hg1_manifest.json disagrees with Epoch 1 Freeze record')
            prior_freeze_sha256 = digest(freeze_anchor)
            if prior_freeze_sha256 != subject.get('hg1_freeze_sha256'):
                raise ValueError('Epoch 1 Freeze record disagrees with signed HG2 ballot subject')
            handoff = build_epoch_handoff(
                repo_id=repo_id,
                prior_frozen_commit=prior_frozen_commit,
                prior_plan=prior_plan,
                prior_contract=prior_contract,
                hg1_manifest=hg1_manifest,
                layer0=layer0,
                audit=audit,
                ballot=ballot,
                evidence_graph=evidence_graph,
            )
            tr_record = {
                'schema': EPOCH_TRANSITION_RECORD_SCHEMA,
                'repository_id': int(repo_id),
                'from_epoch': from_epoch,
                'to_epoch': to_epoch,
                'hg2_sequence': int(ballot['sequence']),
                'hg2_ballot_sha256': ballot_sha,
                'hg2_manifest_sha256': str(subject['hg2_manifest_sha256']),
                'retired_hg1_sequence': retired_hg1_seq,
                'retired_frozen_commit': prior_frozen_commit,
                'retired_freeze_sha256': prior_freeze_sha256,
                'transition_recorded_at': int(now),
                'handoff': handoff,
            }
            personal.store(tr_path, tr_record)

        # Step 3: Append EpochTransition event retiring Epoch 1 Freeze (distinct from Revoke).
        if prior_vote.get('decision') == 'Approve':
            row = _build_transition_event_row(
                owner=owner,
                prior_vote=prior_vote,
                prior_freeze_sha256=prior_freeze_sha256,
                hg2_rec=latest_hg2,
                now=personal.receipt_time(prior_vote['issued_at'], lambda: now),
            )
            _, _, phase = personal.history(folder, owner, candidate=row)
            ev_seq = int(row['response']['signed']['sequence'])
            personal.store(safe_path(folder, f'event-{ev_seq:08d}.json'), row)
        else:
            ev_seq = int(prior_vote['sequence'])

        # Step 4: Idempotently revoke all exported Worker freeze attestations & update Gate-signed revocation list.
        revoked_paths = approval.invalidate_freeze_attestations(folder)

        # Step 5: Export read-only handoff & optional owner-signed public transition certificate.
        if handoff_out is not None:
            _write_external_json(root_path, handoff_out, handoff)
        cert_exported = False
        if transition_cert_out is not None:
            if amendments_folder is None:
                raise ValueError('--transition-cert-out requires --amendments-folder with oracle-amendment-signer')
            cert_env = _sign_transition_cert(
                amendments_folder=amendments_folder,
                prior_plan=prior_plan,
                repo_id=repo_id,
                prior_frozen_commit=prior_frozen_commit,
                ballot_sha=ballot_sha,
                manifest_sha=str(subject['hg2_manifest_sha256']),
                now=now,
            )
            _write_external_json(root_path, transition_cert_out, cert_env)
            cert_exported = True

        return {
            'status': 'epoch_transition_resumed' if resumed else 'epoch_transition_committed',
            'from_epoch': from_epoch,
            'to_epoch': to_epoch,
            'ledger_phase': phase,
            'transition_event_sequence': ev_seq,
            'retired_hg1_sequence': retired_hg1_seq,
            'retired_frozen_commit': prior_frozen_commit,
            'hg2_ballot_sha256': ballot_sha,
            'handoff_sha256': digest(handoff),
            'revoked_attestations': len(revoked_paths),
            'transition_cert_exported': cert_exported,
            'prior_records_preserved': True,
            'work_released': False,
            'can_tapeout': False,
        }
