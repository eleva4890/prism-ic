import type { WorkflowExtension } from 'pi-extensible-workflows/types';

export const roles = new Set(['prism-architect', 'prism-builder', 'prism-challenger', 'prism-reviewer']);
const modes = {
  plan_charter: ['prism-architect', 'Produce a SearchCharter with distinct topology_class, pareto_anchor and distinctness_rationale. Bias or W/L variations alone are not independent. Anchor current, area and margin extremes, reserve a contrarian slot and quantify forbidden_space and early_abort_criteria.'],
  pre_hg1_plan: ['prism-architect', 'Draft a falsifiable Pre-HG1 mixed-signal blueprint, trade-offs, options, and executable pre-mortem bindings.'],
  pre_hg1_repair: ['prism-architect', 'Fix exactly one Pre-HG1 finding strictly inside governance/ or verify/, returning a canonical patch and handoff without silently relaxing limits or corners.'],
  pre_hg1_challenge: ['prism-challenger', 'Apply HG1 kickoff criteria (4 questions), classify findings into kickoff_blockers / blueprint_revisions / hg2_closure_items, and return PASS when kickoff_blockers is empty.'],
  pre_hg1_critic: ['prism-reviewer', 'Independently audit the Pre-HG1 blueprint and evidence for P0 loopholes, reward-hacking gaps, and macro guards. Return APPROVE or REJECT. Empty findings are valid when supported.'],
  pre_hg1_oracle_audit: ['prism-reviewer', 'Read-only independent audit of verify/ scripts and fixtures for loopholes or reward-hacking; findings close only when a bad fixture fails.'],
  pre_hg1_model_probe: ['*', 'Confirm model availability and quota by returning the exact canonical probe JSON.'],
  work_refine: ['prism-builder', 'Propose a canonical work_design_patch strictly inside the HG1-frozen write_scope to satisfy all required checks and budget allocations. Never modify governance/ or verify/.'],
  work_audit: ['prism-reviewer', 'Independently audit the passing chip Work candidate against frozen contract, corners, budget, and verification integrity. Never approve tapeout or redesign.'],
  edv_distill: ['prism-architect', 'Use only provided evidence to propose scoped deltas. Do not verify them.'],
  edv_verify: ['prism-reviewer', 'Veto unsupported causality, overgeneralization, non-actionable slogans and duplicate or conflicting claims. No rewriting.'],
  hg1_audit: ['prism-reviewer', 'Challenge L1 connectivity, frozen boundaries, initial budgets and watchlist.'],
  hg2_audit: ['prism-reviewer', 'Audit measured L3 closure, ratchet, residual risks and waivers.'],
} as const;

export const prismGuardHooks: Pick<WorkflowExtension, 'agentPreparationHooks' | 'agentSetupHooks'> = {
  agentPreparationHooks: {
    prismGuard: {
      priority: 20,
      optionsSchema: { type: 'object', properties: { prismMode: { type: 'string', enum: Object.keys(modes) } }, additionalProperties: true },
      prepare(config, context) {
        const { role, prismMode } = context.options;
        if (typeof role !== 'string' || !roles.has(role)) {
          if (prismMode !== undefined || (typeof role === 'string' && role.startsWith('prism-'))) {
            throw new Error('Unknown PRISM role');
          }
          return;
        }
        if (!context.projectTrusted) throw new Error('PRISM requires a trusted launch project');
        const model =
          context.defaults.modelAliases[role] ??
          (role === 'prism-challenger' ? context.defaults.modelAliases['prism-architect'] : undefined);
        if (!model) throw new Error(`Missing model alias: ${role}`);
        config.model = model;
        config.skills.push('!*');
        config.extensions.push('!*');
        config.contextFiles = [];
        if (prismMode !== undefined) {
          if (typeof prismMode !== 'string' || !Object.hasOwn(modes, prismMode)) throw new Error('Unknown prismMode');
          const [owner, instruction] = modes[prismMode as keyof typeof modes];
          if (owner !== '*' && owner !== role) throw new Error('Wrong role for prismMode');
          config.systemPromptAppend += `\n${instruction}`;
        }
      },
    },
  },
  agentSetupHooks: {
    prismGuard: {
      priority: 10,
      setup({ options, sessionInput }) {
        if (typeof options.role !== 'string' || !roles.has(options.role)) return;
        // The host supplies resultTool separately. A tool name cannot confer its authority.
        sessionInput.tools = [];
        if (sessionInput.customTools) sessionInput.customTools = [];
      },
    },
  },
};
