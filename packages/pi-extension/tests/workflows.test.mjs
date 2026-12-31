import './worker-fixture.mjs';
import test from 'node:test';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
const { prismSkeletonGate } = await import('../functions/prismSkeletonGate.ts');
const { prismTapeoutGate, setActiveToolsReader } = await import('../functions/prismTapeoutGate.ts');
const { prismDistillEpoch } = await import('../functions/prismDistillEpoch.ts');

const { canonical } = await import('../functions/analysis.ts');

// Compare actual shell calls with the literal records accepted by the Python importer.
const [measure, bind, checkpoint] = JSON.parse(execFileSync('python3', ['-E', '-s', '-B', '-c', [
  'import json',
  'from prism_runtime import intake',
  'print(json.dumps([intake.MEASURE, intake.BIND, intake.CHECKPOINT_COMMAND]))',
].join('\n')], { cwd: new URL('../../prism-cli/', import.meta.url), encoding: 'utf8' }));

function assertReviewPrompts(prompts, facts) {
  const expected = JSON.parse(execFileSync('python3', ['-E', '-s', '-B', '-c', [
    'import json, sys',
    'from prism_runtime.intake import review_prompts',
    'print(json.dumps(review_prompts(json.load(sys.stdin), {})))',
  ].join('\n')], { cwd: new URL('../../prism-cli/', import.meta.url), input: JSON.stringify(facts), encoding: 'utf8' }));
  const actual = prompts.map(prompt => {
    const boundary = prompt.lastIndexOf('\n');
    return [prompt.slice(0, boundary), JSON.parse(prompt.slice(boundary + 1))];
  });
  assert.deepEqual(actual, expected);
}

const workflows = [prismSkeletonGate, prismTapeoutGate, prismDistillEpoch];
const pin = 'b'.repeat(40);
process.env.PRISM_MODE = 'mock';
process.env.PRISM_CI_SHA = pin;
process.env.PRISM_CLI = '/trusted/prism';
const disabled = { can_checkpoint: false, can_tapeout: false, can_transition: false, can_promote: false };
function snapshot(gate) {
  const common = { ...disabled, gate_type: gate, domain: 'mock' };
  return { ...common, schema: 'prism.workflow/v1', status: 'ready_for_review', facts_sha256: 'c'.repeat(64),
    facts: { ...common, epoch: 1, ci_sha: pin, commit_sha: 'a'.repeat(40) }, extraction: {},
    schemas: Object.fromEntries(['audit', 'narrative'].map(k => [k, { type: 'object', properties: {}, additionalProperties: false }])) };
}
const bridge = { run: {signal: new AbortController().signal}, phase() {}, evidence: async () => ({ ref: 'local', sha256: 'c'.repeat(64) }), agent() { assert.fail('unexpected model'); },
  checkpoint() { assert.fail('unexpected checkpoint'); } };

test('archive bytes use numeric-looking strings and Unicode code point order, not JS property order', () => {
  const value = { '😀': '日本', '\uE000': [true, null], '2': 0, '10': { '3': 1, '11': -1 } };
  assert.equal(canonical(value), '{"10":{"11":-1,"3":1},"2":0,"\uE000":[true,null],"😀":"日本"}');
  for (const v of [0.01, 2 ** 53, '\udc00']) assert.throws(() => canonical(v), /Invalid canonical/);
});

function undineTest(name, run) {
  test(name, async t => {
    const old = { ...process.env };
    t.after(() => {
      for (const key of ['PRISM_MODE', 'PRISM_ENGINE_SHA', 'PRISM_ENGINE_ROOT', 'PRISM_HG1_REPO_ID', 'PRISM_GATE_UID']) {
        if (old[key] === undefined) delete process.env[key]; else process.env[key] = old[key];
      }
    });
    process.env.PRISM_MODE = 'undine';
    process.env.PRISM_ENGINE_ROOT = '/trusted/engine';
    process.env.PRISM_ENGINE_SHA = 'd'.repeat(40);
    const data = snapshot('hg1_skeleton');
    data.domain = data.facts.domain = 'undine';
    data.facts.engine_sha = process.env.PRISM_ENGINE_SHA;
    data.measurement = { path: '/tmp/native-1', manifest_sha256: 'e'.repeat(64) };
    await run(data, t);
  });
}

