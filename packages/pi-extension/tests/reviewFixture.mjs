// Stand-in for the Core in workflow-only tests. Real CLI tests cover classification.
import { readFileSync } from 'node:fs';
export function opinions(opts) {
  const doc = JSON.parse(readFileSync(opts.env.PRISM_RALPLAN_FILE, 'utf8'));
  return doc.iterations.flatMap(({ iteration: n, challenger_review: ch, critic_review: cr, oracle_audit_review: oa }) => [
    ...(ch.verdict === 'REVISE' ? [{ issue_id: 'challenger:' + n + ':1', role: 'challenger', iteration: n,
      summary: ch.concerns?.[0], requires_repo_edit: ch.requires_repo_edit ?? false }] : []),
    ...cr.p0_loopholes.map(p => ({ ...p, issue_id: 'critic:' + n + ':' + p.id, role: 'critic', iteration: n, requires_repo_edit: cr.requires_repo_edit })),
    ...(oa?.findings ?? []).filter(p => p.severity !== 'P2').map(p => ({ issue_id: 'oracle:' + n + ':' + p.id,
      role: 'oracle', iteration: n, requires_repo_edit: true })),
  ]);
}

export function response(data) {
  const { issues } = data.facts ?? data;
  return { updates: {}, responses: issues.map(({ issue_id }, i) => ({
    issue_id, response: 'rebutted', evidence_ref: 'planner_blueprint.adr.decision', explanation: 'Response ' + i,
  })) };
}
