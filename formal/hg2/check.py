"""Prove the HG2 decision kernel and exhaust all choices and Boolean inputs against Core."""
from itertools import product
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli'))
from prism_core import chip_epoch, dac_release, decision, epoch, gates, hg2, obligations
from prism_core.canonical import digest
from prover import build, check

HERE = Path(__file__).resolve().parent
THEOREMS = 'ship_iff no_unsigned pivot_iff violation_iff measured_pivot_iff pivot_only blocked all_artifacts_iff release_iff stale_or_changed node_valid_iff valid_chain no_partial no_budget submission_iff ci_fresh_iff no_self_release no_unassigned_release production_iff no_reference_release clearance_iff release_requires_coverage veto_stops_release same_scope_iff release_requires_scope scope_change_stops_release fresh_generation_iff old_receipt_denied chip_epoch_transition_iff epoch3_transition_denied duplicate_transition_denied unaccounted_obligations_denied chip_epoch_work_iff cross_epoch_receipt_or_verifier_denied obligation_predicate_closed_iff numeric_alone_cannot_override_oracle_or_binding contract_limit_violation_denies_closure no_new_finding_cannot_clear_pending mechanical_closure_clears_pending_when_no_new_finding no_closed_without_mechanical_closure obligation_next_open_false_iff'.split()