undineTest('Work audit refuses unassigned, foreign or changed requests before inference', async (_data, t) => {
  const { mkdtempSync, rmSync, writeFileSync } = await import('node:fs');
  const { tmpdir } = await import('node:os');
  const { join } = await import('node:path');
  const temp = mkdtempSync(join(tmpdir(), 'work-audit-'));
  const file = join(temp, 'request.json');
  const previous = { ...process.env };
  t.after(() => {
    rmSync(temp, { recursive: true, force: true });
    for (const k of ['PRISM_WORK_REVIEW_SHA256', 'PRISM_WORK_REVIEW_FILE']) {
      if (previous[k] === undefined) delete process.env[k]; else process.env[k] = previous[k];
    }
  });
  const sha = data => createHash('sha256').update(data).digest('hex');
  const facts = { schema: 'prism.work-review-facts/v1', checks: {} };
  const request = { schema: 'prism.work-review-request/v1', facts, facts_sha256: sha(canonical(facts)),
    engine_sha: process.env.PRISM_ENGINE_SHA, ci_sha: pin };
  const launch = () => prismTapeoutGate.run({ work_review_sha256: process.env.PRISM_WORK_REVIEW_SHA256 }, bridge);
  process.env.PRISM_WORK_REVIEW_FILE = file;
  process.env.PRISM_WORK_REVIEW_SHA256 = sha(canonical(request));
  writeFileSync(file, 'changed', {mode: 0o600});
  await assert.rejects(launch(), /Changed Work review/);
  await assert.rejects(prismTapeoutGate.run({ work_review_sha256: 'a'.repeat(64) }, bridge), /Unassigned/);
  for (const change of [{engine_sha: 'a'.repeat(40)}, {ci_sha: 'a'.repeat(40)}, {facts_sha256: sha('foreign')}]) {
    const raw = canonical({...request, ...change});
    writeFileSync(file, raw);
    process.env.PRISM_WORK_REVIEW_SHA256 = sha(raw);
    await assert.rejects(launch(), /Different Work review/);
  }
  process.env.PRISM_MODE = 'mock';
  await assert.rejects(launch(), /Unassigned/);
  process.env.PRISM_MODE = 'chip';
  const layer0 = { candidate_id: 'C01', hg1_freeze_intact: true, all_can_tapeout: false };
  const input = { schema: 'prism.chip-review-facts/v1', layer0, reviewer_model: 'test-reviewer' };
  const validChipSchema = { type: 'object', properties: { schema: { type: 'string' } }, additionalProperties: false };
  const assign = () => {
    const body = canonical({ ...request, schema: 'prism.chip-review-request/v1', facts: input,
      instruction: 'Inspect the final evidence', audit_schema: validChipSchema,
      facts_sha256: sha(canonical(input)) });
    writeFileSync(file, body);
    process.env.PRISM_WORK_REVIEW_SHA256 = sha(body);
    return { work_review_sha256: sha(body) };
  };
  await assert.rejects(prismTapeoutGate.run(assign(), bridge), /Unbound HG2/);
  input.layer0_sha256 = sha(canonical(layer0));
  const cli = join(temp, 'prism');
  const src = new URL('../../prism-cli/', import.meta.url).pathname;
  writeFileSync(cli, '#!/bin/sh\ncd "' + src + '" || exit 1\nexec python3 -E -s -B -c "from prism_runtime.cli import main; raise SystemExit(main())" "$@"\n', { mode: 0o700 });
  process.env.PRISM_CLI = cli;
  t.after(() => { process.env.PRISM_CLI = previous.PRISM_CLI; });
  const response = { schema: 'prism.hg2-reviewer-audit/v1', reviewer_model: input.reviewer_model, candidate_id: 'C01',
    verdict: 'BLOCK', integrity_checks: {hg1_oracle_intact: true, test_conditions_valid: true,
      physical_sanity_ok: false, no_margin_cliff: true},
    findings: [{id: 'F-008', basis: 'counterexample', node:'I_top', category:'layout', severity:'P1', summary:'Confirm extraction',
      evidence_ref:'PEX', waiver_id:null}], waivers:[], recommendation:'ITERATE', rationale:'Blocked' };
  await assert.rejects(prismTapeoutGate.run(assign(), { ...bridge, agent: async () => ({
    ...response, verdict: 'ESCALATE_WITH_WAIVERS' }) }));

  // Proposal 2 (K-117): Standard tools enabled stops with 0 agent calls and mentions --tools workflow.
  setActiveToolsReader(() => ['read', 'bash', 'edit', 'write', 'workflow']);
  t.after(() => setActiveToolsReader(null));
  let toolBlockedCalls = 0;
  await assert.rejects(
    prismTapeoutGate.run(assign(), { ...bridge, agent: async () => { toolBlockedCalls++; return response; } }),
    /--tools workflow/,
  );
  assert.equal(toolBlockedCalls, 0);
  setActiveToolsReader(() => ['workflow']);

  // Proposal 2 (K-117): dry_run conforms to WorkflowFunction.output ({report, archive}) with 0 agent calls.
  let dryCalls = 0;
  const dryRes = await prismTapeoutGate.run(
    { ...assign(), dry_run: true },
    { ...bridge, agent: async () => { dryCalls++; return response; } },
  );
  assert.deepEqual(Object.keys(dryRes).sort(), ['archive', 'report']);
  assert.equal(dryRes.report.schema, 'prism.work-review-dry-run/v1');
  assert.equal(dryRes.report.status, 'dry_run_ok');
  assert.deepEqual(dryRes.archive, {});
  assert.equal(dryCalls, 0);

  // Proposal 1 (K-115): Repair invalid waiver_id 'X' -> null in 2 attempts while preserving prior_attempts.
  const badWaiverResp = {
    ...response,
    findings: [{ ...response.findings[0], waiver_id: 'X' }],
  };
  let repairCall = 0;
  const repaired = await prismTapeoutGate.run(assign(), {
    ...bridge,
    agent: async (_prompt, config) => {
      repairCall++;
      if (repairCall === 1) {
        assert.equal(config.label, 'work_review');
        return badWaiverResp;
      }
      assert.equal(config.label, 'work_review_repair_1');
      return response;
    },
  });
  assert.equal(repairCall, 2);
  assert.equal(repaired.report.attempts_used, 2);
  assert.equal(repaired.report.prior_attempts.length, 1);
  assert.deepEqual(repaired.report.audit, response);

  // Proposal 1 (K-115): Changing severity P1 -> P2 during repair MUST abort with DecisionChanged.
  let dcCall = 0;
  await assert.rejects(
    prismTapeoutGate.run(assign(), {
      ...bridge,
      agent: async () => {
        dcCall++;
        if (dcCall === 1) return badWaiverResp;
        return { ...response, findings: [{ ...response.findings[0], severity: 'P2', waiver_id: null }] };
      },
    }),
    /DecisionChanged/,
  );

  // W1-P1-01 & P1-03: Fabricating a waiver or deleting basis during repair aborts with DecisionChanged.
  let fabCall = 0;
  await assert.rejects(
    prismTapeoutGate.run(assign(), {
      ...bridge,
      agent: async () => {
        fabCall++;
        if (fabCall === 1) return badWaiverResp;
        return {
          ...response,
          waivers: [{ id: 'W-01', source: 'F-008', rule: 'r', impact: 'i', reviewer_assessment: 'ACCEPTABLE' }],
          findings: [{ ...response.findings[0], waiver_id: 'W-01' }],
        };
      },
    }),
    /DecisionChanged/,
  );
  let basisCall = 0;
  await assert.rejects(
    prismTapeoutGate.run(assign(), {
      ...bridge,
      agent: async () => {
        basisCall++;
        if (basisCall === 1) return badWaiverResp;
        const fCopy = { ...response.findings[0] };
        delete fCopy.basis;
        return { ...response, findings: [fCopy] };
      },
    }),
    /DecisionChanged/,
  );

  // R2-P1-02: Mismatched reviewer_model MUST abort immediately with 1 agent call (not enter repair).
  let modelCall = 0;
  await assert.rejects(
    prismTapeoutGate.run(assign(), {
      ...bridge,
      agent: async () => {
        modelCall++;
        return { ...response, reviewer_model: 'wrong-alias' };
      },
    }),
    /HG2 reviewer audit failure/,
  );
  assert.equal(modelCall, 1);

  // W1-P2-03.1: Placeholder finding summary aborts immediately without wasting repair retries.
  let phCalls = 0;
  await assert.rejects(
    prismTapeoutGate.run(assign(), {
      ...bridge,
      agent: async () => {
        phCalls++;
        return { ...response, findings: [{ ...response.findings[0], summary: 'TBD' }] };
      },
    }),
    /HG2 reviewer audit failure/,
  );
  assert.equal(phCalls, 1);

  // W1-P3-01: PRISM_HG2_MAX_REPAIRS rejects empty string and non-integers.
  const prevMaxRep = process.env.PRISM_HG2_MAX_REPAIRS;
  for (const badVal of ['', '1.5', '3', '-1']) {
    process.env.PRISM_HG2_MAX_REPAIRS = badVal;
    await assert.rejects(
      prismTapeoutGate.run(assign(), { ...bridge, agent: async () => response }),
      /PRISM_HG2_MAX_REPAIRS must be an integer in \[0, 2\]/,
    );
  }
  // Proposal 1.5: Final validation failure surfaces concrete error and saved_response path.
  process.env.PRISM_HG2_MAX_REPAIRS = '0';
  try {
    await assert.rejects(
      prismTapeoutGate.run(assign(), { ...bridge, agent: async () => badWaiverResp }),
      /saved_response=/,
    );
  } finally {
    if (prevMaxRep === undefined) delete process.env.PRISM_HG2_MAX_REPAIRS;
    else process.env.PRISM_HG2_MAX_REPAIRS = prevMaxRep;
  }

  // W1-P3-02 (Round 2): Update 178 KiB test assertions cleanly; also verify all Wave 1 Round 2 TS invariants.
  // Shared fixture verification (W1-P1-01..03, W1-P1-04, W1-P1-02, W1-P1-08, W1-P2-02, W1-P2-03, W1-P2-05).
  const sharedCases = JSON.parse(readFileSync(new URL('../../prism-cli/tests/fixtures/hg2_audit_wave1_cases.json', import.meta.url), 'utf8'));
  const remapModel = (obj, keepModel = false) => (!keepModel && obj && typeof obj === 'object' && !Array.isArray(obj) && Object.hasOwn(obj, 'reviewer_model')
    ? { ...obj, reviewer_model: input.reviewer_model }
    : obj);
  const w1ValidBlock = remapModel(sharedCases.valid_block);
  const w1BadWid = remapModel(sharedCases.repairable_bad_waiver_id);

  // Use a passing Layer-0 assignment for empty_block so all_can_tapeout=true triggers audit_failure.
  const assignPass = () => {
    const l0Pass = { candidate_id: 'C01', hg1_freeze_intact: true, all_can_tapeout: true };
    const inPass = { schema: 'prism.chip-review-facts/v1', layer0: l0Pass, layer0_sha256: sha(canonical(l0Pass)), reviewer_model: input.reviewer_model };
    const body = canonical({ ...request, schema: 'prism.chip-review-request/v1', facts: inPass,
      instruction: 'Inspect the final evidence', audit_schema: validChipSchema,
      facts_sha256: sha(canonical(inPass)) });
    writeFileSync(file, body);
    process.env.PRISM_WORK_REVIEW_SHA256 = sha(body);
    return { work_review_sha256: sha(body) };
  };

  // W1-P1-03, W1-P1-01, R2-P1-02, R2-P1-04: Every unrepairable/incomplete/placeholder case terminates after EXACTLY 1 agent() call.
  for (const uc of sharedCases.unrepairable_cases) {
    let uCalls = 0;
    const expectedErr = uc.name === 'null_response'
      ? /Invalid or interrupted Worker transaction|HG2 reviewer audit failure/
      : /HG2 reviewer audit failure/;
    const reqArgs = uc.name === 'empty_block' ? assignPass() : assign();
    await assert.rejects(
      prismTapeoutGate.run(reqArgs, { ...bridge, agent: async () => { uCalls++; return remapModel(uc.payload, uc.keep_model === true); } }),
      expectedErr,
      `expected immediate audit failure for ${uc.name}`,
    );
    assert.equal(uCalls, 1, `expected 1 agent call for ${uc.name}`);
  }

  // R2-P1-01: Dotted/array-like/nested unknown property names MUST NOT leak into repair prompt banner!
  for (const ucase of sharedCases.unknown_property_cases) {
    let uCall = 0;
    let repairPrompt = '';
    const badObj = ucase.parent === 'root'
      ? { ...w1ValidBlock, [ucase.key]: 1 }
      : { ...w1ValidBlock, findings: [{ ...w1ValidBlock.findings[0], [ucase.key]: 1 }] };
    const repairedU = await prismTapeoutGate.run(assign(), {
      ...bridge,
      agent: async (p) => {
        uCall++;
        if (uCall === 2) repairPrompt = p;
        return uCall === 1 ? badObj : w1ValidBlock;
      },
    });
    assert.equal(uCall, 2);
    assert.deepEqual(repairedU.report.audit, w1ValidBlock);
    assert.ok(repairPrompt.includes(`- ${ucase.expected_path} [unexpected_property]`), `missing safe path for ${ucase.name}`);
    const bannerPart = repairPrompt.slice(0, repairPrompt.lastIndexOf('\n'));
    for (const tok of ucase.forbidden_tokens) {
      assert.ok(!bannerPart.includes(tok), `forbidden token ${tok} leaked into banner for ${ucase.name}`);
    }
  }

  // R2-P2-07: Non-BMP Unicode rationale (152 code points) repairs cleanly in 2 calls; 301 code points fails immediately!
  const u152 = sharedCases.unicode_rationale_cases.valid_152_cp;
  let u152Calls = 0;
  const u152Res = await prismTapeoutGate.run(assign(), {
    ...bridge,
    agent: async () => {
      u152Calls++;
      return u152Calls === 1 ? { ...w1BadWid, rationale: u152 } : { ...w1ValidBlock, rationale: u152 };
    },
  });
  assert.equal(u152Calls, 2);
  assert.equal(u152Res.report.audit.rationale, u152);
  let u301Calls = 0;
  await assert.rejects(
    prismTapeoutGate.run(assign(), {
      ...bridge,
      agent: async () => { u301Calls++; return { ...w1BadWid, rationale: '🔍'.repeat(301) }; },
    }),
    /HG2 reviewer audit failure/,
  );
  assert.equal(u301Calls, 1);

  // W1-P1-04 & R2-P1-05: Validator CLI failures AND contradictory envelopes abort with 0 extra LLM calls.
  const savedCli = process.env.PRISM_CLI;
  const envBase = (obj) => `#!/bin/sh\ncat <<'EOF'\n${JSON.stringify(obj)}\nEOF\n`;
  for (const [label, scriptBody] of [
    ['exit2', '#!/bin/sh\necho "diagnosis unavailable" >&2\nexit 2\n'],
    ['malformed_json', '#!/bin/sh\necho "NOT-JSON"\nexit 0\n'],
    ['exit1_valid_true', `${envBase({ schema: 'prism.structured-validation/v1', target_schema: 'hg2_reviewer_audit', valid: true, error_count: 1, payload_sha256: '', errors: [{ path: '$', code: 'x', message: 'm' }] })}exit 1\n`],
    ['wrong_target_schema', `${envBase({ schema: 'prism.structured-validation/v1', target_schema: 'work_audit', valid: false, error_count: 1, payload_sha256: '', errors: [{ path: '$', code: 'invalid_hg2_audit', message: 'm' }] })}exit 1\n`],
    ['bad_payload_sha', `${envBase({ schema: 'prism.structured-validation/v1', target_schema: 'hg2_reviewer_audit', valid: true, error_count: 0, payload_sha256: '0'.repeat(64), errors: [] })}exit 0\n`],
    ['missing_envelope_fields', `${envBase({ schema: 'prism.structured-validation/v1', valid: true, errors: [] })}exit 0\n`],
  ]) {
    const badCli = join(temp, `bad-cli-${label}`);
    writeFileSync(badCli, scriptBody, { mode: 0o700 });
    process.env.PRISM_CLI = badCli;
    let cCalls = 0;
    const promptsSeen = [];
    await assert.rejects(
      prismTapeoutGate.run(assign(), { ...bridge, agent: async (p) => { cCalls++; promptsSeen.push(p); return w1ValidBlock; } }),
      /validator CLI/,
      `expected CLI abort for ${label}`,
    );
    assert.equal(cCalls, 1, `CLI failure ${label} must not trigger extra LLM calls`);
    assert.ok(!promptsSeen.join('\n').includes('diagnosis unavailable'));
  }
  process.env.PRISM_CLI = join(temp, 'does-not-exist-cli');
  let enoentCalls = 0;
  await assert.rejects(
    prismTapeoutGate.run(assign(), { ...bridge, agent: async () => { enoentCalls++; return w1ValidBlock; } }),
    /validator CLI/,
  );
  assert.equal(enoentCalls, 1);
  process.env.PRISM_CLI = savedCli;

  // W1-P1-02: Swapping evidence_ref, rationale, or valid integrity_finding_ids during repair aborts with DecisionChanged.
  const fExtra = { id: 'F-009', severity: 'P2', basis: 'insufficient_evidence', node: 'I_top', category: 'docs', evidence_ref: 'DOC', summary: 'Other note', waiver_id: null };
  const badWidTwo = { ...w1BadWid, findings: [...w1BadWid.findings, fExtra] };
  const fixedTwo = { ...w1ValidBlock, findings: [...w1ValidBlock.findings, fExtra] };
  for (const [mutName, mutate] of [
    ['evidence_ref', obj => ({ ...obj, findings: [{ ...obj.findings[0], evidence_ref: 'OTHER' }, obj.findings[1]] })],
    ['rationale', obj => ({ ...obj, rationale: 'Rewritten rationale.' })],
    ['integrity_finding_ids', obj => ({ ...obj, integrity_finding_ids: { physical_sanity_ok: ['F-009'] } })],
  ]) {
    let mCalls = 0;
    await assert.rejects(
      prismTapeoutGate.run(assign(), {
        ...bridge,
        agent: async () => { mCalls++; return mCalls === 1 ? badWidTwo : mutate(fixedTwo); },
      }),
      /DecisionChanged/,
      `expected DecisionChanged for ${mutName}`,
    );
  }

  // W1-P2-02: Explicit dry_run: false MUST be rejected!
  await assert.rejects(
    prismTapeoutGate.run({ ...assign(), dry_run: false }, bridge),
    /dry_run/,
  );

  // W1-P2-03 & R2-P2-02: dry_run: true rejects missing/whitespace instruction, missing/empty audit_schema, and bad PRISM_HG2_MAX_REPAIRS!
  const assignCustom = (overrides = {}, removeKeys = []) => {
    const obj = {
      ...request, schema: 'prism.chip-review-request/v1', facts: input,
      instruction: 'Inspect the final evidence', audit_schema: validChipSchema,
      facts_sha256: sha(canonical(input)),
      ...overrides,
    };
    for (const k of removeKeys) delete obj[k];
    const body = canonical(obj);
    writeFileSync(file, body);
    process.env.PRISM_WORK_REVIEW_SHA256 = sha(body);
    return { work_review_sha256: sha(body) };
  };
  await assert.rejects(prismTapeoutGate.run({ ...assignCustom({}, ['instruction']), dry_run: true }, bridge), /instruction/);
  await assert.rejects(prismTapeoutGate.run({ ...assignCustom({ instruction: '   ' }), dry_run: true }, bridge), /instruction/);
  await assert.rejects(prismTapeoutGate.run({ ...assignCustom({}, ['audit_schema']), dry_run: true }, bridge), /audit_schema/);
  await assert.rejects(prismTapeoutGate.run({ ...assignCustom({ audit_schema: {} }), dry_run: true }, bridge), /Missing CLI schema: audit|audit_schema/);
  await assert.rejects(prismTapeoutGate.run({ ...assignCustom({ audit_schema: { type: 'object', properties: {}, additionalProperties: false } }), dry_run: true }, bridge), /audit_schema/);
  process.env.PRISM_HG2_MAX_REPAIRS = '3';
  await assert.rejects(prismTapeoutGate.run({ ...assign(), dry_run: true }, bridge), /PRISM_HG2_MAX_REPAIRS/);
  delete process.env.PRISM_HG2_MAX_REPAIRS;

  // W1-P1-08: Request file inside chip checkout, linked worktree, or .git admin dir MUST be rejected in Pi with 0 agent calls!
  const savedCwd = process.cwd();
  const fakeChip = join(temp, 'fake-chip-repo');
  const fakeLinkedWt = join(temp, 'fake-linked-wt');
  mkdirSync(fakeChip);
  execFileSync('git', ['init', '-q', fakeChip]);
  writeFileSync(join(fakeChip, 'README.md'), 'x\n');
  execFileSync('git', ['-C', fakeChip, 'add', 'README.md']);
  execFileSync('git', ['-C', fakeChip, '-c', 'user.name=t', '-c', 'user.email=t@e', 'commit', '-q', '-m', 'init']);
  execFileSync('git', ['-C', fakeChip, 'worktree', 'add', '-q', '-b', 'wt1', fakeLinkedWt]);
  // R2-P2-04: Poisoned inherited GIT_DIR/GIT_WORK_TREE MUST NOT bypass linked-worktree rejection!
  const poisonRepo = join(temp, 'poison-repo');
  mkdirSync(poisonRepo);
  execFileSync('git', ['init', '-q', poisonRepo]);
  const validReqBytes = canonical({
    ...request, schema: 'prism.chip-review-request/v1', facts: input,
    instruction: 'Inspect the final evidence', audit_schema: validChipSchema,
    facts_sha256: sha(canonical(input)),
  });
  const prevWrFile = process.env.PRISM_WORK_REVIEW_FILE;
  const prevWrPin = process.env.PRISM_WORK_REVIEW_SHA256;
  const prevGitDir = process.env.GIT_DIR;
  const prevGitWt = process.env.GIT_WORK_TREE;
  process.chdir(fakeChip);
  process.env.GIT_DIR = join(poisonRepo, '.git');
  process.env.GIT_WORK_TREE = poisonRepo;
  try {
    for (const badPath of [join(fakeChip, 'req.json'), join(fakeLinkedWt, 'req.json'), join(fakeChip, '.git', 'req.json')]) {
      writeFileSync(badPath, validReqBytes, { mode: 0o600 });
      process.env.PRISM_WORK_REVIEW_FILE = badPath;
      process.env.PRISM_WORK_REVIEW_SHA256 = sha(validReqBytes);
      let irCalls = 0;
      await assert.rejects(
        prismTapeoutGate.run({ work_review_sha256: sha(validReqBytes) }, { ...bridge, agent: async () => { irCalls++; return w1ValidBlock; } }),
        /outside all chip worktrees/,
      );
      assert.equal(irCalls, 0);
    }
  } finally {
    process.chdir(savedCwd);
    process.env.PRISM_WORK_REVIEW_FILE = prevWrFile;
    process.env.PRISM_WORK_REVIEW_SHA256 = prevWrPin;
    if (prevGitDir === undefined) delete process.env.GIT_DIR;
    else process.env.GIT_DIR = prevGitDir;
    if (prevGitWt === undefined) delete process.env.GIT_WORK_TREE;
    else process.env.GIT_WORK_TREE = prevGitWt;
  }

  // W1-P2-05: Strict isolated HOME rejects non-existent and world-writable directories with 0 agent calls!
  const prevStrict = process.env.PRISM_AUDIT_PREFLIGHT_STRICT;
  const prevHome = process.env.HOME;
  process.env.PRISM_AUDIT_PREFLIGHT_STRICT = '1';
  process.env.HOME = '/var/tmp/prism-pi.ZZZZZZZZ';
  try {
    let hCalls = 0;
    await assert.rejects(
      prismTapeoutGate.run(assign(), { ...bridge, agent: async () => { hCalls++; return w1ValidBlock; } }),
      /isolated_home/,
    );
    assert.equal(hCalls, 0);
  } finally {
    if (prevStrict === undefined) delete process.env.PRISM_AUDIT_PREFLIGHT_STRICT;
    else process.env.PRISM_AUDIT_PREFLIGHT_STRICT = prevStrict;
    if (prevHome === undefined) delete process.env.HOME;
    else process.env.HOME = prevHome;
  }

  // Normal single-attempt pass preserves exact 4-key report shape.
  const result = await prismTapeoutGate.run(assign(), { ...bridge, agent: async (prompt, config) => {
    assert.deepEqual(config.tools, ['!*']);
    assert.deepEqual(config.contextFiles, []);
    assert.equal(config.retries, 0);
    assert.equal(config.role, 'prism-reviewer');
    assert.ok(prompt.includes(input.layer0_sha256));
    return response;
  } });
  assert.deepEqual(result.report.audit, response);
  assert.equal(Object.hasOwn(result.report, 'prior_attempts'), false);
  assert.deepEqual(result.archive, {});
});

