"""Reproduce the physical bank and exercise one Level 1 transaction in a private sandbox."""
import argparse
from pathlib import Path
import subprocess
import sqlite3
from tempfile import TemporaryDirectory

from prism_core import bank_gates as gates, buffer_bank as bank, meso
from prism_core.canonical import canonical, digest
from .buffer_bank import measure

CLOCK = 'W_clock'
PAIR = ('W_reset', CLOCK)


def decide(samples, plan):
    """The permitted two-stage sizing grid is exhausted only after every width was measured."""
    expected = [bank.design(CLOCK, w, 2) for w in (1, 2, 4)]
    reviews = {digest(r): 'ALLOW' for r in samples}  # Isolated non-veto test condition, no agent authority.
    result = bank.select(samples, planned=expected, verdicts=reviews, remaining=len(expected))
    winner, = [r for r in samples if digest(r) == result['selected']]
    for r in samples:
        f = bank.evaluate(r)
        if not any(f[phase]['failures'] for phase in bank.STAGES) and all(
                v <= plan['allocations'][CLOCK][m] for m, v in f['extracted']['budget'].items()):
            raise ValueError('a feasible in-budget alternative remains')
    return winner, result


def stage(plan, records):
    facts = gates.measured(records)
    return meso.propose(plan, {w: row['budget'] for w, row in facts.items()},
                        {w: row['digest'] for w, row in facts.items()}, CLOCK, PAIR[0])


def prepare(db, plan, records):
    db.execute('CREATE TABLE snapshot(id INTEGER PRIMARY KEY CHECK(id=1), state BLOB NOT NULL)')
    data = canonical({'plan': plan, 'inputs': gates.measured(records)})
    db.execute('INSERT INTO snapshot VALUES(1,?)', (data,))
    db.commit()


def apply(db, plan, records, pool, proposal, remeasure, *, veto):
    """Publish both quotas, pair history and new facts together, only if the baseline is still current."""
    if veto is not False or proposal.get('level') != 1:
        raise ValueError('no automatic ECO')
    winner, _ = decide(pool, plan)
    if canonical(winner) != canonical(records[CLOCK]):
        raise ValueError('not the replayed selection')
    original = gates.measured(records)
    expected = canonical({'plan': plan, 'inputs': original})
    fresh = {w: remeasure(records[w]['source']) for w in PAIR}
    after = gates.measured({**records, **fresh})
    candidate = meso.finalize(plan, original, proposal, {w: after[w] for w in PAIR}, veto=veto, exhausted=True)
    data = canonical({'plan': candidate, 'inputs': after})
    with db:
        if db.execute('UPDATE snapshot SET state=? WHERE id=1 AND state=?', (data, expected)).rowcount != 1:
            raise ValueError('concurrent change')
    return candidate


def exercise(measure_one, replay, head):
    plan = gates.initial()
    pool = [measure_one(bank.design(CLOCK, w, 2)) for w in (1, 2, 4)]
    winner, ranking = decide(pool, plan)
    records = {CLOCK: winner, 'W_reset': measure_one(bank.design('W_reset', 2, 2)),
               'W_enable': measure_one(bank.design('W_enable', 1, 2))}
    independent = {w: replay(r['source']) for w, r in records.items()}
    if canonical(independent) != canonical(records):
        raise ValueError('independent reproduction changed')
    reviews = {w: digest(r) for w, r in records.items()}

    def project(p, previous=None):
        return gates.project(p, records, head=head, current=head, independent=independent, reviews=reviews,
                             previous=previous)

    first = project(plan)
    event = stage(plan, records)
    with TemporaryDirectory(prefix='prism-eco-') as d:
        db = sqlite3.connect(Path(d)/'bank.sqlite')
        try:
            prepare(db, plan, records)
            updated = apply(db, plan, records, pool, event, replay, veto=False)
        finally:
            db.close()
    expired = project(updated, first['dependencies'])
    last = project(updated)
    if (first['nodes'][CLOCK]['status'] != 'Fail' or last['nodes'][gates.FINAL]['status'] != 'Valid'
            or any(expired['nodes'][w]['status'] != ('Stale' if w in PAIR else 'Valid') for w in records)):
        raise ValueError('unexpected acceptance trajectory')
    return {'schema': 'prism.buffer-acceptance/v1', 'reference_only': True, 'can_promote': False,
            'can_tapeout': False, 'review': 'isolated_non_veto_case', 'external_ci': 'Unverified',
            'ranking': ranking, 'proposal': event, 'before': first, 'expired': expired, 'after': last,
            'measurements': {w: bank.evaluate(r) for w, r in records.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bridge', type=Path, required=True)
    parser.add_argument('--lanes', type=int, choices=range(2, 9), default=4)
    args = parser.parse_args()

    def current():
        return subprocess.run(['git', 'rev-parse', '--verify', 'HEAD'], check=True, text=True,
                              stdout=subprocess.PIPE).stdout.strip()

    head = current()
    report = exercise(lambda src: measure(src, args.lanes, args.bridge), measure, head)
    if current() != head:
        raise ValueError('HEAD changed during exercise')
    print(canonical({'revision': head, **report}).decode())


if __name__ == '__main__':
    main()
