"""Development Plan contract (DAG, Atomic Gates, and Subagent Tasks) required for HG1."""
from typing import Any

from .analysis import text
from .bayesian_loop import normalize_regret_policy
from .canonical import commit_sha, digest, fields, hex_digest
from .dag import G1
from .work_contract import validate_oracle_path

SCHEMA = 'prism.development-plan/v1'
PLAN_PATH = 'governance/plan.json'
EPOCH_LINEAGE_SCHEMA = 'prism.epoch-lineage/v1'
VALID_OBLIGATION_DISPOSITIONS = ('carried', 'redefined', 'verified_unchanged', 'not_applicable')
VALID_CHECK_STAGES = ('formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim', 'connectivity', 'shuttle_precheck')
TOP_REQUIRED_STAGES = ('drc', 'lvs', 'pex_post_sim')
VALID_CHECK_TIERS = ('T0', 'T1', 'T2')
VALID_CALIBRATION_EVIDENCE = ('full_good', 't1_worst_corner', 'small_reference', 'predicate_unit', 'negative_only')


def validate_epoch_lineage_shape(lineage: Any) -> dict[str, Any]:
    """Validate structural integrity of `plan.epoch_lineage` (no I/O or handoff comparison)."""
    if not isinstance(lineage, dict):
        raise ValueError('epoch_lineage must be an object')
    fields(
        lineage,
        {
            'schema',
            'from_epoch',
            'to_epoch',
            'parent_hg2_ballot_sha256',
            'parent_hg2_manifest_sha256',
            'prior_frozen_commit',
            'prior_plan_sha256',
            'prior_contract_sha256',
            'obligation_dispositions',
        },
        'epoch_lineage',
    )
    if lineage['schema'] != EPOCH_LINEAGE_SCHEMA:
        raise ValueError(f'unsupported epoch_lineage schema: {lineage["schema"]!r}')
    if type(lineage['from_epoch']) is not int or type(lineage['to_epoch']) is not int:
        raise ValueError('epoch_lineage from_epoch and to_epoch must be integers')
    if lineage['from_epoch'] != 1 or lineage['to_epoch'] != 2:
        raise ValueError(f'unsupported chip epoch lineage transition {lineage["from_epoch"]} -> {lineage["to_epoch"]}')
    hex_digest(lineage['parent_hg2_ballot_sha256'], 'epoch_lineage.parent_hg2_ballot_sha256')
    hex_digest(lineage['parent_hg2_manifest_sha256'], 'epoch_lineage.parent_hg2_manifest_sha256')
    commit_sha(lineage['prior_frozen_commit'])
    hex_digest(lineage['prior_plan_sha256'], 'epoch_lineage.prior_plan_sha256')
    hex_digest(lineage['prior_contract_sha256'], 'epoch_lineage.prior_contract_sha256')
    disps = lineage['obligation_dispositions']
    if not isinstance(disps, list):
        raise ValueError('epoch_lineage.obligation_dispositions must be a list')
    seen_ids: set[str] = set()
    for row in disps:
        if not isinstance(row, dict):
            raise ValueError('obligation_dispositions entry must be an object')
        allowed_row = {'obligation_id', 'disposition', 'prior_status', 'target_obligation_id', 'rationale'}
        if not set(row) <= allowed_row:
            raise ValueError(f'unknown fields in obligation_dispositions entry: {sorted(set(row) - allowed_row)}')
        oid = text(row.get('obligation_id'), 'obligation_dispositions.obligation_id')
        if oid in seen_ids:
            raise ValueError(f'duplicate obligation disposition for {oid!r}')
        seen_ids.add(oid)
        disp = row.get('disposition')
        if disp not in VALID_OBLIGATION_DISPOSITIONS:
            raise ValueError(f'invalid disposition {disp!r} for {oid!r}')
        if row.get('prior_status') not in ('closed', 'unclosed'):
            raise ValueError(f'invalid prior_status for {oid!r}')
        if disp in ('carried', 'redefined'):
            text(row.get('target_obligation_id'), f'obligation_dispositions.{oid}.target_obligation_id')
        if disp == 'not_applicable':
            text(row.get('rationale'), f'obligation_dispositions.{oid}.rationale')
    return lineage