undineTest('missing mode or untrusted pins stop before shell, agent and checkpoint', async () => {
  const ctx = { ...bridge, shell() { assert.fail('unexpected shell'); } };
  delete process.env.PRISM_MODE;
  await assert.rejects(prismSkeletonGate.run({}, ctx), /PRISM_MODE/);
  process.env.PRISM_MODE = 'undine';
  for (const value of [pin, '0'.repeat(40), 'short']) {
    process.env.PRISM_ENGINE_SHA = value;
    await assert.rejects(prismSkeletonGate.run({}, ctx), /engine and CI pins/);
  }
  process.env.PRISM_ENGINE_SHA = 'd'.repeat(40);
  delete process.env.PRISM_ENGINE_ROOT;
  await assert.rejects(prismSkeletonGate.run({}, ctx), /engine and CI pins/);
});

undineTest('only verified native CI reaches the human checkpoint, neither answer is an approval', async () => {
  process.env.PRISM_HG1_REPO_ID = '123';
  process.env.PRISM_GATE_UID = '1000';
  const sha = data => createHash('sha256').update(data).digest('hex');
  const ci = {domain: 'undine', gate: 'prism.undine-hg1-ci/v1', repository_id: 123, pr: 7,
    repository: 'eleva4890/prism-stage0-dac4', merge_sha: 'a'.repeat(40), run_id: 321, attempt: 1,
    ci_sha: pin, engine_sha: process.env.PRISM_ENGINE_SHA};
  const subject = {schema: 'prism.personal-hg1-subject/v1', domain: 'undine', ci, approver: 'chief', verdict: 'WARN'};
  const subject_sha256 = sha(canonical(subject));
  const report = {...disabled, schema: 'prism.personal-hg1-state/v1', domain: 'undine', status: 'ready_for_checkpoint',
    can_checkpoint: true, human_decision: null, work_released: false, g1_frozen: false, can_merge: false,
    subject, subject_sha256, approval_mode: 'strict', context: '電流余裕 395495 nA',
    intent: {schema: 'prism.personal-hg1/v1', issued_at: 123, subject, subject_sha256, sequence: 1, previous: null, approver: 'chief'}};
  const args = {epoch: 1, checkpoint: true};
  let reply = report, calls = 0, choice, vote;
  const ctx = {...bridge, run: {...bridge.run, runId: '12345678-0000-4000-8000-123456789012'},
    async shell(command, { timeoutMs }) {
      assert.equal(command, checkpoint);
      assert.equal(timeoutMs, 240_000);
      assert.doesNotMatch(command, /--signature|--decision|--activate/);
      return {exitCode: 0, stdout: JSON.stringify(reply)};
    },
    async checkpoint(card) {
      calls++;
      assert.ok(Buffer.byteLength(card.prompt) <= 1024 && Buffer.byteLength(JSON.stringify(card.context)) <= 4096);
      assert.equal(card.context.subject, subject_sha256);
      assert.match(card.prompt, reply.approval_mode === 'strict' ? /Strict（YubiKey）/ : /trustful（端末の専用鍵）/);
      return choice;
    },
    async evidence(payload) { vote = JSON.parse(payload); return {sha256: sha(payload)}; }};
  for (const bad of [{approval_mode: 'unknown'}, {approval_mode: undefined},
                     {schema: 'prism.hg1-state/v1'}, {intent: {...report.intent, sequence: 0}},
                     {intent: {...report.intent, subject: {}}}, {can_checkpoint: false}, {status: 'matched'}, {domain: 'mock'}, {subject_sha256: 'a'.repeat(64)},
                     {subject: {...subject, verdict: 'VETO'}}, {work_released: true}, {context: 'あ'.repeat(1400)}]) {
    reply = {...report, ...bad};
    await assert.rejects(prismSkeletonGate.run(args, ctx));
  }
  assert.equal(calls, 0);
  for (const approval_mode of ['strict', 'trustful']) for (choice of [true, false]) {
    reply = {...report, approval_mode};
    const res = await prismSkeletonGate.run(args, ctx);
    assert.equal(res.report.approval_mode, approval_mode);
    assert.equal(res.report.status, 'awaiting_human_signature');
    assert.equal(res.report.human_decision, null);
    assert.equal(vote.decision, choice ? 'Approve' : 'Reject');
    assert.equal(vote.checkpoint_run_id, ctx.run.runId);
    assert.equal(vote.subject_sha256, subject_sha256);
    assert.equal('追加制約' in vote, !choice);
  }
  process.env.PRISM_MODE = 'mock';
  await assert.rejects(prismSkeletonGate.run(args, ctx));
  assert.equal(calls, 4);
});

