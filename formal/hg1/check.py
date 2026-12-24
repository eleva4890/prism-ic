"""Clean-room build, theorem inventory, axiom audit, policy extraction and executable refinement checks."""
from dataclasses import astuple, dataclass, replace
from hashlib import sha256
from pathlib import Path
from random import Random
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli'))
from prism_core import hg1
from prism_core.canonical import canonical, digest
from prover import build, check

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CLI = ROOT/'packages/prism-cli'

THEOREMS = """table_refines product_step product_traces initial_safe approval_record append_order preserve reachable
work_requires_approval freeze_requires_approval no_replay retained nonce_spent log_grows stale_work
revoked_never_resumes race revoke_clears non_authority worker_inert parallel_workers_inert
revoked_job_blocked normal_path rebuild_step ledger_rebuilds ledger_decides unrecorded_reset_revives
approval_matches_mode wrong_signer_denied trustful_path""".split()
FLAGS = 'credential bound foreground timely ordered unused newBase same manual scopeOK anchor'.split()
OPS = 'approve reject revoke freeze work reset observe'.split()
PHASES = {'clear': 'c', 'pending': 'p', 'frozen': 'f', None: '-'}
TABLE = CLI/'prism_core/_hg1_table.py'


def matrix(text):
    seen: set[tuple[str, str]] = set()
    check(len(hg1.RULES) == 12 and hg1.TTL == 86400, 'unexpected policy shape')
    for line in text.splitlines():
        phase, op, row = line.split()
        check(phase in PHASES and op in OPS and (phase, op) not in seen and len(row) == 2**len(FLAGS), line[:30])
        seen.add((phase, op))
        for mask, result in enumerate(row):
            facts = {flag: bool(mask & (1 << i)) for i, flag in enumerate(FLAGS)}
            actual = hg1.transition(phase, op, facts)
            check(PHASES[actual] == result, f'divergent decision {phase} {op} {mask}')
    check(len(seen) == (len(PHASES)-1)*len(OPS), 'missing phase/action')
    print(f'{len(seen) * 2**len(FLAGS)} projected decisions agree')


@dataclass(frozen=True)
class Event:
    op: str = 'approve'
    key: int = 7
    owner: int = 7
    target: int = 23
    expected: int = 23
    base: int = 3
    seq: int = 1
    prev: int = 0
    token: int = 42
    nonce: int = 1
    issued: int = 2
    now: int = 2
    yubikey: bool = True
    verified: bool = True
    pi: bool = True
    merged: bool = False
    dac: bool = True
    matched: bool = False
    strict: bool = True


def scenarios():
    a = Event()
    m = Event('freeze', merged=True)
    w = Event('work', matched=True)
    r = Event('revoke', seq=2, prev=42, token=43, nonce=2, base=0)
    soft = [replace(e, strict=False, yubikey=False) for e in (a, m, w, r)]
    yield [soft[0], m, soft[1], w, soft[2], soft[3]]
    yield [a, soft[1], m, soft[2], w, r]
    yield [replace(a, strict=False), replace(soft[0], verified=False), soft[0], soft[1], soft[2]]
    b = Event(seq=3, prev=43, token=44, nonce=3, base=4, target=24, expected=24)
    yield [a, w, m, w, r, m, w, a, b, replace(b, op='freeze', merged=True), w, replace(b, op='work', matched=True)]
    yield [a, a, replace(a, op='reject'), m, r, r, replace(b, nonce=1), replace(b, base=3)]
    yield [Event('reject'), m, w, a]
    yield [a, m, Event('reset'), w, m, a]
    yield [Event('observe'), w, Event('observe'), a, Event('observe'), m, Event('observe'), w]
    yield [a, replace(m, merged=False), replace(m, target=24), m, replace(w, matched=False),
           replace(w, key=8, owner=8), replace(w, dac=False), replace(w, token=0), w]
    for now in (1, 2, 86402, 86403):
        yield [replace(a, now=now), m, w]
    for change in (dict(issued=0), dict(pi=False), dict(verified=False), dict(yubikey=False),
                   dict(owner=2), dict(seq=2), dict(prev=42), dict(expected=9)):
        yield [replace(a, **change), m, w]


def encode(e):
    return ' '.join(map(str, [OPS.index(e.op), *map(int, astuple(e)[1:])]))


