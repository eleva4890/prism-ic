"""Audit the budget theorems and compare their executable definitions with the shipped Core functions."""
from hashlib import sha256
from itertools import product
from pathlib import Path
from random import Random
import subprocess
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli'))
from prism_core import atomic, budget, dac_work, meso
from prism_core.canonical import digest
from prover import build, check

HERE = Path(__file__).resolve().parent
THEOREMS = """root_spec le_root used_verdict ceil_verdict ppm_sign blocks_compose leave_best leave_none
prior_counts_safe transfer_safe transfer_closes step_bounded chain_bounded pairs_length applicable_iff veto_stops""".split()
AXES = budget.BUDGET
SAFE = 2**53


def ask(exe, requests):
    lines = '\n'.join(' '.join(map(str, r)) for r in requests) + '\n'
    return subprocess.check_output([exe], input=lines, text=True).splitlines()


def refuses(function, *args):
    try:
        function(*args)
    except ValueError:
        return True
    return False


def totals(exe, random):
    """All small vectors, then values around perfect squares and the JSON integer limit."""
    cases: list[tuple[Any, ...]] = [(rule, limit, *values) for rule in ('Sum', 'RSS') for size in range(4)
             for values in product(range(6), repeat=size) for limit in range(9)]
    for _ in range(4000):
        size, top = random.randint(1, 5), random.choice((100, 10**6, SAFE-1))
        values = [random.randint(0, top) for _ in range(size)]
        squares = budget.isqrt(sum(v*v for v in values))
        for near in (sum(values), squares):
            limit = min(max(near + random.randint(-2, 2), 0), SAFE-1)
            cases += [(rule, limit, *values) for rule in ('Sum', 'RSS')]
    # Exact Pythagorean and nearly exact sums. Floating point roots would lose the last unit.
    for scale in (1, 10**6, 2**50):
        cases += [('RSS', 5*scale + d, 3*scale, 4*scale + e) for d in (-1, 0, 1) for e in (0, 1)]
    cases += [('Sum', SAFE-1, SAFE//2, SAFE//2 + d) for d in (-1, 0)]
    refused = 0
    for (rule, limit, *values), line in zip(cases, ask(exe, [(c[0].lower(), *c[1:]) for c in cases]), strict=True):
        used, fits, exact = line.split()
        try:
            row = budget.combine(rule, values, limit)
        except ValueError:
            refused += 1
            check(int(used) >= SAFE, f'Core refused a representable total: {rule} {limit} {values}')
            continue
        check(int(used) < SAFE, f'Core accepted an unsafe total: {rule} {limit} {values}')
        expected = {'used_ceil': int(used), 'remaining_floor': limit-int(used), 'over': fits == 'false'}
        if rule == 'RSS':
            expected.update(sum_squares=exact, remaining_squared=str(limit*limit-int(exact)))
        check(row == expected, f'divergent total: {rule} {limit} {values}')
    check(refused > 0, 'missing out-of-range totals')
    for rule, values, limit in (('Max', [1], 1), ('Sum', [-1], 1), ('Sum', [1], -1), ('RSS', [1.0], 1),
                                ('Sum', [True], 1), ('Sum', [0], SAFE), ('RSS', [SAFE], 0)):
        check(refuses(budget.combine, rule, values, limit), f'invalid quantity accepted: {rule} {values} {limit}')
    print(f'{len(cases)} totals agree, {refused} outside the JSON integer range')


def rounding(exe, random):
    powers = [(na, mv) for na in (0, 1, 999, 1000, 1001, 499999, 500000) for mv in (1, 999, 1000, 1001, 1800)]
    rows = {axis: SAFE-1 for axis in ('static_na', 'static_nw')}
    plan = {'allocations': {'W_dac': rows}, 'total': rows}
    for (na, mv), line in zip(powers, ask(exe, [('ceil', na*mv, 1000) for na, mv in powers]), strict=True):
        check(dac_work.audit(plan, na, mv)['total']['static_nw']['used_ceil'] == int(line), f'divergent power {na} {mv}')
    margins = [(m, n) for m in range(-20, 21) for n in (1, 2, 3, 7, 10**6, 10**6+1)]
    margins += [(random.randint(-10**6, 10**6), random.randint(1, 10**9)) for _ in range(2000)]
    for (margin, limit), line in zip(margins, ask(exe, [('ppm', *m) for m in margins]), strict=True):
        check(atomic._ppm(margin, limit) == int(line), f'divergent margin {margin} {limit}')
    print(f'{len(powers)} unit conversions and {len(margins)} margins agree')


def audited(plan, receiver, demand, measured):
    blocks: dict[str, Any] = {k: {'status': 'Valid', 'unlocked': True, 'measured': None if k == receiver else measured,
                  'receipt_sha256': None if k == receiver else 'receipt'} for k in plan['allocations']}
    return {'exhausted': {'node': receiver, 'budget': demand}, 'budget_sha256': digest(plan),
            'epoch': plan['epoch'], 'blocks': blocks}


def product_transfer(plan, audit, donor):
    try:
        return budget.transfer(plan, audit, donor)
    except ValueError:
        return None


def preconditions(plan, audit, donor):
    """Lean starts after these checks, so an otherwise acceptable request must fail each of them here."""
    receiver = audit['exhausted']['node']
    yield {**audit, 'exhausted': None}, donor
    yield {**audit, 'budget_sha256': 'other'}, donor
    yield {**audit, 'epoch': 2}, donor
    yield audit, None
    yield audit, 'W_unknown'
    for node, change in ((receiver, {'unlocked': False}), (receiver, {'measured': audit['blocks'][donor]['measured']}),
                         (donor, {'unlocked': False}), (donor, {'measured': None}), (donor, {'status': 'Stale'}),
                         (donor, {'receipt_sha256': None})):
        yield {**audit, 'blocks': {**audit['blocks'], node: {**audit['blocks'][node], **change}}}, donor


def transfers(exe, random):
    """Chains of requests on small plans, where every kind of refusal and rounding is frequent."""
    requests, actual = [], []
    longest = refused = overdrawn = 0
    for _ in range(2500):
        names = [f'W_{i}' for i in range(random.randint(2, 4))]
        allocations = {k: {a: random.randint(1, 9) for a in AXES} for k in names}
        slack = random.choice((0, 0, 0, 1, 2))
        total = {a: budget.aggregate(a, [v[a] for v in allocations.values()], 0)['used_ceil'] + slack for a in AXES}
        if random.random() < .05:
            total['noise_uv'] = max(1, total['noise_uv'] - 1)
        plan: dict[str, Any] = {'epoch': 1, 'total': total, 'allocations': allocations, 'max_eco_per_pair': 2, 'eco_history': []}
        for _ in range(8):
            receiver, donor = random.choice(names), random.choice(names)
            now = plan['allocations']
            demand = {a: max(0, now[receiver][a] + random.choice((-1, 0, 0, 1, 1, 2))) for a in AXES}
            measured = {a: random.randint(max(0, now[donor][a]-4), now[donor][a]) for a in AXES}
            audit = audited(plan, receiver, demand, measured)
            after = product_transfer(plan, audit, donor)
            prefix = ('transfer', len(names), names.index(receiver), names.index(donor),
                      *(v[a] for v in (total, demand, measured, *now.values()) for a in AXES))
            requests.append((*prefix, *(names.index(k) for pair in plan['eco_history'] for k in pair)))
            actual.append(' '.join(str(after['allocations'][k][a]) for k in names for a in AXES) if after else 'none')
            if after:
                if len(names) >= 3 and overdrawn < 128:
                    other = next(k for k in names if k not in (receiver, donor))
                    pair = [other, donor]
                    invalid = {**plan, 'eco_history': [pair, pair[::-1], pair]}
                    check(product_transfer(invalid, audited(invalid, receiver, demand, measured), donor) is None,
                          'transfer extended an unrelated overdrawn pair')
                    requests.append((*prefix, *(names.index(k) for edge in invalid['eco_history'] for k in edge)))
                    actual.append('none')
                    overdrawn += 1
                if refused < 1000:
                    for bad, other in preconditions(plan, audit, donor):
                        check(refuses(budget.transfer, plan, bad, other), 'transfer ignored an audit precondition')
                        refused += 1
                check(after['total'] == total and after['eco_history'] == [*plan['eco_history'], [donor, receiver]],
                      'transfer changed the limits or rewrote history')
                plan = after
        longest = max(longest, len(plan['eco_history']))
    for request, expected, got in zip(requests, ask(exe, requests), actual, strict=True):
        check(expected == got, f'divergent transfer: {request}: {expected} / {got}')
    accepted = len(actual) - actual.count('none')
    check(overdrawn == 128, 'missing invalid prior history probes')
    check(accepted > 1000 and longest >= 3, 'too few accepted transfers')
    print(f'{len(actual)} transfer requests agree, {accepted} accepted, longest chain {longest}, '
          f'{refused} broken preconditions refused')


def main():
    check(AXES == ('area_um2', 'i_tx_ua', 'power_uw', 'noise_uv')
          and [budget.RULES[a] for a in AXES] == ['Sum', 'Sum', 'Sum', 'RSS'], 'changed axes or aggregation rules')
    with build(HERE, 'Budget', THEOREMS) as exe:
        random = Random(0)
        totals(exe, random)
        rounding(exe, random)
        transfers(exe, random)
        cases = list(product((False, True), repeat=6))
        requests = [('apply', *map(int, c)) for c in cases]
        check(ask(exe, requests) == [str(meso.apply_allowed(*c)).lower() for c in cases],
              'different Level 1 preconditions')
        print('64/64 Level 1 application decisions agree')
        print('Lean source SHA-256', sha256((HERE/'Budget.lean').read_bytes()).hexdigest())


if __name__ == '__main__':
    main()