undineTest('Undine HG1 pins one native run across review, rejects fallback and never enters HG2',
  async data => {
    const { measurement } = data;
    let calls = 0;
    const roles = [];
    const prompts = [];
    const ctx = { ...bridge, agent: async (prompt, options) => {
      prompts.push(prompt);
      roles.push(options.role);
      assert.equal(options.timeoutMs, 600_000);
      assert.equal(options.retries, 0);
      assert.deepEqual(options.tools, ['!*']);
      assert.equal('maxTokens' in options, false);
      assert.equal('budget' in options, false);
      return {};
    }, shell: async (cmd, {env, timeoutMs}) => {
      calls++;
      assert.equal(timeoutMs, 240_000);
      const final = calls === 3;
      assert.equal(cmd, final ? bind : measure);
      assert.equal(cmd.includes('--evidence'), final);
      if (final) {
        assert.equal(env.PRISM_EVIDENCE, measurement.path);
        assert.equal(env.PRISM_MANIFEST, measurement.manifest_sha256);
        data.status = 'pending_external_ci';
        Object.assign(data, { audit: {}, narrative: {}, brief: {}, submission_sha256: 'c'.repeat(64) });
      }
      return { exitCode: 0, stdout: JSON.stringify(calls === 1 ? snapshot('hg1_skeleton') : data) };
    } };
    await assert.rejects(prismTapeoutGate.run({}, ctx), /Unsupported/);
    await assert.rejects(prismSkeletonGate.run({}, ctx), /Unexpected/);
    const { report } = await prismSkeletonGate.run({}, ctx);
    assert.equal(calls, 3);
    assert.deepEqual(roles, ['prism-architect', 'prism-reviewer']);
    assertReviewPrompts(prompts, data.facts);
    assert.equal(report.can_checkpoint, false);
    assert.deepEqual(report.measurement, measurement);
  });

