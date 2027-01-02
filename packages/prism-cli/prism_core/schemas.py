"""Canonical Proof-Bound Structured Output Registry and Two-Stage Validator.

Localizes Oh-My-Pi's `structured-subagent` / `submit_result` / `--output-schema` architecture
for PRISM's zero-trust Mixed-Signal IC workflows (zero external dependencies, zero floats):
1. Exports strict LLM-tool-compatible JSON Schemas (`additionalProperties: False`, exact integers)
   for all 12 PRISM agent deliverables across Pre-HG1, Post-HG1 Micro/Meso Loops, HG2, and Macro EDV.
2. Dynamically binds `enum` constraints to a chip's compiled `plan.json` (e.g. restricting Builder
   `work_design_patch` file paths strictly to `write_scope` and Pre-Mortem `mitigation_ref.work`
   to declared `Work` IDs).
3. Performs two-stage validation (`Stage A`: canonical integer + JSON Schema AST; `Stage B`:
   `prism_core` semantic invariants such as cross-vendor Critic independence, `p0_loopholes => REJECT`,
   and executable `mitigation_ref` existence) and generates bounded `repair_instruction` text
   without ever softening a `BLOCK` / `REJECT` / `VETO` verdict.
"""
import re
from typing import Any

from .analysis import AUDIT, EDV, HASH, ID, TEXT, validate_audit
from .canonical import canonical, digest
from .hg2_dossier import FINDING_BASES, RECOMMENDATIONS, SEVERITIES, VERDICTS as HG2_VERDICTS, WAIVER_ASSESSMENTS
from .pre_hg1 import (
    DIMENSION_WEIGHTS,
    INTENT_SCHEMA,
    MITIGATION_REF_KINDS,
    PRE_MORTEM_CATEGORIES,
    _resolve_vendor,
    _validate_planner_blueprint,
    validate_intent_spec,
    verify_pre_mortem_binding,
)

SCHEMA_REGISTRY_VERSION = 'prism.schema-registry/v1'
VALIDATION_SCHEMA = 'prism.structured-validation/v1'

SCHEMA_NAMES = (
    'intent_spec',
    'planner_blueprint',
    'challenger_review',
    'critic_review',
    'oracle_audit_review',
    'pre_hg1_repo_patch',
    'work_design_patch',
    'work_audit',
    'meso_donor_proposal',
    'hg2_reviewer_audit',
    'edv_proposal',
    'edv_ballot',
)


def _obj(props: dict[str, Any], *, required: list[str] | None = None, title: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        'type': 'object',
        'additionalProperties': False,
        'required': list(props.keys()) if required is None else list(required),
        'properties': props,
    }
    if title:
        out['title'] = title
    return out


def _arr(items: dict[str, Any], min_items: int = 0, max_items: int = 64, *, unique: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        'type': 'array',
        'items': items,
        'minItems': min_items,
        'maxItems': max_items,
    }
    if unique:
        out['uniqueItems'] = True
    return out


