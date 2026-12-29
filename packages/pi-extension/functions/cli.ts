import { isAbsolute } from 'node:path';

const revision = (value?: string): value is string =>
  !!value && /^[a-f0-9]{40}$/.test(value) && value !== '0'.repeat(40);

// Capture the trusted launch settings once for both inspection and submission.
export function cliEnvironment() {
  const { PRISM_MODE, PRISM_CLI, PRISM_CI_SHA, PRISM_ENGINE_ROOT, PRISM_ENGINE_SHA } = process.env;
  if (PRISM_MODE !== 'mock' && PRISM_MODE !== 'undine' && PRISM_MODE !== 'chip') {
    throw new Error('Explicit PRISM_MODE required');
  }
  if (!PRISM_CLI || !isAbsolute(PRISM_CLI) || !revision(PRISM_CI_SHA)) {
    throw new Error('External PRISM_CLI and PRISM_CI_SHA required');
  }
  const common: Record<string, string> = { PRISM_CLI, PRISM_CI_SHA, PYTHONPATH: '', PYTHONHOME: '', PYTHONSAFEPATH: '1' };
  if (PRISM_MODE === 'chip') {
    for (const key of ['PRISM_EPOCH_LEDGER', 'PRISM_AMENDMENTS_FOLDER']) {
      const path = process.env[key];
      if (path && isAbsolute(path)) common[key] = path;
    }
  }
  const att = process.env.PRISM_FREEZE_ATTESTATION;
  if (att && isAbsolute(att)) common.PRISM_FREEZE_ATTESTATION = att;
  if (PRISM_MODE === 'mock' || PRISM_MODE === 'chip') return { ...common, PRISM_MODE } as Record<string, string> & { PRISM_MODE: 'mock' | 'chip'; PRISM_CLI: string; PRISM_CI_SHA: string };
  if (!PRISM_ENGINE_ROOT || !isAbsolute(PRISM_ENGINE_ROOT) || !revision(PRISM_ENGINE_SHA) ||
      PRISM_ENGINE_SHA === PRISM_CI_SHA) throw new Error('Distinct Undine engine and CI pins required');
  return { ...common, PRISM_MODE, PRISM_ENGINE_ROOT, PRISM_ENGINE_SHA } as Record<string, string> & { PRISM_MODE: 'undine'; PRISM_CLI: string; PRISM_CI_SHA: string; PRISM_ENGINE_ROOT: string; PRISM_ENGINE_SHA: string };
}
