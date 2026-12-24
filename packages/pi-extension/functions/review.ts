import { isAbsolute } from 'node:path';
import { cliEnvironment } from './cli.ts';
import { observeReport } from './dashboard.ts';
import { canonical, record as isObject } from './analysis.ts';
import type { JsonValue, WorkflowFunction, WorkflowFunctionContext } from 'pi-extensible-workflows/types';

type Gate = 'hg1_skeleton' | 'hg2_tapeout' | 'distill_epoch';
type Data = Record<string, JsonValue>;
type Context = Readonly<WorkflowFunctionContext>;
type Analyze = (ctx: Context, facts: Data, schemas: JsonValue, extraction: JsonValue) => Promise<Data>;
const commands = {
  hg1_skeleton: 'review --gate hg1_skeleton',
  hg2_tapeout: 'review --gate hg2_tapeout',
  distill_epoch: 'distill --extract',
};
const disabled = (v: Data) => v.can_promote === false && v.can_checkpoint === false &&
  v.can_tapeout === false && v.can_transition === false;

async function inspect(ctx: Context, env: ReturnType<typeof cliEnvironment>, gate: Gate, epoch: number,
                       submission?: Data, measurement?: JsonValue) {
  const { PRISM_MODE: mode, PRISM_CI_SHA: ci } = env;
  if (mode === 'undine' && (gate !== 'hg1_skeleton' || epoch !== 1)) {
    throw new Error('Unsupported project mode or gate');
  }
  const real = mode === 'undine';
  const path = isObject(measurement) && typeof measurement.path === 'string' ? measurement.path : '';
  const pin = isObject(measurement) && typeof measurement.manifest_sha256 === 'string' ? measurement.manifest_sha256 : '';
  if (real && submission && (!isAbsolute(path) || !/^[a-f0-9]{64}$/.test(pin))) throw new Error('Missing original L1 evidence');
  const payload = JSON.stringify(submission ?? {});
  if (Buffer.byteLength(payload) > 65536) throw new Error('Review submission too large');
  // Shell code comes exclusively from this module. Never interpolate any model data or chip path.
  const compile = gate === 'hg1_skeleton' && epoch > 1;
  const operation = compile ? 'epoch-init --from "$PRISM_PREVIOUS"' : commands[gate];
  const extra = real ? ' --engine-root "$PRISM_ENGINE_ROOT" --engine-sha "$PRISM_ENGINE_SHA"' +
    (submission ? ' --evidence "$PRISM_EVIDENCE" --sha256 "$PRISM_MANIFEST"' : '') : '';
  const command = `"$PRISM_CLI" ${operation} --epoch "$PRISM_EPOCH" --mode ${mode} --ci-sha "$PRISM_CI_SHA" --json${extra}`;
  const result = await ctx.shell(submission ? `printf '%s' "$PRISM_INPUT" | ${command} --submission` : command, {
    env: { ...env, PRISM_EPOCH: String(epoch), PRISM_INPUT: payload,
      PRISM_PREVIOUS: `governance/knowledge/epoch_${String(epoch - 1).padStart(3, '0')}.json`,
      PRISM_EVIDENCE: path, PRISM_MANIFEST: pin }, timeoutMs: real ? 240000 : 60000,
  });
  if ((result.exitCode !== 0 && result.exitCode !== 1) || Buffer.byteLength(result.stdout) > 262145) {
    throw new Error('Review blocked: check CLI, clean HEAD, Epoch, evidence and structured outputs');
  }
  const report: JsonValue = JSON.parse(result.stdout);
  const expected = !submission ? ['ready_for_review', 'blocked'] : gate === 'distill_epoch' ? ['mock_draft'] : ['pending_external_ci', 'vetoed'];
  if (!isObject(report) || report.schema !== 'prism.workflow/v1' || report.gate_type !== gate ||
      report.domain !== mode || !disabled(report) || !isObject(report.facts) || !disabled(report.facts) ||
      report.facts.gate_type !== gate || report.facts.domain !== mode || report.facts.ci_sha !== ci ||
      (real && (!isObject(report.measurement) || typeof report.measurement.path !== 'string' ||
        !isAbsolute(report.measurement.path) || typeof report.measurement.manifest_sha256 !== 'string' ||
        !/^[a-f0-9]{64}$/.test(report.measurement.manifest_sha256) || report.facts.engine_sha !== env.PRISM_ENGINE_SHA ||
        (submission && canonical(report.measurement) !== canonical(measurement!)))) ||
      report.facts.epoch !== epoch || typeof report.facts.commit_sha !== 'string' || !/^[a-f0-9]{40}$/.test(report.facts.commit_sha) ||
      typeof report.facts_sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(report.facts_sha256) ||
      report.status !== expected[result.exitCode] || (submission && submission.facts_sha256 !== report.facts_sha256)) {
    throw new Error('Unexpected or inconsistent PRISM workflow response');
  }
  observeReport(ctx, report);
  return { report, facts: report.facts };
}

