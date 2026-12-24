## Summary
- What changed and why?

## Boundary & Safety Checklist
- [ ] Preserves `prism_core` / `prism_runtime` / `adapters` / Pi boundaries
- [ ] No fail-open fallback, mock substitution on failure, or synthesized approvals/receipts
- [ ] No secrets, personal paths, or raw model transcripts committed

## Verification
State clearly what was **executed**, **skipped**, or **not run** (do not conflate simulated responses with real inference or local replay with GitHub Actions):
- [ ] `tools/check-static.sh`
- [ ] Python unit tests (`packages/prism-cli/tests`, `ci/undine`)
- [ ] `tests/test_docs.py`
- [ ] Lean 4 proofs (`formal/{hg1,hg2,budget,dag}/check.py`)
- [ ] Pi tests (`packages/pi-extension`)