def traces(exe):
    lines, expected = [], []
    for events in scenarios():
        lines.append('init')
        phase = 'clear'
        log: list[Event] = []
        for e in events:
            lines.append(encode(e))
            last = log[-1] if log else None
            facts = dict(credential=e.yubikey == e.strict and e.verified and e.key == e.owner,
                         bound=e.target == e.expected, foreground=e.pi, timely=hg1.timely(e.issued, e.now),
                         ordered=e.seq == len(log)+1 and e.prev == (last.token if last else 0),
                         unused=all(x.nonce != e.nonce for x in log), newBase=all(x.base != e.base for x in log),
                         manual=e.merged, scopeOK=e.dac, anchor=e.matched,
                         same=last is not None and all(getattr(last, k) == getattr(e, k)
                                                       for k in ('target', 'key', 'token', 'seq', 'base', 'strict')))
            result = hg1.transition(phase, e.op, facts)
            if result:
                phase = result
                if e.op in OPS[:3]:
                    log.append(e)
            expected.append(f'{result or "deny"} {phase} {len(log)}')
    output = subprocess.check_output([exe, 'traces'], input='\n'.join(lines)+'\n', text=True)
    check(output.splitlines() == expected, 'Lean and Core diverged on operation traces')
    check('frozen frozen 1' in expected and 'deny frozen 3' in expected, 'missing reachable trace')
    print(f'{lines.count("init")} shared traces, {len(expected)} steps agree')


OWNER = {'schema': hg1.YUBIKEY, 'fingerprint': 'key', 'repo_id': 7, 'repo': 'owner/chip', 'approver': 'human'}
MERGED = 'merge'
# One product field per run. Lean sees every one of them as a different target.
SUBJECT = 'owner subject fingerprint repo_id repo approver work'.split()
ANCHOR = 'repository_id decision_sha256 subject_sha256 subject content contract_sha256 fingerprint merged_sha'.split()


class Ledger:
    """Compare Core with Lean after signature and schema validation, using local receipts and a merge marker."""
    def __init__(self, strict):
        self.strict = strict
        self.owner = OWNER if strict else {**OWNER, 'schema': hg1.TRUSTFUL}
        self.events, self.rows = [], []
        self.freeze = None

    def phase(self):
        return 'frozen' if self.freeze else hg1.replay(self.owner, self.rows)

    def valid(self, op):
        """The unique event that the ledger is ready for, if its phase allows the operation."""
        n, last = len(self.events), self.events[-1] if self.events else None
        if op in ('freeze', 'work'):
            return replace(last or Event(), op=op, merged=op == 'freeze', matched=op == 'work',
                           strict=self.strict, yubikey=self.strict)
        revoke = op == 'revoke'
        return Event(op, base=0 if revoke else 100+n, seq=n+1, prev=last.token if last else 0,
                     token=100+n, nonce=100+n, target=100+n, expected=100+n, strict=self.strict, yubikey=self.strict)

    def apply(self, e, fault):
        try:
            return self.authorize(e, fault) if e.op in ('freeze', 'work') else self.write(e, fault)
        except ValueError:
            return None

    def write(self, e, fault):
        decision = {'approve': 'Approve', 'reject': 'Reject', 'revoke': 'Revoke'}[e.op]
        owner = self.owner
        prior = self.rows[-1]['response']['signed'] if self.rows else None
        linked = e.prev == (self.events[-1].token if self.events else 0)
        vote = {'decision': decision, 'issued_at': e.issued, 'sequence': e.seq,
                'previous': (digest(prior) if prior else None) if linked else 'other'}
        if decision == 'Revoke':
            vote['repository_id'] = 8 if fault == 'repo_id' else 7
        else:
            ci = {'base_sha': str(e.base), 'repository_id': 7, 'repository': 'owner/chip'}
            subject = {'target': e.target, 'fingerprint': 'key', 'approver': 'human', 'work': ['W_dac'],
                       'hg1': {'contract_sha256': 'contract'}, 'ci': ci}
            if fault in ('repo_id', 'repo'):
                ci[{'repo_id': 'repository_id', 'repo': 'repository'}[fault]] = 'other'
            elif fault in subject:
                subject[fault] = [] if fault == 'work' else 'other'
            vote.update(subject=subject, subject_sha256='other' if fault == 'subject' else digest(subject))
        foreground = e.pi and decision != 'Revoke'
        proof = {'vote': decision} if foreground or fault == 'proof' else None
        binding = {'schema': hg1.BINDINGS[hg1.YUBIKEY if e.yubikey else hg1.TRUSTFUL],
                   'owner_sha256': 'other' if fault == 'owner' else digest(owner), 'nonce': e.nonce,
                   'checkpoint_sha256': 'other' if fault == 'checkpoint' else digest(proof) if proof else None}
        row = {'response': {'signed': vote, 'binding': binding}, 'checkpoint': proof, 'recorded_at': e.now}
        result = hg1.replay(owner, [*self.rows, row])
        self.events.append(e)
        self.rows.append(row)
        self.freeze = None
        return result

    def authorize(self, e, fault):
        if not self.rows:
            return None  # The runtime stops before Core when no approval exists.
        last, activate = self.rows[-1], e.op == 'freeze'
        vote = last['response']['signed']
        if vote['decision'] != 'Approve':
            return None
        owner = self.owner
        if e.yubikey != self.strict:
            owner = {**owner, 'schema': hg1.TRUSTFUL if self.strict else hg1.YUBIKEY}
        if fault == 'fingerprint':
            owner = {**owner, 'fingerprint': 'other'}
        anchor = {'repository_id': 7, 'decision_sha256': digest(last), 'subject_sha256': vote['subject_sha256'],
                  'contract_sha256': 'contract', 'work': ['W_dac'] if e.dac else ['W_other'], 'merged_sha': MERGED}
        if fault in ANCHOR and fault in anchor:
            anchor[fault] = 'other'
        if fault in ('subject', 'content', 'work'):
            # An inconsistent row under an anchor that otherwise follows it.
            vote = {**vote, 'subject': dict(vote['subject'])}
            if fault == 'subject':
                vote['subject_sha256'] = 'other'
            elif fault == 'content':
                vote['subject']['target'] = 0
            else:
                vote['subject']['work'] = anchor['work'] = []
                vote['subject_sha256'] = anchor['subject_sha256'] = digest(vote['subject'])
            last = {**last, 'response': {**last['response'], 'signed': vote}}
            anchor['decision_sha256'] = digest(last)
        stored = self.freeze if activate or e.matched else None
        merged = MERGED if e.merged or not activate else None
        if merged is None:
            anchor['merged_sha'] = None
        phase = hg1.replay(self.owner, self.rows)
        result = hg1.authority(phase, owner, last, anchor, stored=stored,
                               merged=merged, activate=activate)
        if activate:
            self.freeze = canonical(anchor)
        return result