undineTest('DAC HG1 uses DAC evidence scope for both roles and never archives a vetoed submission', async data => {
  data.facts.recipe = 'dac4-tran/v1';
  const prompts = [];
  const ctx = { ...bridge,
    async agent(prompt) { prompts.push(prompt); return {}; },
    async shell(cmd) {
      const final = cmd.includes('--submission');
      const audited = { ...data, status: 'vetoed', audit: { verdict: 'VETO' }, narrative: {}, brief: {} };
      return { exitCode: final ? 1 : 0, stdout: JSON.stringify(final ? audited : data) };
    } };
  const {report, archive} = await prismSkeletonGate.run({epoch: 1}, ctx);
  assert.equal(prompts.length, 2);
  assertReviewPrompts(prompts, data.facts);
  for (const prompt of prompts) {
    assert.match(prompt, /Local L1 DAC only/);
    assert.doesNotMatch(prompt, /ideal bias|partial RTL/);
  }
  assert.equal(report.status, 'vetoed');
  assert.equal(report.can_checkpoint, false);
  assert.ok(!('HG1Submission.json' in archive));
});

undineTest('Undine HG1 timeout at either role stops without retry, submission or partial audit',
  async data => {
    for (const stop of [1, 2]) {
      const agents = [], saved = [];
      let reads = 0;
      const timeout = Object.assign(new Error('Agent attempt timed out'), { code: 'AGENT_TIMEOUT' });
      const ctx = { ...bridge,
        async shell(cmd) {
          assert.doesNotMatch(cmd, /--submission/);
          reads++;
          return { exitCode: 0, stdout: JSON.stringify(data) };
        },
        async evidence(bytes) { saved.push(bytes); return bridge.evidence(); },
        async agent(_, options) {
          agents.push(options.role);
          if (agents.length === stop) throw timeout;
          return {};
        },
      };
      await assert.rejects(prismSkeletonGate.run({epoch: 1}, ctx), error => error === timeout);
      assert.equal(reads, 1);
      assert.deepEqual(agents, ['prism-architect', 'prism-reviewer'].slice(0, stop));
      assert.deepEqual(saved, [canonical(data.facts)]);
    }
  });