def chip_epoch_hold(epoch: int, plan: dict | None = None) -> dict[str, str] | None:
    """Formal generic-chip release allows Epoch 1, and Epoch 2 only with a valid lineage.

    Epoch 3 and beyond stay held until transition guarantees are formally verified (E2-20).
    """
    if type(epoch) is int and epoch == 1:
        if isinstance(plan, dict) and 'epoch_lineage' in plan:
            return {
                'code': 'PND-MACRO-EPOCH', 'scope': 'PeerReview', 'category': 'Generic chip Epoch scope',
                'summary': 'Epoch 1 計画に epoch_lineage を指定することはできません。',
                'resolution': 'Epoch 1 から epoch_lineage を削除してください。',
            }
        return None
    if type(epoch) is int and epoch == 2:
        if isinstance(plan, dict) and 'epoch_lineage' in plan:
            try:
                validate_epoch_lineage_shape(plan['epoch_lineage'])
            except ValueError as exc:
                return {
                    'code': 'PND-MACRO-EPOCH', 'scope': 'PeerReview', 'category': 'Generic chip Epoch scope',
                    'summary': f'Epoch 2 計画の epoch_lineage が不正です: {exc}',
                    'resolution': '署名済み Epoch 1 HG2 移行判断に束縛された正しい epoch_lineage を設定してください。',
                }
            return None
        return {
            'code': 'PND-MACRO-EPOCH', 'scope': 'PeerReview', 'category': 'Generic chip Epoch scope',
            'summary': 'Epoch 2 の正式凍結には署名済み Epoch 1 HG2 移行判断に束縛された epoch_lineage が必須です。',
            'resolution': 'prism epoch-transition を実行し governance/plan.json に epoch_lineage を設定してください。',
        }
    return {
        'code': 'PND-MACRO-EPOCH', 'scope': 'PeerReview', 'category': 'Generic chip Epoch scope',
        'summary': '汎用 chip の正式な HG1 凍結・Work 解放は Epoch 2 までです。Epoch 3 以降は保留を維持します。',
        'resolution': 'Epoch 3 以降の計画と証拠は参考審査専用です。世代間の出所確認に対応するまで凍結は保留です。',
    }


def require_chip_release_epoch(epoch: int, plan: dict | None = None) -> None:
    hold = chip_epoch_hold(epoch, plan)
    if hold:
        raise ValueError(hold['code'] + ': ' + hold['summary'])


def _validate_check_stages(raw, required_checks, label):
    if not isinstance(raw, dict):
        raise ValueError(f'{label} must be an object mapping check IDs to stages')
    req_set = set(required_checks)
    seen = set()
    for chk, st in raw.items():
        chk_clean = text(chk, label)
        if chk_clean != chk or chk_clean not in req_set:
            raise ValueError(f'{label} references undeclared check: {chk!r}')
        if st not in VALID_CHECK_STAGES:
            raise ValueError(f'{label}.{chk_clean} must be one of {VALID_CHECK_STAGES}, got {st!r}')
        seen.add(chk_clean)
    missing = sorted(req_set - seen)
    if missing:
        raise ValueError(f'{label} must classify every required_check; missing: {missing}')


def _validate_waived_stages(raw, label):
    if not isinstance(raw, dict):
        raise ValueError(f'{label} must be an object mapping waived stage names to owner reasons')
    for st, reason in raw.items():
        if st not in TOP_REQUIRED_STAGES:
            raise ValueError(f'{label} may only waive top stages {TOP_REQUIRED_STAGES}, got {st!r}')
        text(reason, f'{label}.{st}')


def _unique_strings(value, label, *, allow_empty=False):
    if not isinstance(value, list) or (not allow_empty and not value):
        raise ValueError(f'expected non-empty string list: {label}')
    seen = set()
    for item in value:
        cleaned = text(item, label)
        if cleaned != item or cleaned in seen:
            raise ValueError(f'invalid or duplicate entry in {label}')
        seen.add(cleaned)
    return seen


def _int_range(value, label, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'invalid {label}: expected integer in [{low}, {high}]')
    return value


def _validate_compute_and_abort(plan):
    ap = plan['abort_policy']
    fields(ap, {'stagnation_limit', 'physical_impossibility_pct', 'max_oracle_failures'}, 'abort_policy')
    _int_range(ap['stagnation_limit'], 'abort_policy.stagnation_limit', 1, 10)
    _int_range(ap['physical_impossibility_pct'], 'abort_policy.physical_impossibility_pct', 5, 100)
    _int_range(ap['max_oracle_failures'], 'abort_policy.max_oracle_failures', 1, 5)