def faults(ledger, op):
    """Break one requirement of an otherwise valid event."""
    e = ledger.valid(op)
    yield replace(e, yubikey=not e.yubikey), None
    if op in ('freeze', 'work'):
        yield replace(e, dac=False), None
        yield replace(e, dac=False), 'work'
        yield replace(e, **{'merged' if op == 'freeze' else 'matched': False}), None
        for fault in ANCHOR:
            yield replace(e, target=e.target+1), fault
        return
    yield replace(e, seq=e.seq+1), None
    yield replace(e, prev=e.prev+999), None
    if ledger.events:
        yield replace(e, nonce=ledger.events[0].nonce), None
    for field in 'owner repo_id'.split() if e.base == 0 else SUBJECT:
        yield replace(e, target=e.target+1), field
    if e.base == 0:
        yield replace(e, target=e.target+1), 'proof'
    for issued, now in ((0, 0), (3, 2), (2, 86403)):
        yield replace(e, issued=issued, now=now), None
    if op in ('approve', 'reject'):
        yield replace(e, pi=False), None
        yield replace(e, target=e.target+1), 'checkpoint'
    if op != 'revoke' and ledger.events:
        yield replace(e, base=ledger.events[0].base), None


def ledger(exe, strict):
    """Compare Lean with the unmodified product functions, not with a second copy of their conditions."""
    supported, lines, actual = OPS[:5], [], []

    def run(state, e, fault=None):
        result = state.apply(e, fault)
        lines.append(encode(e))
        actual.append(f'{result or "deny"} {state.phase()} {len(state.rows)}')

    def start(path=()):
        lines.append('init')
        state = Ledger(strict)
        for op in path:
            run(state, state.valid(op))
        return state

    paths = [(), ('approve',), ('approve', 'freeze'), ('approve', 'revoke'), ('approve', 'freeze', 'revoke'),
             ('reject',), ('reject', 'approve', 'freeze'),
             ('approve', 'freeze', 'revoke', 'approve', 'freeze')]
    single = 0
    for path in paths:
        for op in supported:
            state = start(path)
            cases = list(faults(state, op))
            run(state, state.valid(op))
            for e, fault in cases:
                state = start(path)
                run(state, e, fault)
                run(state, state.valid(op))
            single += len(cases)
    random = Random(0)
    for _ in range(500):
        state = start()
        for _ in range(12):
            op = random.choice(supported)
            run(state, *((state.valid(op), None) if random.random() < .7 else random.choice(list(faults(state, op)))))
    output = subprocess.check_output([exe, 'traces'], input='\n'.join(lines)+'\n', text=True)
    for number, (expected, got) in enumerate(zip(output.splitlines(), actual, strict=True)):
        check(expected == got, f'Lean and the ledger replay diverged at step {number}: {expected} / {got}')
    print(f'{single} single faults and {len(actual)} ledger steps agree (strict={strict})')


def main():
    with build(HERE, 'HG1', THEOREMS) as exe:
        check(subprocess.check_output([exe, 'policy']) == TABLE.read_bytes(), 'stale generated Core policy')
        matrix(subprocess.check_output([exe, 'matrix'], text=True))
        traces(exe)
        ledger(exe, True)
        ledger(exe, False)
        print('Lean source SHA-256', sha256((HERE/'HG1.lean').read_bytes()).hexdigest())
        print('Core policy SHA-256', sha256(TABLE.read_bytes()).hexdigest())


if __name__ == '__main__':
    main()
