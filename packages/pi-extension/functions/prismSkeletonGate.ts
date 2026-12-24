import { createHash } from 'node:crypto';
import { cliEnvironment } from './cli.ts';
import type { WorkflowFunction } from 'pi-extensible-workflows/types';
import { auditGate, canonical, record } from './analysis.ts';
import { reviewWorkflow } from './review.ts';
import { observeCheckpoint } from './dashboard.ts';

const review = reviewWorkflow('hg1_skeleton',
  'HG1: review L1, or explicitly request a human checkpoint on the Personal Undine test merge. No automatic signing.',
  (ctx, facts, schemas) => auditGate(ctx, true, facts, schemas));

// A separate invocation on the PR test merge: no model call, signer, Git write or automatic approval.
export const prismSkeletonGate: WorkflowFunction = {
  ...review,
  input: { type: 'object', additionalProperties: false, properties: {
    epoch: { type: 'integer', minimum: 1, maximum: 32 }, checkpoint: { type: 'boolean', const: true },
  } },
  async run(args, ctx) {
    if (!Object.hasOwn(args, 'checkpoint')) return review.run(args, ctx);
    const env = cliEnvironment();
    const { PRISM_HG1_REPO_ID, PRISM_GATE_UID } = process.env;
    if (env.PRISM_MODE !== 'undine' || args.epoch !== 1 || args.checkpoint !== true || Object.keys(args).length !== 2 ||
        !ctx.evidence || !ctx.checkpoint || !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(ctx.run?.runId) ||
        !PRISM_GATE_UID || !/^[1-9]\d{0,9}$/.test(PRISM_GATE_UID) || !PRISM_HG1_REPO_ID || !/^[1-9]\d*$/.test(PRISM_HG1_REPO_ID)) {
      throw new Error('Invalid Undine HG1 checkpoint environment or input');
    }
    ctx.phase('HG1 · revalidate external CI and enrolled Pi review');
    const result = await ctx.shell('"$PRISM_CLI" hg1-decision --mode undine --root . --repo-id "$PRISM_HG1_REPO_ID" ' +
      '--request-card "$PRISM_GATE_UID" --engine-root "$PRISM_ENGINE_ROOT" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json', {
      timeoutMs: 240000, env: { ...env, PRISM_HG1_REPO_ID, PRISM_GATE_UID },
    });
    if (result.exitCode !== 0 || Buffer.byteLength(result.stdout) > 32768) throw new Error('HG1 checkpoint blocked');
    const r = JSON.parse(result.stdout);
    if (!record(r) || r.schema !== 'prism.personal-hg1-state/v1' || r.domain !== 'undine' || r.status !== 'ready_for_checkpoint' ||
        (r.approval_mode !== 'strict' && r.approval_mode !== 'trustful') ||
        r.can_checkpoint !== true || r.g1_frozen !== false || r.work_released !== false || r.human_decision !== null ||
        r.can_promote !== false || r.can_merge !== false || r.can_transition !== false || r.can_tapeout !== false ||
        !record(r.subject) || r.subject.schema !== 'prism.personal-hg1-subject/v1' || r.subject.domain !== 'undine' ||
        !record(r.subject.ci) || r.subject.ci.domain !== 'undine' ||
        r.subject.ci.gate !== 'prism.undine-hg1-ci/v1' || r.subject.ci.engine_sha !== env.PRISM_ENGINE_SHA ||
        r.subject.ci.ci_sha !== env.PRISM_CI_SHA || String(r.subject.ci.repository_id) !== PRISM_HG1_REPO_ID ||
        !['PASS', 'WARN'].includes(String(r.subject.verdict)) || typeof r.context !== 'string' ||
        createHash('sha256').update(canonical(r.subject)).digest('hex') !== r.subject_sha256 ||
        !record(r.intent) || !record(r.intent.subject) || canonical(r.intent.subject) !== canonical(r.subject) ||
        !Number.isSafeInteger(r.intent.sequence) || Number(r.intent.sequence) <= 0 ||
        (r.intent.sequence === 1 ? r.intent.previous !== null :
          typeof r.intent.previous !== 'string' || !/^[a-f0-9]{64}$/.test(r.intent.previous)) ||
        r.intent.subject_sha256 !== r.subject_sha256 || r.intent.approver !== r.subject.approver ||
        r.intent.schema !== 'prism.personal-hg1/v1' || !Number.isSafeInteger(r.intent.issued_at)) {
      throw new Error('Unbound HG1 checkpoint');
    }
    const ci = r.subject.ci;
    const context = {repository: ci.repository, pr: ci.pr, merge: ci.merge_sha, run: ci.run_id, attempt: ci.attempt,
      subject: r.subject_sha256, summary: r.context, brief: 'review_manifest.md / WalkingSkeleton.html',
      approver: r.subject.approver};
    const method = r.approval_mode === 'strict' ? 'Strict（YubiKey）' : 'trustful（端末の専用鍵）';
    const prompt = `HG1 · ${method} · 外部 CI 一致 / 監査 ${r.subject.verdict}。この骨格と初期配分を承認しますか？ ` +
      '回答は草案です。本人確認と署名は Gatekeeper で行います。差し戻しの場合はそこで理由など3項目を記入します。';
    if (Buffer.byteLength(prompt) > 1024 || Buffer.byteLength(canonical(context)) > 4096) throw new Error('HG1 card too large');
    if (typeof ci.merge_sha === 'string') observeCheckpoint(ctx, ci.merge_sha, 'ready_for_checkpoint', r.approval_mode);
    const yes = await ctx.checkpoint({name: 'hg1-' + r.subject_sha256, prompt, context});
    if (typeof yes !== 'boolean') throw new Error('No human response');
    const intent = yes ? {...r.intent, decision: 'Approve'} : {...r.intent, decision: 'Reject',
      'Reject理由': '', '追加制約': '', '方針ヒント': ''};
    const payload = canonical({...intent, checkpoint_run_id: ctx.run.runId});
    const ref = await ctx.evidence(payload);
    if (ref.sha256 !== createHash('sha256').update(payload).digest('hex')) throw new Error('HG1 intent archive mismatch');
    if (typeof ci.merge_sha === 'string') observeCheckpoint(ctx, ci.merge_sha, 'awaiting_human_signature', r.approval_mode);
    return {report: {...r, can_checkpoint: false, status: 'awaiting_human_signature'},
      archive: {'HG1Intent.json': {...ref}}};
  },
};