def _str(min_len: int = 1, max_len: int = 240, *, pattern: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {'type': 'string', 'minLength': min_len, 'maxLength': max_len}
    if pattern:
        out['pattern'] = pattern
    return out


def _int(low: int = -(2**52), high: int = 2**52) -> dict[str, Any]:
    return {'type': 'integer', 'minimum': low, 'maximum': high}


def _pinned_model_schema(alias: str, role_label: str) -> dict[str, Any]:
    cleaned = alias.strip()
    allowed = [cleaned]
    if ':' in cleaned:
        base = cleaned.rsplit(':', 1)[0]
        if base and base not in allowed:
            allowed.append(base)
    return {
        'type': 'string',
        'minLength': 1,
        'maxLength': 120,
        'enum': allowed,
        'description': f'Exact assigned {role_label} model alias from prism.json (use {cleaned!r})',
    }


def export_json_schema(
    schema_name: str,
    *,
    plan: dict[str, Any] | None = None,
    models: dict[str, str] | None = None,
    work_id: str | None = None,
    eligible_donors: list[str] | None = None,
    pinned_reviewer: str | None = None,
) -> dict[str, Any]:
    """Return a strict, canonical JSON Schema for `submit_result` / `--output-schema` subagent calls."""
    if schema_name not in SCHEMA_NAMES:
        raise ValueError(f'unknown PRISM structured schema: {schema_name!r}')

    work_ids = sorted(((plan or {}).get('atomic_gates') or {}).keys()) if isinstance(plan, dict) else []
    from .review_facts import CRITIC_TEXT_LIMIT, gates
    nodes = gates(plan)
    work_or_top_enum = sorted(set(nodes) | {'Top'}) if nodes else None

    if schema_name in ('challenger_review', 'critic_review'):
        dc = plan.get('design_contract') if isinstance(plan, dict) else None
        hg2_props: dict[str, Any] = {
            'id': _str(1, 48),
            'node': _str(1, 64),
            'check': _str(1, 64),
            'summary': _str(1, 240),
            'rationale': _str(1, 240),
        }
        if isinstance(dc, dict):
            dc_reqs = dc.get('requirements')
            if isinstance(dc_reqs, dict) and dc_reqs:
                hg2_props['requirement_id'] = {'type': 'string', 'enum': sorted(dc_reqs.keys())}
            else:
                hg2_props['requirement_id'] = _str(1, 48)
        hg2_item = _obj(
            hg2_props,
            required=['id', 'node', 'check', 'summary', 'rationale'],
        )
        if nodes:
            checks = {name: gate.get('required_checks', []) for name, gate in sorted(nodes.items())}
            hg2_item['description'] = f'Required checks by node (project data only): {checks!r}. Other proposals are advisory.'

    if schema_name == 'intent_spec':
        dim_entry = _obj(
            {
                'clarity_permille': _int(0, 1000),
                'summary': _str(0, 300),
                'open_questions': _arr(
                    {
                        'anyOf': [
                            _str(1, 240),
                            _obj(
                                {
                                    'id': _str(1, 48),
                                    'question': _str(1, 240),
                                    'kind': {'type': 'string', 'enum': ['blocking', 'deferred', 'advisory', 'awaiting_evidence']},
                                    'field': _str(1, 64),
                                    'depends_on': _arr(_str(1, 64), 0, 8),
                                },
                                required=['question', 'kind'],
                            ),
                        ],
                    },
                    0,
                    16,
                ),
                'evidence_basis': _str(0, 240),
            },
            required=['clarity_permille', 'summary', 'open_questions'],
        )
        spec_item = _obj(
            {
                'id': _str(1, 48),
                'block': _str(1, 64),
                'parameter': _str(1, 96),
                'tier': {'type': 'string', 'enum': ['hard', 'target']},
                'direction': {'type': 'string', 'enum': ['min', 'max', 'eq', 'range', 'enum']},
                'comparator': {'type': 'string', 'enum': ['min', 'max', 'eq', 'range', 'enum']},
                'limit_scaled': _int(),
                'min_scaled': _int(),
                'max_scaled': _int(),
                'allowed_values': _arr(_str(1, 64), 1, 32),
                'scale': _int(1, 10**12),
                'limit_text': _str(1, 48),
                'target_text': _str(1, 48),
                'unit': _str(0, 32),
                'conditions': _str(1, 200),
                'measurement': _obj(
                    {
                        'stimulus': _str(1, 240),
                        'measurement_method': _str(1, 240),
                        'acceptance': _str(1, 240),
                        'aggregation': _str(1, 240),
                        'secondary_methods': _arr(_str(1, 240), 0, 8),
                    },
                    required=['stimulus', 'measurement_method', 'acceptance', 'aggregation'],
                ),
                'verification_bindings': _arr(
                    _obj(
                        {
                            'contract_path': _str(1, 120),
                            'feasibility_bound_id': _str(1, 120),
                            'work': _str(1, 64),
                            'check': _str(1, 120),
                            'corner': _str(1, 64),
                        },
                        required=[],
                    ),
                    0,
                    16,
                ),
            },
            required=[
                'id', 'block', 'parameter', 'tier', 'direction',
                'limit_scaled', 'scale', 'limit_text', 'unit', 'conditions',
            ],
        )
        root = _obj(
            {
                'schema': {'type': 'string', 'const': INTENT_SCHEMA},
                'project': _str(1, 120),
                'epoch': _int(1, 10_000),
                'process_pdk': _str(1, 160),
                'summary': _str(1, 300),
                'dimensions': _obj({k: dim_entry for k in DIMENSION_WEIGHTS}),
                'specifications': _arr(spec_item, 1, 64),
                'tradeoff_hierarchy': _obj({
                    'non_negotiable': _arr(_str(1, 240), 1, 24),
                    'acceptable_compromises': _arr(_str(1, 240), 0, 24),
                    'delegated_to_ai': _arr(_str(1, 240), 0, 24),
                    'frozen_at_hg1': _arr(_str(1, 240), 0, 24),
                }),
                'exclusions': _arr(
                    _obj({'id': _str(1, 48), 'scope': _str(1, 64), 'summary': _str(1, 240)}),
                    0,
                    24,
                ),
                'platform': _obj(
                    {
                        'pdk_id': _str(1, 64),
                        'shuttle_id': _str(1, 64),
                        'shuttle_variant': _str(1, 64),
                        'excluded_pdk_ids': _arr(_str(1, 64), 0, 16),
                        'excluded_shuttle_ids': _arr(_str(1, 64), 0, 16),
                        'supply_mv': _int(100, 50_000),
                        'analog_pins_max': _int(0, 1024),
                        'uses_vapwr': {'type': 'boolean'},
                        'def_sha256': HASH,
                        'def_area_um2_scaled': _int(1, 2**52),
                        'def_area_scale': _int(1, 10**12),
                        'adapter_sha256': HASH,
                    },
                    required=['pdk_id'],
                ),
                'evidence_refs': _arr(
                    _obj(
                        {
                            'id': _str(1, 48),
                            'kind': _str(1, 48),
                            'sha256': HASH,
                            'url': _str(1, 300),
                            'commit': _str(1, 64),
                            'summary': _str(1, 240),
                        },
                        required=['id', 'kind', 'sha256'],
                    ),
                    0,
                    64,
                ),
                'interview_policy': _obj(
                    {
                        'max_ambiguity_permille': _int(0, 500),
                        'min_dimension_clarity_permille': _int(100, 1000),
                        'rationale': _str(0, 240),
                    },
                    required=['max_ambiguity_permille', 'min_dimension_clarity_permille'],
                ),
                'interview_skipped': {'type': 'boolean'},
                'scored_by': _obj({
                    'role': _str(1, 48),
                    'agent': _str(1, 120),
                    'independent': {'type': 'boolean'},
                }),
                'decision_provenance': _arr(
                    _obj(
                        {
                            'id': _str(1, 48),
                            'dimension': {'type': 'string', 'enum': [*DIMENSION_WEIGHTS.keys(), 'general']},
                            'source': {'type': 'string', 'enum': ['human', 'ai_recommended', 'delegated']},
                            'answer': _str(1, 300),
                            'question': _str(0, 240),
                            'ts': _str(0, 64),
                        },
                        required=['id', 'dimension', 'source', 'answer'],
                    ),
                    0,
                    128,
                ),
                'eco_context': _obj({
                    'previous_epoch': _int(1, 10_000),
                    'trigger_reason': _str(1, 240),
                    'spec_changes': _arr(_str(1, 240), 1, 24),
                    'stale_works': _arr(_str(1, 64), 0, 32),
                    'reused_works': _arr(_str(1, 64), 0, 32),
                }),
            },
            required=[
                'schema', 'project', 'epoch', 'process_pdk', 'summary',
                'dimensions', 'specifications', 'tradeoff_hierarchy',
            ],
            title='PRISM Stage-1 IntentSpec',
        )

    elif schema_name == 'planner_blueprint':
        work_field: dict[str, Any] = (
            {'type': 'string', 'enum': work_or_top_enum}
            if work_or_top_enum
            else _str(1, 64)
        )
        pair_item: dict[str, Any] = (
            {'type': 'string', 'enum': work_ids}
            if work_ids
            else _str(1, 64)
        )
        root = _obj(
            {
                'principles': _arr(_str(1, 240), 3, 5),
                'decision_drivers': _arr(_str(1, 240), 3, 3),
                'options': _arr(
                    _obj({
                        'option_id': _str(1, 64),
                        'title': _str(1, 140),
                        'pros': _arr(_str(1, 240), 1, 12),
                        'cons': _arr(_str(1, 240), 1, 12),
                        'status': {'type': 'string', 'enum': ['SELECTED', 'RULED_OUT']},
                        'rationale': _str(1, 240),
                    }),
                    1,
                    8,
                ),
                'single_option_physical_rationale': _str(1, 240),
                'adr': _obj({
                    'decision': _str(1, 240),
                    'drivers': _arr(_str(1, 240), 1, 8),
                    'alternatives_considered': _arr(_str(1, 140), 1, 12),
                    'why_chosen': _str(1, 300),
                    'consequences': _arr(_str(1, 240), 1, 12),
                    'follow_ups': _arr(_str(1, 240), 0, 12),
                }),
                'meso_slack_plan': _arr(
                    _obj({
                        'pair': _arr(pair_item, 2, 2, unique=True),
                        'axes': _arr(_str(1, 64), 1, 8, unique=True),
                        'rationale': _str(1, 240),
                    }),
                    0,
                    16,
                ),
                'plot_plan': _arr(
                    _obj({
                        'plot_id': _str(1, 64),
                        'title': _str(1, 140),
                        'kind': _str(1, 48),
                        'x_axis': _str(1, 80),
                        'y_axis': _str(1, 80),
                        'sweeps_planned': _int(1, 1_000_000),
                        'spec_limit_overlay': _str(1, 160),
                    }),
                    1,
                    24,
                ),
                'planned_coverage': _arr(
                    _obj({
                        'test_id': _str(1, 64),
                        'test': _str(1, 120),
                        'work': work_field,
                        'planned': _int(1, 10_000_000),
                        'require_dut_sha256': {'type': 'boolean'},
                        'note': _str(0, 200),
                    }),
                    1,
                    32,
                ),
                'pre_mortem': _arr(
                    _obj(
                        {
                            'id': _str(1, 48),
                            'category': {'type': 'string', 'enum': list(PRE_MORTEM_CATEGORIES)},
                            'scenario': _str(1, 240),
                            'impact': _str(1, 200),
                            'mitigation_summary': _str(1, 240),
                            'mitigation_ref': _obj({
                                'kind': {'type': 'string', 'enum': list(MITIGATION_REF_KINDS)},
                                'work': work_field,
                                'target': _str(1, 96),
                            }),
                            'promoted_from_guard_id': _str(1, 64),
                        },
                        required=['id', 'category', 'scenario', 'impact', 'mitigation_summary', 'mitigation_ref'],
                    ),
                    0,
                    24,
                ),
                'assumptions_and_exclusions': _arr(
                    _obj({
                        'id': _str(1, 48),
                        'scope': _str(1, 64),
                        'summary': _str(1, 240),
                        'accepted_at_hg1': {'type': 'boolean', 'description': (
                        'Both flags false requests owner judgment at HG1. Never infer human acceptance or change flags to imply it.')},
                        'must_verify_in_work': {'type': 'boolean'},
                    }),
                    0,
                    24,
                ),
            },
            required=[
                'principles', 'decision_drivers', 'options', 'adr',
                'meso_slack_plan', 'plot_plan', 'planned_coverage',
                'pre_mortem', 'assumptions_and_exclusions',
            ],
            title='PRISM Stage-2 Ralplan PlannerBlueprint',
        )

    elif schema_name == 'challenger_review':
        ch_model_field: dict[str, Any] = _str(1, 120)
        if isinstance(models, dict):
            ch_alias = str(models.get('prism-challenger') or models.get('prism-architect') or '').strip()
            if ch_alias and _resolve_vendor(ch_alias):
                ch_model_field = _pinned_model_schema(ch_alias, 'challenger')

        root = _obj(
            {
                'model': ch_model_field,
                'snapshot_sha256': HASH,
                'verdict': {'type': 'string', 'enum': ['PASS', 'REVISE']},
                'requires_repo_edit': {'type': 'boolean'},
                'steelman_summary': _str(1, 600),
                'work_convergence_ok': {'type': 'boolean'},
                'concerns': _arr(_str(1, 480), 0, 16),
                'kickoff_blockers': _arr(_str(1, 480), 0, 16),
                'blueprint_revisions': _arr(_str(1, 480), 0, 16),
                'hg2_closure_items': _arr(hg2_item, 0, 32),
                'unconfirmed_items': _arr(_str(1, 480), 0, 32),
                'prior_issue_reviews': _arr(_obj({
                    'issue_id': _str(1, 48),
                    'disposition': {'type': 'string', 'enum': ['resolved', 'unresolved', 'needs_human']},
                    'evidence_ref': _str(1, 256),
                    'reason': _str(1, 600),
                }), 0, 24),
            },
            required=[
                'model', 'snapshot_sha256', 'verdict', 'requires_repo_edit',
                'steelman_summary', 'work_convergence_ok', 'concerns',
            ],
            title='PRISM Stage-2 ChallengerReview',
        )

    elif schema_name == 'critic_review':
        finding = _obj({'id': _str(1, 48), 'scope': _str(1, 64), 'summary': _str(1, 480)})
        major = _obj({**finding['properties'], 'summary': _str(1, CRITIC_TEXT_LIMIT),
                      'evidence_ref': {**_str(1, 256), 'description': (
                          'Cite input locations, e.g. /measured/negative_coverage/0/failed or '
                          'oracle_audit_review.findings[ORC-02]. Separate paths with a semicolon.')}},
                     required=['id', 'scope', 'summary'])
        cr_model_field: dict[str, Any] = _str(1, 120)
        if isinstance(models, dict):
            rev_alias = str(models.get('prism-reviewer') or '').strip()
            rev_v = _resolve_vendor(rev_alias)
            arch_v = _resolve_vendor(str(models.get('prism-architect') or ''))
            bld_v = _resolve_vendor(str(models.get('prism-builder') or ''))
            if rev_alias and rev_v and rev_v not in (arch_v, bld_v):
                cr_model_field = _pinned_model_schema(rev_alias, 'reviewer')

        root = _obj(
            {
                'model': cr_model_field,
                'snapshot_sha256': HASH,
                'verdict': {'type': 'string', 'enum': ['APPROVE', 'REJECT']},
                'requires_repo_edit': {'type': 'boolean'},
                'p0_loopholes': _arr(major, 0, 24),
                'prior_issue_reviews': _arr(_obj({
                    'issue_id': _str(1, 48),
                    'disposition': {'type': 'string', 'enum': ['resolved', 'unresolved', 'needs_human']},
                    'evidence_ref': _str(1, 256),
                    'reason': _str(1, 600),
                }), 0, 24),
                'p1_findings': _arr(finding, 0, 24),
                'hg2_closure_items': _arr(hg2_item, 0, 32),
                'unconfirmed_items': _arr(_str(1, 480), 0, 32),
                'macro_guards_verified': {'type': 'boolean'},
                'rationale': _str(1, CRITIC_TEXT_LIMIT),
            },
            required=[
                'model', 'snapshot_sha256', 'verdict', 'requires_repo_edit',
                'p0_loopholes', 'p1_findings', 'macro_guards_verified', 'rationale',
            ],
            title='PRISM Stage-2 Cross-Vendor CriticReview',
        )

    elif schema_name == 'oracle_audit_review':
        audit_finding = _obj({
            'id': _str(1, 48),
            'severity': {'type': 'string', 'enum': ['P0', 'P1', 'P2']},
            'target_file': _str(1, 220, pattern=r'^verify/[A-Za-z0-9_./-]+$'),
            'loophole': _str(1, 480),
            'required_bad_fixture': _str(1, 480),
        })
        oa_model_field: dict[str, Any] = _str(1, 120)
        if isinstance(models, dict):
            rev_alias = str(models.get('prism-reviewer') or '').strip()
            rev_v = _resolve_vendor(rev_alias)
            arch_v = _resolve_vendor(str(models.get('prism-architect') or ''))
            bld_v = _resolve_vendor(str(models.get('prism-builder') or ''))
            if rev_alias and rev_v and rev_v not in (arch_v, bld_v):
                oa_model_field = _pinned_model_schema(rev_alias, 'reviewer')
        root = _obj(
            {
                'model': oa_model_field,
                'snapshot_sha256': HASH,
                'verify_tree_sha256': HASH,
                'verdict': {'type': 'string', 'enum': ['PASS', 'FINDINGS']},
                'findings': _arr(audit_finding, 0, 24),
                'adversarial_checks_summary': _str(1, 600),
                'rationale': _str(1, 600),
            },
            title='PRISM Stage-2 Cross-Vendor OracleAuditReview (A-2)',
        )

    elif schema_name == 'pre_hg1_repo_patch':
        root = _obj(
            {
                'finding_id': _str(1, 64),
                'files': _arr(
                    _obj({
                        'path': _str(1, 220, pattern=r'^(governance|verify)/[A-Za-z0-9_./-]+$'),
                        'content': _str(0, 131072),
                    }),
                    0,
                    16,
                ),
                'edits': _arr(
                    _obj({
                        'path': _str(1, 220, pattern=r'^(governance|verify)/[A-Za-z0-9_./-]+$'),
                        'target': _str(1, 32768),
                        'replacement': _str(0, 32768),
                    }),
                    0,
                    32,
                ),
                'commit_message': _str(1, 160),
                'handoff': _obj({
                    'done': _arr(_str(1, 240), 0, 12),
                    'remaining': _arr(_str(1, 240), 0, 12),
                    'next': _str(1, 240),
                    'completed': {'type': 'boolean'},
                }),
                'rationale': _str(1, 300),
            },
            required=['finding_id', 'commit_message', 'handoff', 'rationale'],
            title='PRISM Pre-HG1 Scoped Governance/Verify Repair Patch (V-17/J-07)',
        )

    elif schema_name == 'work_design_patch':
        allowed_paths: list[str] = []
        if isinstance(plan, dict) and work_id and work_id in (plan.get('subagent_tasks') or {}):
            allowed_paths = list(plan['subagent_tasks'][work_id]['write_scope'])
        path_schema: dict[str, Any] = (
            {'type': 'string', 'enum': allowed_paths}
            if allowed_paths
            else _str(
                1,
                180,
                pattern=r'^workspace/cells/W_[A-Za-z0-9_]+/[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*$',
            )
        )
        work_const: dict[str, Any] = (
            {'type': 'string', 'const': work_id}
            if work_id
            else _str(3, 64, pattern=r'^W_[A-Za-z0-9_]+$')
        )
        root = _obj(
            {
                'work': work_const,
                'files': _arr(
                    _obj({
                        'path': path_schema,
                        'content': _str(1, 131072),
                    }),
                    1,
                    16,
                ),
                'rationale': TEXT,
            },
            title='PRISM Scoped Builder Design Patch',
        )

    elif schema_name == 'work_audit':
        work_const_wa: dict[str, Any] = (
            {'type': 'string', 'const': work_id}
            if work_id
            else _str(3, 64, pattern=r'^W_[A-Za-z0-9_]+$')
        )
        wa_rev_field: dict[str, Any] = _str(1, 120)
        if isinstance(models, dict):
            rev_alias = str(models.get('prism-reviewer') or '').strip()
            rev_v = _resolve_vendor(rev_alias)
            arch_v = _resolve_vendor(str(models.get('prism-architect') or ''))
            bld_v = _resolve_vendor(str(models.get('prism-builder') or ''))
            if rev_alias and rev_v and rev_v not in (arch_v, bld_v):
                wa_rev_field = _pinned_model_schema(rev_alias, 'reviewer')
        root = _obj(
            {
                'schema': {'type': 'string', 'const': 'prism.work-audit/v1'},
                'work': work_const_wa,
                'candidate_commit': _str(40, 40, pattern=r'^[a-f0-9]{40}$'),
                'reviewer_model': wa_rev_field,
                'verdict': {'type': 'string', 'enum': ['PASS', 'WARN', 'VETO']},
                'failure_scenarios': _arr(_str(1, 240), 1, 8),
                'blind_spot': _str(1, 240),
                'assertion': _str(1, 240),
                'rationale': _str(1, 300),
            },
            title='PRISM Chip Work Atomic Gate Audit',
        )

    elif schema_name == 'meso_donor_proposal':
        donor_schema: dict[str, Any]
        if eligible_donors:
            donor_schema = {'anyOf': [{'type': 'string', 'enum': sorted(set(eligible_donors))}, {'type': 'null'}]}
        else:
            donor_schema = {'anyOf': [ID, {'type': 'null'}]}
        root = _obj(
            {
                'donor': donor_schema,
                'reason': TEXT,
            },
            title='PRISM Meso Level-1 Donor Proposal',
        )

    elif schema_name == 'hg2_reviewer_audit':
        finding_item = _obj(
            {
                'id': _str(1, 32),
                'severity': {'type': 'string', 'enum': list(SEVERITIES)},
                'basis': {
                    'type': 'string',
                    'enum': list(FINDING_BASES),
                    'description': 'Whether backed by a concrete violation ("counterexample") or omitted source/data ("insufficient_evidence").',
                },
                'node': _str(1, 64),
                'category': _str(1, 64),
                'evidence_ref': {
                    **_str(1, 120),
                    'description': 'Concrete Layer-0 check, measurement file, or disclosed source supporting this finding.',
                },
                'summary': _str(1, 240),
                'waiver_id': {
                    'anyOf': [_str(1, 32), {'type': 'null'}],
                    'description': 'Null when unwaived; otherwise an exact ID declared in waivers[].id (never "X" or "KEEP").',
                },
            },
            required=['id', 'severity', 'basis', 'node', 'category', 'evidence_ref', 'summary', 'waiver_id'],
        )
        waiver_item = _obj(
            {
                'id': _str(1, 32),
                'source': _str(1, 64),
                'rule': _str(1, 240),
                'impact': _str(1, 240),
                'reviewer_assessment': {'type': 'string', 'enum': list(WAIVER_ASSESSMENTS)},
            },
        )
        hg2_rev_field: dict[str, Any] = _str(1, 120)
        if isinstance(models, dict):
            rev_alias = str(models.get('prism-reviewer') or '').strip()
            rev_v = _resolve_vendor(rev_alias)
            arch_v = _resolve_vendor(str(models.get('prism-architect') or ''))
            bld_v = _resolve_vendor(str(models.get('prism-builder') or ''))
            if rev_alias and rev_v and rev_v not in (arch_v, bld_v):
                hg2_rev_field = _pinned_model_schema(rev_alias, 'reviewer')
        elif isinstance(pinned_reviewer, str) and pinned_reviewer.strip():
            hg2_rev_field = _pinned_model_schema(pinned_reviewer.strip(), 'reviewer')
        root = _obj(
            {
                'schema': {'type': 'string', 'const': 'prism.hg2-reviewer-audit/v1'},
                'candidate_id': _str(1, 64, pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$'),
                'reviewer_model': hg2_rev_field,
                'verdict': {'type': 'string', 'enum': list(HG2_VERDICTS)},
                'integrity_checks': {
                    **_obj({
                        'hg1_oracle_intact': {'type': 'boolean'},
                        'test_conditions_valid': {'type': 'boolean'},
                        'physical_sanity_ok': {'type': 'boolean'},
                        'no_margin_cliff': {'type': 'boolean'},
                    }),
                    'description': 'Boolean integrity checks; every false check requires at least one supporting finding ID in integrity_finding_ids.',
                },
                'integrity_finding_ids': {
                    **_obj({
                        key: _arr(_str(1, 32), 0, 32, unique=True) for key in
                        ('hg1_oracle_intact', 'test_conditions_valid', 'physical_sanity_ok', 'no_margin_cliff')
                    }, required=[]),
                    'description': 'Map each false integrity check to one or more findings[].id with evidence_ref; true checks may omit the key, use [], or list valid finding IDs.',
                },
                'findings': _arr(finding_item, 0, 32),
                'waivers': {
                    **_arr(waiver_item, 0, 16),
                    'description': 'Explicit waiver proposals referenced by findings[].waiver_id; empty array when no waiver is proposed.',
                },
                'recommendation': {'type': 'string', 'enum': list(RECOMMENDATIONS)},
                'rationale': {
                    **_str(1, 300),
                    'description': 'Concrete engineering rationale for the verdict (never placeholder text).',
                },
            },
            required=['schema', 'candidate_id', 'reviewer_model', 'verdict', 'integrity_checks', 'findings',
                      'waivers', 'recommendation', 'rationale'],
            title='PRISM Layer-1 HG2 Reviewer Audit',
        )

    elif schema_name == 'edv_proposal':
        root = {'title': 'PRISM Macro EDV Proposal', **EDV['proposal']}

    else:  # 'edv_ballot'
        root = {'title': 'PRISM Macro EDV Ballot', **EDV['verify']}

    out = {'$schema': 'https://json-schema.org/draft/2020-12/schema', **root}
    canonical(out)
    return out


def validate_schema_instance(schema: dict[str, Any], instance: Any, path: str = '$') -> list[dict[str, str]]:
    """Zero-dependency validator for PRISM's strict JSON Schema subset."""
    errors: list[dict[str, str]] = []

    if 'anyOf' in schema:
        branches = schema['anyOf']
        if not any(len(validate_schema_instance(br, instance, path)) == 0 for br in branches):
            errors.append({'path': path, 'code': 'any_of_mismatch', 'message': 'value did not match any allowed schema branch'})
        return errors

    if 'const' in schema and instance != schema['const']:
        errors.append({'path': path, 'code': 'const_mismatch', 'message': f'expected exact value {schema["const"]!r}'})
        return errors

    if 'enum' in schema and instance not in schema['enum']:
        if isinstance(instance, str):
            if 'minLength' in schema and len(instance) < schema['minLength']:
                errors.append({'path': path, 'code': 'min_length', 'message': f'string shorter than {schema["minLength"]}'})
                return errors
            if 'maxLength' in schema and len(instance) > schema['maxLength']:
                errors.append({'path': path, 'code': 'max_length', 'message': f'string longer than {schema["maxLength"]}'})
                return errors
        errors.append({'path': path, 'code': 'enum_mismatch', 'message': f'expected one of {schema["enum"]}'})
        return errors

    expected_type = schema.get('type')
    if expected_type == 'null':
        if instance is not None:
            errors.append({'path': path, 'code': 'type_error', 'message': 'expected null'})
        return errors

    if expected_type == 'boolean':
        if type(instance) is not bool:
            errors.append({'path': path, 'code': 'type_error', 'message': 'expected boolean'})
        return errors

    if expected_type == 'integer':
        if type(instance) is not int:
            msg = 'floating-point numbers are forbidden; use exact integer' if isinstance(instance, float) else 'expected integer'
            errors.append({'path': path, 'code': 'type_error', 'message': msg})
            return errors
        if 'minimum' in schema and instance < schema['minimum']:
            errors.append({'path': path, 'code': 'min_violation', 'message': f'integer below minimum {schema["minimum"]}'})
        if 'maximum' in schema and instance > schema['maximum']:
            errors.append({'path': path, 'code': 'max_violation', 'message': f'integer above maximum {schema["maximum"]}'})
        return errors

    if expected_type == 'string':
        if not isinstance(instance, str):
            errors.append({'path': path, 'code': 'type_error', 'message': 'expected string'})
            return errors
        if 'minLength' in schema and len(instance) < schema['minLength']:
            errors.append({'path': path, 'code': 'min_length', 'message': f'string shorter than {schema["minLength"]}'})
        if 'maxLength' in schema and len(instance) > schema['maxLength']:
            errors.append({'path': path, 'code': 'max_length', 'message': f'string longer than {schema["maxLength"]}'})
        if 'pattern' in schema and not re.fullmatch(schema['pattern'], instance) and not re.search(schema['pattern'], instance):
            errors.append({'path': path, 'code': 'pattern_mismatch', 'message': 'string failed pattern constraint'})
        return errors

    if expected_type == 'array':
        if not isinstance(instance, list):
            errors.append({'path': path, 'code': 'type_error', 'message': 'expected array'})
            return errors
        if 'minItems' in schema and len(instance) < schema['minItems']:
            errors.append({'path': path, 'code': 'min_items', 'message': f'array has fewer than {schema["minItems"]} items'})
        if 'maxItems' in schema and len(instance) > schema['maxItems']:
            errors.append({'path': path, 'code': 'max_items', 'message': f'array exceeds {schema["maxItems"]} items'})
        if schema.get('uniqueItems'):
            seen_bytes: set[bytes] = set()
            for idx, elem in enumerate(instance):
                try:
                    c_bytes = canonical(elem)
                except ValueError:
                    continue
                if c_bytes in seen_bytes:
                    errors.append({'path': f'{path}[{idx}]', 'code': 'duplicate_item', 'message': 'duplicate item in uniqueItems array'})
                seen_bytes.add(c_bytes)
        item_schema = schema.get('items')
        if isinstance(item_schema, dict):
            for idx, elem in enumerate(instance):
                errors.extend(validate_schema_instance(item_schema, elem, f'{path}[{idx}]'))
        return errors

    if expected_type == 'object':
        if not isinstance(instance, dict):
            errors.append({'path': path, 'code': 'type_error', 'message': 'expected JSON object'})
            return errors
        props = schema.get('properties') or {}
        req = schema.get('required') or []
        for req_key in req:
            if req_key not in instance:
                errors.append({'path': f'{path}.{req_key}', 'code': 'missing_required', 'message': f'missing required key {req_key!r}'})
        if schema.get('additionalProperties') is False:
            for k in sorted(instance.keys()):
                if k not in props:
                    errors.append({
                        'path': f'{path}.{k}',
                        'parent_path': path,
                        'code': 'unexpected_property',
                        'message': f'unexpected property {k!r}',
                    })
        for k, sub_schema in props.items():
            if k in instance:
                errors.extend(validate_schema_instance(sub_schema, instance[k], f'{path}.{k}'))
        return errors

    return errors


def validate_structured_output(
    schema_name: str,
    payload: Any,
    *,
    plan: dict[str, Any] | None = None,
    models: dict[str, str] | None = None,
    work_id: str | None = None,
    eligible_donors: list[str] | None = None,
    review_context: dict[str, Any] | None = None,
    layer0: dict[str, Any] | None = None,
    chip_review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run two-stage (JSON Schema + prism_core semantic invariant) check on a `submit_result` payload."""
    pinned_rev: str | None = None
    if (
        schema_name == 'hg2_reviewer_audit'
        and models is None
        and isinstance(chip_review, dict)
        and isinstance(chip_review.get('facts'), dict)
        and isinstance(chip_review['facts'].get('reviewer_model'), str)
    ):
        pinned_rev = chip_review['facts']['reviewer_model']
    schema = export_json_schema(
        schema_name,
        plan=plan,
        models=models if schema_name == 'hg2_reviewer_audit' else None,
        work_id=work_id,
        eligible_donors=eligible_donors,
        pinned_reviewer=pinned_rev,
    )
    errors: list[dict[str, str]] = []
    payload_sha = ''
    try:
        canonical(payload)
        payload_sha = digest(payload)
    except ValueError as exc:
        errors.append({'path': '$', 'code': 'non_canonical_json', 'message': str(exc)})

    errors.extend(validate_schema_instance(schema, payload))

    # Stage B: Pure prism_core semantic checks when syntactic shape is valid
    if not errors and isinstance(payload, dict):
        if schema_name == 'intent_spec':
            try:
                validate_intent_spec(payload)
            except ValueError as exc:
                errors.append({'path': '$', 'code': 'semantic_intent_error', 'message': str(exc)})

        elif schema_name == 'planner_blueprint':
            try:
                _validate_planner_blueprint(payload, 1)
            except ValueError as exc:
                errors.append({'path': '$', 'code': 'semantic_blueprint_error', 'message': str(exc)})
            pms = payload.get('pre_mortem') or []
            if isinstance(plan, dict):
                skel_stub = {'write_scope_tamper_rejected': True}
                for idx, pm in enumerate(pms):
                    ok, detail = verify_pre_mortem_binding(
                        pm,
                        plan=plan,
                        plot_plan=payload.get('plot_plan') or [],
                        planned_coverage=payload.get('planned_coverage') or [],
                        skeleton_evidence=skel_stub,
                    )
                    if not ok:
                        errors.append({
                            'path': f'$.pre_mortem[{idx}].mitigation_ref',
                            'code': 'unbound_mitigation_ref',
                            'message': detail,
                        })

        elif schema_name == 'challenger_review':
            if review_context is not None:
                from .review_facts import validate_challenger_replies
                try:
                    prior = review_context.get('prior_issue_ids') if isinstance(review_context, dict) else None
                    if (not isinstance(prior, list) or not all(isinstance(i, str) and i.startswith('challenger:') for i in prior)
                            or not isinstance(review_context.get('current'), dict)):
                        raise ValueError('invalid Challenger review context')
                    validate_challenger_replies(payload, set(prior), review_context['current'])
                except ValueError as exc:
                    errors.append({'path': '$.prior_issue_reviews', 'code': 'prior_reference_error', 'message': str(exc)})
            if payload.get('verdict') == 'PASS' and payload.get('kickoff_blockers'):
                errors.append({
                    'path': '$.verdict',
                    'code': 'contradictory_pass_with_kickoff_blockers',
                    'message': 'verdict cannot be PASS when kickoff_blockers is non-empty',
                })
            if 'kickoff_blockers' in payload and not payload.get('kickoff_blockers') and payload.get('verdict') == 'REVISE':
                errors.append({
                    'path': '$.verdict',
                    'code': 'contradictory_revise_without_kickoff_blockers',
                    'message': (
                        'verdict cannot be REVISE when kickoff_blockers is empty; '
                        'return PASS with requires_repo_edit=false and pass blueprint_revisions / hg2_closure_items to Critic'
                    ),
                })

        elif schema_name == 'critic_review':
            if review_context is not None:
                from .pre_hg1_ralplan import validate_prior_issue_reviews
                try:
                    if not isinstance(review_context, dict) or not isinstance(review_context.get('current'), dict):
                        raise ValueError('invalid current iteration')
                    prior = review_context.get('prior_issue_ids')
                    if not isinstance(prior, list) or not all(isinstance(i, str) for i in prior):
                        raise ValueError('invalid prior issue IDs')
                    validate_prior_issue_reviews(payload, prior, review_context['current'])
                except ValueError as exc:
                    errors.append({'path': '$.prior_issue_reviews', 'code': 'prior_reference_error', 'message': str(exc)})
            replies = payload.get('prior_issue_reviews', [])
            p0s = [item['id'] for item in payload['p0_loopholes']]
            reviewed = [item['issue_id'] for item in replies]
            from .pre_hg1_ralplan import review_token
            try:
                for ident in [*p0s, *reviewed, *(item['id'] for item in payload['p1_findings'])]:
                    review_token(ident)
                for reply in replies:
                    review_token(reply['evidence_ref'], 256)
            except ValueError as exc:
                errors.append({'path': '$', 'code': 'review_identity', 'message': str(exc)})
            if len(set(reviewed)) != len(reviewed) or len(set(p0s)) != len(p0s) or any(
                (row['disposition'] == 'resolved' and row['issue_id'] in p0s) or
                (row['disposition'] != 'resolved' and payload['verdict'] == 'APPROVE') for row in replies
            ):
                errors.append({'path': '$.prior_issue_reviews', 'code': 'prior_issue_conflict',
                               'message': 'duplicate or contradictory prior P0 disposition'})
            if payload.get('verdict') == 'APPROVE' and payload.get('p0_loopholes'):
                errors.append({
                    'path': '$.verdict',
                    'code': 'contradictory_approve_with_p0',
                    'message': 'verdict cannot be APPROVE when p0_loopholes is non-empty',
                })
            if models is not None:
                raw_m = str(payload.get('model') or '').strip()
                c_v = _resolve_vendor(raw_m)
                a_v = _resolve_vendor(str(models.get('prism-architect') or ''))
                b_v = _resolve_vendor(str(models.get('prism-builder') or ''))
                expected_rev = str(models.get('prism-reviewer') or '').strip()
                if not c_v:
                    hint = f' (use assigned alias {expected_rev!r})' if expected_rev else ''
                    errors.append({
                        'path': '$.model',
                        'code': 'unrecognized_critic_model',
                        'message': (
                            f'critic_review.model {raw_m!r} could not be mapped to a known provider/family vendor{hint}'
                        ),
                    })
                elif c_v in (a_v, b_v):
                    errors.append({
                        'path': '$.model',
                        'code': 'same_vendor_critic',
                        'message': (
                            f'critic_review.model ({raw_m!r}, vendor={c_v}) must belong to an independent vendor '
                            f'distinct from architect ({a_v}) and builder ({b_v})'
                        ),
                    })

        elif schema_name == 'oracle_audit_review':
            findings = payload.get('findings') or []
            has_blocking = any(
                isinstance(f, dict) and f.get('severity') in ('P0', 'P1') for f in findings
            )
            if payload.get('verdict') == 'PASS' and has_blocking:
                errors.append({
                    'path': '$.verdict',
                    'code': 'contradictory_pass_with_findings',
                    'message': 'oracle_audit_review.verdict cannot be PASS while P0/P1 findings remain open',
                })
            if models is not None:
                raw_m = str(payload.get('model') or '').strip()
                c_v = _resolve_vendor(raw_m)
                a_v = _resolve_vendor(str(models.get('prism-architect') or ''))
                b_v = _resolve_vendor(str(models.get('prism-builder') or ''))
                if not c_v:
                    errors.append({
                        'path': '$.model',
                        'code': 'unrecognized_oracle_auditor_model',
                        'message': f'oracle_audit_review.model {raw_m!r} could not be mapped to a known vendor',
                    })
                elif c_v in (a_v, b_v):
                    errors.append({
                        'path': '$.model',
                        'code': 'same_vendor_oracle_auditor',
                        'message': (
                            f'oracle_audit_review.model ({raw_m!r}, vendor={c_v}) must belong to an independent vendor '
                            f'distinct from architect ({a_v}) and builder ({b_v})'
                        ),
                    })

        elif schema_name == 'pre_hg1_repo_patch':
            files = payload.get('files') or []
            edits = payload.get('edits') or []
            seen_paths: set[str] = set()
            for idx, f_item in enumerate(files):
                p_str = str(f_item.get('path') or '')
                parts = p_str.split('/')
                if (
                    not p_str.startswith(('governance/', 'verify/'))
                    or '..' in parts
                    or '.' in parts
                    or '//' in p_str
                    or '\x00' in p_str
                ):
                    errors.append({
                        'path': f'$.files[{idx}].path',
                        'code': 'out_of_pre_hg1_scope',
                        'message': f'path must stay strictly inside governance/ or verify/ without traversal: {p_str!r}',
                    })
                elif p_str in seen_paths:
                    errors.append({
                        'path': f'$.files[{idx}].path',
                        'code': 'duplicate_patch_path',
                        'message': f'duplicate file path in patch: {p_str}',
                    })
                seen_paths.add(p_str)
            for idx, e_item in enumerate(edits):
                p_str = str(e_item.get('path') or '')
                parts = p_str.split('/')
                if (
                    not p_str.startswith(('governance/', 'verify/'))
                    or '..' in parts
                    or '.' in parts
                    or '//' in p_str
                    or '\x00' in p_str
                ):
                    errors.append({
                        'path': f'$.edits[{idx}].path',
                        'code': 'out_of_pre_hg1_scope',
                        'message': f'edit path must stay strictly inside governance/ or verify/ without traversal: {p_str!r}',
                    })
                elif p_str in seen_paths:
                    errors.append({
                        'path': f'$.edits[{idx}].path',
                        'code': 'conflicting_file_and_edit_path',
                        'message': f'cannot mix full-file replacement and partial edit for the same path: {p_str}',
                    })

        elif schema_name == 'work_design_patch':
            files = payload.get('files') or []
            seen_paths_wd: set[str] = set()
            for idx, f_item in enumerate(files):
                p_str = str(f_item.get('path') or '')
                if p_str in seen_paths_wd:
                    errors.append({
                        'path': f'$.files[{idx}].path',
                        'code': 'duplicate_patch_path',
                        'message': f'duplicate file path in patch: {p_str}',
                    })
                seen_paths_wd.add(p_str)

        elif schema_name == 'work_audit':
            if models is not None:
                raw_m = str(payload.get('reviewer_model') or '').strip()
                c_v = _resolve_vendor(raw_m)
                a_v = _resolve_vendor(str(models.get('prism-architect') or ''))
                b_v = _resolve_vendor(str(models.get('prism-builder') or ''))
                expected_rev = str(models.get('prism-reviewer') or '').strip()
                if not c_v:
                    hint = f' (use assigned alias {expected_rev!r})' if expected_rev else ''
                    errors.append({
                        'path': '$.reviewer_model',
                        'code': 'unrecognized_reviewer_model',
                        'message': (
                            f'work_audit.reviewer_model {raw_m!r} could not be mapped to a known provider/family vendor{hint}'
                        ),
                    })
                elif c_v in (a_v, b_v):
                    errors.append({
                        'path': '$.reviewer_model',
                        'code': 'same_vendor_reviewer',
                        'message': (
                            f'work_audit.reviewer_model ({raw_m!r}, vendor={c_v}) must belong to an independent vendor '
                            f'distinct from architect ({a_v}) and builder ({b_v})'
                        ),
                    })

        elif schema_name == 'hg2_reviewer_audit':
            from .hg2_dossier import validate_audit_body, validate_layer0
            try:
                from .assurance import independent_reviewer
                if layer0 is not None and chip_review is not None:
                    raise ValueError('provide either the full Layer 0 or the pinned request')
                if chip_review is not None:
                    # The pinned Reviewer packet contains a compact projection, not a full Layer 0.
                    facts = chip_review['facts']
                    layer0 = facts['layer0']
                    expected_rev = independent_reviewer(models) if models is not None else facts['reviewer_model']
                    if not isinstance(expected_rev, str) or not expected_rev.strip() or facts['reviewer_model'] != expected_rev:
                        raise ValueError('different assigned reviewer')
                    reviewer = expected_rev
                    if (chip_review['schema'] != 'prism.chip-review-request/v1'
                            or digest(facts) != chip_review['facts_sha256']
                            or digest(layer0) != facts['layer0_sha256']
                            or type(layer0['all_can_tapeout']) is not bool):
                        raise ValueError('unbound chip review request')
                else:
                    reviewer = independent_reviewer(models) if models is not None else payload['reviewer_model']
                    if layer0 is not None:
                        validate_layer0(layer0)
                    else:
                        layer0 = {'candidate_id': payload['candidate_id'], 'all_can_tapeout': True}
                validate_audit_body(payload, reviewer, layer0)
                if 'integrity_finding_ids' in payload:
                    known_fids = {item['id'] for item in payload['findings'] if str(item.get('evidence_ref') or '').strip()}
                    for ikey, ids in payload['integrity_finding_ids'].items():
                        if any(fid not in known_fids for fid in ids):
                            raise ValueError(f'integrity_finding_ids.{ikey} references unknown finding ID')
            except (ValueError, KeyError, TypeError) as exc:
                msg = str(exc)
                code = 'audit_failure' if msg.startswith('reviewer audit failure:') else 'invalid_hg2_audit'
                errors.append({'path': '$', 'code': code, 'message': msg})

    # Legacy AUDIT helper compatibility when validating 5-axis Work/Gate AuditReport
    if schema_name == 'legacy_audit' and isinstance(payload, dict):
        try:
            validate_audit(payload)
        except ValueError as exc:
            errors.append({'path': '$', 'code': 'audit_error', 'message': str(exc)})

    if schema_name == 'hg2_reviewer_audit':
        from .assurance import independent_reviewer
        from .hg2_dossier import is_hg2_audit_core_lockable, normalize_hg2_validation_errors
        eff_layer0_ok = True
        eff_expected_candidate: str | None = None
        eff_expected_reviewer: str | None = None
        if isinstance(chip_review, dict) and isinstance(chip_review.get('facts'), dict):
            facts_obj = chip_review['facts']
            l0_obj = facts_obj.get('layer0') if isinstance(facts_obj.get('layer0'), dict) else {}
            if type(l0_obj.get('all_can_tapeout')) is bool:
                eff_layer0_ok = l0_obj['all_can_tapeout']
            if isinstance(l0_obj.get('candidate_id'), str):
                eff_expected_candidate = l0_obj['candidate_id']
            if models is not None:
                try:
                    eff_expected_reviewer = independent_reviewer(models)
                except ValueError:
                    eff_expected_reviewer = None
            elif isinstance(facts_obj.get('reviewer_model'), str):
                eff_expected_reviewer = facts_obj['reviewer_model']
        else:
            if isinstance(layer0, dict):
                if type(layer0.get('all_can_tapeout')) is bool:
                    eff_layer0_ok = layer0['all_can_tapeout']
                if isinstance(layer0.get('candidate_id'), str):
                    eff_expected_candidate = layer0['candidate_id']
            if models is not None:
                try:
                    eff_expected_reviewer = independent_reviewer(models)
                except ValueError:
                    eff_expected_reviewer = None
        errors = normalize_hg2_validation_errors(errors)
        ok_lock, lock_reason = is_hg2_audit_core_lockable(
            payload,
            layer0_ok=eff_layer0_ok,
            expected_candidate_id=eff_expected_candidate,
            expected_reviewer=eff_expected_reviewer,
        )
        if not ok_lock and not any(e['code'] == 'audit_failure' for e in errors):
            errors.append({'path': '$', 'code': 'audit_failure', 'message': f'reviewer audit failure: {lock_reason}'})
    elif errors:
        errors = [
            {'path': str(e['path']), 'code': str(e['code']), 'message': str(e['message'])}
            for e in errors
        ]

    repair_lines: list[str] = []
    if errors:
        repair_lines.append(
            f'Structured output failed `{schema_name}` validation ({len(errors)} issue(s)). '
            'Fix ONLY the schema/reference errors below and return the corrected JSON object '
            '(never soften a BLOCK/REJECT/VETO ruling):'
        )
        for err in errors[:8]:
            repair_lines.append(f'- {err["path"]} [{err["code"]}]: {err["message"]}')

    out = {
        'schema': VALIDATION_SCHEMA,
        'target_schema': schema_name,
        'valid': len(errors) == 0,
        'payload_sha256': payload_sha if len(errors) == 0 else '',
        'error_count': len(errors),
        'errors': errors[:24],
        'repair_instruction': '\n'.join(repair_lines),
        'audit_five_axis_available': bool(AUDIT),
    }
    canonical(out)
    return out