def validate_plan(plan, nodes, budget=None, *, epoch=1):
    """Verify DevelopmentPlan matches the compiled DAG, write_scope, budget axes, and compute/abort policy."""
    allowed_top = {'schema', 'epoch', 'dag', 'atomic_gates', 'subagent_tasks', 'abort_policy'}
    if isinstance(plan, dict) and 'compute_budget' in plan:
        raise ValueError('Legacy compute_budget: preserve the original and remove this field in an unfrozen copy. Reconfirm max_attempts and abort_policy. Use the pinned engine for frozen projects.')
    if isinstance(plan, dict) and 'signoff_plot_plan' in plan:
        allowed_top.add('signoff_plot_plan')
    if isinstance(plan, dict) and 'regret_policy' in plan:
        allowed_top.add('regret_policy')
        normalize_regret_policy(plan['regret_policy'])
    if isinstance(plan, dict) and 'timeouts' in plan:
        allowed_top.add('timeouts')
        tm = plan['timeouts']
        fields(tm, {'oracle_sec', 'evidence_sec'}, 'timeouts')
        o_sec = _int_range(tm['oracle_sec'], 'timeouts.oracle_sec', 30, 3600)
        e_sec = _int_range(tm['evidence_sec'], 'timeouts.evidence_sec', 60, 7200)
        if e_sec < o_sec:
            raise ValueError('timeouts.evidence_sec must be >= timeouts.oracle_sec')
    if isinstance(plan, dict) and 'ralplan' in plan:
        allowed_top.add('ralplan')
        rp = plan['ralplan']
        allowed_rp = {'step_sec', 'max_steps', 'total_sec', 'stall_steps'}
        if isinstance(rp, dict) and 'wrap_up_sec' in rp:
            allowed_rp.add('wrap_up_sec')
        fields(rp, allowed_rp, 'ralplan')
        step_sec = _int_range(rp['step_sec'], 'ralplan.step_sec', 60, 3600)
        _int_range(rp['max_steps'], 'ralplan.max_steps', 1, 50)
        total_sec = _int_range(rp['total_sec'], 'ralplan.total_sec', 300, 86_400)
        _int_range(rp['stall_steps'], 'ralplan.stall_steps', 1, 10)
        if total_sec < step_sec:
            raise ValueError('ralplan.total_sec must be >= ralplan.step_sec')
        if 'wrap_up_sec' in rp:
            wrap_sec = _int_range(rp['wrap_up_sec'], 'ralplan.wrap_up_sec', 15, 600)
            if wrap_sec >= step_sec:
                raise ValueError('ralplan.wrap_up_sec must be less than ralplan.step_sec')
    if isinstance(plan, dict) and 'integration_gate' in plan:
        allowed_top.add('integration_gate')
    if isinstance(plan, dict) and 'max_oracle_amendments' in plan:
        allowed_top.add('max_oracle_amendments')
        _int_range(plan['max_oracle_amendments'], 'max_oracle_amendments', 0, 5)
    if isinstance(plan, dict) and 'measurement_tolerances' in plan:
        allowed_top.add('measurement_tolerances')
        mt = plan['measurement_tolerances']
        if not isinstance(mt, dict):
            raise ValueError('measurement_tolerances must be an object mapping metric keys to nonnegative integers')
        for mk, mv in mt.items():
            text(mk, 'measurement_tolerances')
            if type(mv) is not int or mv < 0:
                raise ValueError(f'measurement_tolerances.{mk} must be a nonnegative integer')
    if isinstance(plan, dict) and 'design_contract' in plan:
        allowed_top.add('design_contract')
    if isinstance(plan, dict) and 'epoch_lineage' in plan:
        if epoch != 2:
            raise ValueError('epoch_lineage is only valid for epoch 2 plans')
        allowed_top.add('epoch_lineage')
        validate_epoch_lineage_shape(plan['epoch_lineage'])
    fields(plan, allowed_top, 'development plan')
    if plan['schema'] != SCHEMA or type(plan['epoch']) is not int or plan['epoch'] != epoch:
        raise ValueError('unsupported development plan schema or epoch')
    _validate_compute_and_abort(plan)

    works = {n.id: n for n in nodes if n.kind == 'Work'}
    integrations = {n.id for n in nodes if n.kind == 'Integration' and n.id != G1}
    if not works:
        raise ValueError('DAG must declare at least one Work node')

    dag_section = plan['dag']
    fields(dag_section, {'work_nodes', 'integration_nodes'}, 'plan dag')
    if _unique_strings(dag_section['work_nodes'], 'work_nodes') != works.keys():
        raise ValueError('plan work_nodes must match DAG Work nodes')
    if _unique_strings(dag_section['integration_nodes'], 'integration_nodes', allow_empty=True) != integrations:
        raise ValueError('plan integration_nodes must match DAG Integration nodes')

    gates = plan['atomic_gates']
    tasks = plan['subagent_tasks']
    fields(gates, works.keys(), 'atomic_gates')
    fields(tasks, works.keys(), 'subagent_tasks')

    allocations = budget.get('allocations') if isinstance(budget, dict) else None
    work_id_set = set(works.keys())
    for work_id, node in works.items():
        gate = gates[work_id]
        allowed_gate_keys = {'recipe', 'testbench', 'corners', 'required_checks', 'budget_axes'}
        if 'oracle_cmd' in gate:
            allowed_gate_keys.add('oracle_cmd')
            validate_oracle_path(gate['oracle_cmd'])
        if 'pre_hg1_control_mode' in gate:
            allowed_gate_keys.add('pre_hg1_control_mode')
        if 'pre_hg1_negative_only_reason' in gate:
            allowed_gate_keys.add('pre_hg1_negative_only_reason')
        if 'fast_check_supported' in gate:
            allowed_gate_keys.add('fast_check_supported')
        if 'require_area_estimate' in gate:
            allowed_gate_keys.add('require_area_estimate')
        if 'expected_fail_checks' in gate:
            allowed_gate_keys.add('expected_fail_checks')
        if 'reads_allocations_of' in gate:
            allowed_gate_keys.add('reads_allocations_of')
        if 'check_stages' in gate:
            allowed_gate_keys.add('check_stages')
        if 'check_tiers' in gate:
            allowed_gate_keys.add('check_tiers')
        if 'pre_hg1_calibration_evidence' in gate:
            allowed_gate_keys.add('pre_hg1_calibration_evidence')
        fields(gate, allowed_gate_keys, f'atomic_gates.{work_id}')
        ctrl_mode = gate.get('pre_hg1_control_mode', 'full')
        if ctrl_mode not in ('full', 'negative_only'):
            raise ValueError(f'atomic_gates.{work_id}.pre_hg1_control_mode must be full or negative_only')
        if ctrl_mode == 'negative_only':
            # H-2: Root/upstream-less Works (e.g. oscillators) are also permitted negative_only with explicit reason.
            if 'pre_hg1_negative_only_reason' not in gate:
                raise ValueError(
                    f'atomic_gates.{work_id}: negative_only requires pre_hg1_negative_only_reason'
                )
            text(gate['pre_hg1_negative_only_reason'], f'atomic_gates.{work_id}.pre_hg1_negative_only_reason')
        elif 'pre_hg1_negative_only_reason' in gate:
            text(gate['pre_hg1_negative_only_reason'], f'atomic_gates.{work_id}.pre_hg1_negative_only_reason')
        if 'pre_hg1_calibration_evidence' in gate:
            if gate['pre_hg1_calibration_evidence'] not in VALID_CALIBRATION_EVIDENCE:
                raise ValueError(
                    f'atomic_gates.{work_id}.pre_hg1_calibration_evidence must be one of {VALID_CALIBRATION_EVIDENCE}'
                )
        if 'check_tiers' in gate:
            ct = gate['check_tiers']
            if not isinstance(ct, dict):
                raise ValueError(f'atomic_gates.{work_id}.check_tiers must be an object')
            for tk, tv in ct.items():
                text(tk, f'atomic_gates.{work_id}.check_tiers')
                if tv not in VALID_CHECK_TIERS:
                    raise ValueError(f'atomic_gates.{work_id}.check_tiers.{tk} must be one of {VALID_CHECK_TIERS}')
        if 'fast_check_supported' in gate and type(gate['fast_check_supported']) is not bool:
            raise ValueError(f'atomic_gates.{work_id}.fast_check_supported must be bool')
        if 'require_area_estimate' in gate and type(gate['require_area_estimate']) is not bool:
            raise ValueError(f'atomic_gates.{work_id}.require_area_estimate must be bool')
        if 'expected_fail_checks' in gate:
            efc = gate['expected_fail_checks']
            if isinstance(efc, list):
                _unique_strings(efc, f'atomic_gates.{work_id}.expected_fail_checks')
            elif isinstance(efc, dict):
                for ek, ev in efc.items():
                    text(ek, f'atomic_gates.{work_id}.expected_fail_checks')
                    _unique_strings(ev, f'atomic_gates.{work_id}.expected_fail_checks.{ek}')
            else:
                raise ValueError(f'atomic_gates.{work_id}.expected_fail_checks must be list or dict')
        if 'reads_allocations_of' in gate:
            rao = _unique_strings(gate['reads_allocations_of'], f'atomic_gates.{work_id}.reads_allocations_of', allow_empty=True)
            unknown_rao = rao - work_id_set
            if unknown_rao:
                raise ValueError(
                    f'atomic_gates.{work_id}.reads_allocations_of references unknown Work(s): {sorted(unknown_rao)}'
                )
            if work_id in rao:
                raise ValueError(f'atomic_gates.{work_id}.reads_allocations_of cannot reference itself')
        text(gate['recipe'], f'atomic_gates.{work_id}.recipe')
        text(gate['testbench'], f'atomic_gates.{work_id}.testbench')
        _unique_strings(gate['corners'], f'atomic_gates.{work_id}.corners')
        req_checks = _unique_strings(gate['required_checks'], f'atomic_gates.{work_id}.required_checks')
        if 'check_stages' in gate:
            _validate_check_stages(gate['check_stages'], req_checks, f'atomic_gates.{work_id}.check_stages')
        if 'check_tiers' in gate:
            # RB1-09: check_tiers keys must be declared in required_checks
            unknown_tier_keys = sorted(set(gate['check_tiers'].keys()) - req_checks)
            if unknown_tier_keys:
                raise ValueError(
                    f'atomic_gates.{work_id}.check_tiers references undeclared check(s): {unknown_tier_keys}'
                )
        axes = _unique_strings(gate['budget_axes'], f'atomic_gates.{work_id}.budget_axes')
        if isinstance(allocations, dict) and work_id in allocations:
            allowed_axes = set(allocations[work_id].keys())
            if not axes <= allowed_axes:
                raise ValueError(f'unknown budget axes for {work_id}')

        task = tasks[work_id]
        fields(task, {'write_scope', 'architect', 'builder', 'reviewer', 'max_attempts', 'escalation'},
               f'subagent_tasks.{work_id}')
        scope = task['write_scope']
        if not isinstance(scope, list) or tuple(scope) != node.write_scope:
            raise ValueError(f'subagent write_scope must match DAG for {work_id}')
        for role_key in ('architect', 'builder', 'reviewer', 'escalation'):
            text(task[role_key], f'subagent_tasks.{work_id}.{role_key}')
        if type(task['max_attempts']) is not int or not 1 <= task['max_attempts'] <= 8:
            raise ValueError(f'invalid max_attempts for {work_id}')

    if 'integration_gate' in plan:
        ig = plan['integration_gate']
        if not isinstance(ig, dict):
            raise ValueError('integration_gate must be an object')
        allowed_ig = {'oracle_cmd', 'recipe', 'corners', 'required_checks'}
        for opt in ('node', 'testbench', 'check_stages', 'waived_stages', 'pre_hg1_control_mode', 'pre_hg1_negative_only_reason'):
            if opt in ig:
                allowed_ig.add(opt)
        fields(ig, allowed_ig, 'integration_gate')
        validate_oracle_path(ig['oracle_cmd'])
        text(ig['recipe'], 'integration_gate.recipe')
        if 'testbench' in ig:
            text(ig['testbench'], 'integration_gate.testbench')
        _unique_strings(ig['corners'], 'integration_gate.corners')
        ig_req = _unique_strings(ig['required_checks'], 'integration_gate.required_checks')
        if 'check_stages' in ig:
            _validate_check_stages(ig['check_stages'], ig_req, 'integration_gate.check_stages')
        if 'waived_stages' in ig:
            _validate_waived_stages(ig['waived_stages'], 'integration_gate.waived_stages')
        ig_ctrl_mode = ig.get('pre_hg1_control_mode', 'full')
        if ig_ctrl_mode not in ('full', 'negative_only'):
            raise ValueError('integration_gate.pre_hg1_control_mode must be full or negative_only')
        if ig_ctrl_mode == 'negative_only':
            if 'pre_hg1_negative_only_reason' not in ig:
                raise ValueError('integration_gate: negative_only requires pre_hg1_negative_only_reason')
            text(ig['pre_hg1_negative_only_reason'], 'integration_gate.pre_hg1_negative_only_reason')
        elif 'pre_hg1_negative_only_reason' in ig:
            text(ig['pre_hg1_negative_only_reason'], 'integration_gate.pre_hg1_negative_only_reason')
        if not integrations:
            raise ValueError('integration_gate requires at least one Integration node in DAG')
        if 'node' in ig:
            if ig['node'] not in integrations:
                raise ValueError(f'integration_gate.node {ig["node"]!r} not in DAG integration_nodes')

    from .review_plots import plot_fields
    from .design_contract import validate_contract
    validate_contract(plan)
    plot_fields(plan)
    return digest(plan)