test('missing CLI schema stops before inference', async () => {
  const shell = async () => ({ exitCode: 0, stdout: JSON.stringify({ ...snapshot('hg1_skeleton'), schemas: {} }) });
  await assert.rejects(prismSkeletonGate.run({}, { ...bridge, shell }), /Missing CLI schema/);
});

test('no caller-supplied authority, mode, model, evidence paths or command input', async () => {
  for (const wf of workflows) {
    for (const bad of [{epoch: 0}, {epoch: '1'}, {epoch: 33}, {epoch: 1, model: 'other'}, {epoch: 1, approved: true},
      {epoch: 1, can_checkpoint: true}, {epoch: 1, mode: 'official'}, {epoch: 1, evidence: '../fake.json'},
      {epoch: 1, timeoutMs: null}, {epoch: 1, maxTokens: 4096}]) {
      await assert.rejects(wf.run(bad, bridge), /Invalid epoch/);
    }
    await assert.rejects(wf.run({epoch: 1}, {}), /evidence storage/);
  }
  await assert.rejects(prismDistillEpoch.run({}, bridge), /Invalid epoch/);
});

test('invalid response, stale pin or grant attempt stops before AI or a human gate', async () => {
  for (const change of [r => r.can_checkpoint = true, r => r.facts.can_tapeout = true,
    r => r.domain = 'official', r => r.gate_type = 'hg2_tapeout', r => r.facts.ci_sha = 'a'.repeat(40),
    r => r.facts.epoch++, r => r.status = 'approved']) {
    const r = snapshot('hg1_skeleton');
    change(r);
    const shell = async () => ({ exitCode: 0, stdout: JSON.stringify(r) });
    await assert.rejects(prismSkeletonGate.run({}, { ...bridge, shell }), /Unexpected/);
  }
});