export function reviewWorkflow(gate: Gate, description: string, analyze: Analyze): WorkflowFunction {
  return {
    description,
    input: { type: 'object', additionalProperties: false, required: gate === 'distill_epoch' ? ['epoch'] : [],
      properties: { epoch: { type: 'integer', minimum: 1, maximum: 32 } } },
    output: { type: 'object', additionalProperties: false, required: ['report', 'archive'],
      properties: { report: { type: 'object' }, archive: { type: 'object' } } },
    async run(args, ctx) {
      const epoch = args.epoch === undefined && gate !== 'distill_epoch' ? 1 : args.epoch;
      if (!ctx.evidence || Object.keys(args).some(k => k !== 'epoch') || typeof epoch !== 'number' ||
          !Number.isSafeInteger(epoch) || epoch < 1 || epoch > 32) throw new Error('Invalid epoch, options or evidence storage');
      ctx.phase(`${gate} · verify HEAD`);
      const env = cliEnvironment();
      const initial = await inspect(ctx, env, gate, epoch);
      const evidence = ctx.evidence;
      const archive: Data = {};
      const save = async (file: string, data: JsonValue) => {
        // Pi pretty-prints objects. Supply bytes as a string to preserve the CLI's canonical JSON hash.
        const ref = await evidence(typeof data === 'string' ? data : canonical(data));
        archive[file] = { ...ref };
        return ref;
      };
      const machine = await save('MachineFacts.json', initial.facts);
      if (machine.sha256 !== initial.report.facts_sha256) throw new Error('MachineFacts archive mismatch');
      let report = initial.report;
      if (report.status === 'ready_for_review') {
        if (gate !== 'hg1_skeleton' && !isObject(report.extraction)) throw new Error('Missing deterministic extraction');
        const analysis = await analyze(ctx, initial.facts, report.schemas, report.extraction);
        ctx.phase(`${gate} · bind evidence`);
        const submission = { ...analysis, facts_sha256: report.facts_sha256 };
        const final = await inspect(ctx, env, gate, epoch, submission, initial.report.measurement);
        if (canonical(initial.facts) !== canonical(final.facts)) throw new Error('Review snapshot changed');
        report = final.report;
        if (gate === 'hg1_skeleton' && report.status === 'pending_external_ci') {
          const ref = await save('HG1Submission.json', submission);
          if (ref.sha256 !== report.submission_sha256) throw new Error('HG1 submission archive mismatch');
        }
        if (gate !== 'hg1_skeleton') {
          if (!isObject(report.knowledge) || !isObject(report.knowledge.packet) ||
              !Array.isArray(report.knowledge.votes) || !Array.isArray(report.vetoed) ||
              report.knowledge.packet.domain !== 'mock' || report.knowledge.packet.can_promote !== false ||
              report.knowledge.packet.commit_sha !== initial.facts.commit_sha || report.knowledge.packet.epoch !== epoch) {
            throw new Error('Invalid or unbound KnowledgePacket');
          }
          // Vetoed prose is not a lesson. Retain only its ID and rejection criteria in the archive.
          await save('EDV.json', { votes: report.knowledge.votes, vetoed: report.vetoed, submission_sha256: report.submission_sha256 });
          await save('KnowledgePacket.json', report.knowledge);
        }
        if (gate !== 'distill_epoch') {
          if (!isObject(report.narrative) || !isObject(report.audit) || !isObject(report.brief)) {
            throw new Error('Incomplete audited brief');
          }
          await save('Narrative.json', report.narrative);
          await save('AuditReport.json', report.audit);
        }
      }
      if (isObject(report.visuals)) {
        const names = gate === 'hg1_skeleton' ? ['WalkingSkeleton'] :
          isObject(initial.facts.evidence) ? Object.keys(initial.facts.evidence) : [];
        for (const [file, html] of Object.entries(report.visuals)) {
          if (!/^[A-Za-z][A-Za-z0-9_]{0,95}\.html$/.test(file) || !names.includes(file.slice(0, -5)) || typeof html !== 'string') {
            throw new Error('Unexpected waveform projection');
          }
          await save(file, html);
        }
        // The manifest references stored HTML; keep markup out of the model-facing result.
        delete report.visuals;
      }
      if (isObject(report.brief) && typeof report.brief.markdown === 'string') {
        await save('review_manifest.md', report.brief.markdown);
      }
      await save('ReviewManifest.json', { report, artifacts: { ...archive } });
      return { report, archive };
    },
  };
}