def compare(exe):
    table = subprocess.check_output([exe], text=True).splitlines()
    expected = []
    for n in range(6):
        for xs in product((False, True), repeat=n):
            reviewed = {f'file{i}': digest(i) for i in range(n)}
            actual = {f'file{i}': digest(i if match else -1) for i, match in enumerate(xs)}
            for a, b in product((False, True), repeat=2):
                valid = gates.admit(a, b, xs)
                ok = decision.release('Ship', True, False, True, a, expected=reviewed,
                                      actual=actual if b else {**actual, 'extra': digest('extra')})
                expected.append(f'vector {n} {a} {b} {valid} {ok}'.lower())
    for choice in (*decision.DECISIONS, 'Unknown'):
        for ready, pivot, verified in product((False, True), repeat=3):
            outcome = decision.effect(choice, ready, pivot, verified)
            row = ' '.join(str(b).lower() for b in (ready, pivot, verified))
            expected.append(f"{choice} {row} {outcome or '-'}")
            for current, archive, tests, lvs in product((False, True), repeat=4):
                zip_roles = dict.fromkeys(('archive', 'tests', 'lvs'), digest(True))
                files = {k: digest(v) for k, v in zip(zip_roles, (archive, tests, lvs), strict=True)}
                result = decision.release(choice, ready, pivot, verified, current, expected=zip_roles, actual=files)
                expected.append(f'preflight {current} {archive} {tests} {lvs} {result}'.lower())
    for fresh, work, budget, integration, clear in product((False, True), repeat=5):
        w = gates.admit(fresh, work, ())
        a = gates.admit(fresh, budget, (w,))
        states = (w, a, gates.admit(fresh, integration, (w, a)))
        ready = decision.tapeout(states[-1], clear)
        expected.append('gates ' + ' '.join(str(b).lower() for b in (fresh, work, budget, integration, clear, *states, ready)))
    for n in range(7):
        for xs in product((False, True), repeat=n):
            for current, verdict, absent in product((False, True), ('PASS', 'WARN', 'VETO', 'UNKNOWN'), ('Fail', 'Unverified')):
                risks = ['Pass' if x else absent for x in xs]
                status = decision.clearance(current, verdict, risks)
                expected.append(f'coverage {n} {str(current).lower()} {verdict} {absent} {str(status).lower()}')
    for generated, measured in product((1, 2**53 - 1), repeat=2):
        for facts in product((False, True), repeat=5):
            current = decision.ci_fresh(generated, measured, *facts)
            expected.append('ci ' + ' '.join(str(b).lower() for b in (generated, measured, *facts, current)))
    profiles = ('ttsky26e', 'ttsky27a', 'ttsky99z', 'ttsky99y')
    for reference, approved, selected in product((False, True), profiles, profiles):
        eligible = dac_release.production_profile(reference, approved, selected)
        expected.append(f'profile {reference} {approved} {selected} {eligible}'.lower())
    limits = (0, 1, 2, 2**53 - 1, 2**53)
    for failed, worst, cap in product((False, True), limits, limits):
        valid = decision.violation(failed, worst, cap)
        expected.append(f'violation {failed} {worst} {cap} {valid}'.lower())
    # One candidate, all eight match patterns per observation, all five boundaries.
    # The runtime call order and short circuits are exercised in test_hg2_ceremony.
    candidate = dict(repo_id=123, repo='test/chip', epoch=1, engine_sha='1'*40, ci_sha='2'*40,
                     lock_sha256=digest('lock'), target={}, head='3'*40, freeze_sha256=digest('freeze'))
    anchor = dict(head=candidate['head'], freeze_sha256=candidate['freeze_sha256'],
                  freeze_scope=hg2.freeze_scope(candidate, {}))
    bindings: list[bool] = []
    for matches in product((False, True), repeat=3):
        live = {k: v if match else '0'*len(v) for (k, v), match in zip(anchor.items(), matches, strict=True)}
        bindings.append(hg2.active(candidate, {}, live))
    files = dict.fromkeys(('archive', 'tests', 'lvs'), digest(True))
    for observations in product(bindings, repeat=5):
        result = decision.release('Ship', True, False, True, all(observations), expected=files, actual=files)
        expected.append(f'binding {result}'.lower())
    for c, o in product((1, 2, 3), repeat=2):
        for f, a, r, b in product((False, True), repeat=4):
            ok = epoch.fresh_generation(c, o, f, a, r, b)
            expected.append(f'epoch {c} {o} {f} {a} {r} {b} {ok}'.lower())
    for fe, te in product((1, 2, 3), repeat=2):
        for pn, pr, oa, dup in product((False, True), repeat=4):
            ok = chip_epoch.chip_epoch_transition_admissible(fe, te, pn, pr, oa, dup)
            expected.append(f'chip_tr {fe} {te} {pn} {pr} {oa} {dup} {ok}'.lower())
    for ae, re_, ve in product((1, 2, 3), repeat=3):
        for pr, nh, nf, vs in product((False, True), repeat=4):
            ok = chip_epoch.chip_epoch_work_admissible(ae, re_, ve, pr, nh, nf, vs)
            expected.append(f'chip_wk {ae} {re_} {ve} {pr} {nh} {nf} {vs} {ok}'.lower())
    for bits in product((False, True), repeat=7):
        ok = obligations.obligation_predicate_closed(*bits)
        expected.append('obl_pred ' + ' '.join(str(b).lower() for b in (*bits, ok)))
    for bits in product((False, True), repeat=3):
        ok = obligations.no_new_finding_preserves_pending(*bits)
        expected.append('nnf_hold ' + ' '.join(str(b).lower() for b in (*bits, ok)))
    for bits in product((False, True), repeat=2):
        ok = obligations.obligation_next_open(*bits)
        expected.append('obl_open ' + ' '.join(str(b).lower() for b in (*bits, ok)))
    check(len(expected) == 144 + 432 + 144 + 252 + 48 + 768 + 32 + 2032 + 128 + 32 + 50 + 32768 + 128 + 8 + 4 and table == expected, 'HG2 policy or enumeration differs')
    print('HG2 Lean/Core agreement on 252 dependency/artifact vectors, 48 decisions, 768 preflights, 32 DAC gate, 2032 coverage, 128 CI, 32 shuttle, 50 counterexample, 32768 scope, 144 reference generation, 144 chip transition, 432 chip work, 128 obligation predicate, 8 NO_NEW_FINDING and 4 obligation_next_open combinations')


if __name__ == '__main__':
    with build(HERE, 'HG2', THEOREMS) as exe:
        compare(exe)