test('tampered machine archive stops before inference', async () => {
  const shell = async () => ({ exitCode: 0, stdout: JSON.stringify(snapshot('hg1_skeleton')) });
  const evidence = async () => ({ sha256: '0'.repeat(64) });
  await assert.rejects(prismSkeletonGate.run({}, { ...bridge, shell, evidence }), /archive mismatch/);
});

test('machine blockers prevent all agent calls; advisory output stays separate from facts', async () => {
  for (const [i, gate] of ['hg1_skeleton', 'hg2_tapeout', 'distill_epoch'].entries()) {
    const shell = async () => ({ exitCode: 1, stdout: JSON.stringify({ ...snapshot(gate), status: 'blocked' }) });
    const { report, archive } = await workflows[i].run({epoch: 1}, { ...bridge, shell });
    assert.equal(report.status, 'blocked');
    assert.deepEqual(Object.keys(archive), ['MachineFacts.json', 'ReviewManifest.json']);
  }
});

test('AI text is data, never a shell command; snapshot drift during review fails closed', async () => {
  const data = snapshot('hg1_skeleton');
  const calls = [];
  const ctx = { ...bridge, agent: async (_, options) => {
    calls.push([options.role, options.prismMode]);
    assert.equal(options.timeoutMs, 120_000);
    assert.deepEqual(options.tools, ['!*']);
    return { text: '$(do-not-run)' };
  }, shell: async (cmd, {env}) => {
    assert.ok(!cmd.includes('do-not-run'));
    if (cmd.includes('--submission')) {
      assert.equal(JSON.parse(env.PRISM_INPUT).narrative.text, '$(do-not-run)');
      data.facts.commit_sha = 'e'.repeat(40);
      data.status = 'pending_external_ci';
    }
    return { exitCode: 0, stdout: JSON.stringify(data) };
  } };
  await assert.rejects(prismSkeletonGate.run({}, ctx), /snapshot changed/);
  assert.deepEqual(calls, [['prism-architect', undefined], ['prism-reviewer', 'hg1_audit']]);
});
