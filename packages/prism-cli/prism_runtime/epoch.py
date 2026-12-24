"""Offline Macro Loop rehearsal. No writes to a chip or to an approval ledger."""
import argparse
from hashlib import sha256
from pathlib import Path
from secrets import token_hex
from time import perf_counter_ns, time

from adapters.undine import buffer
from prism_core import epoch, hg1
from prism_core.attestation import webauthn_challenge
from prism_core.canonical import canonical, digest
from . import buffer_bank, webauthn
from .documents import load_json, parse_json, read_file

# The predeclared one-pair protocol is data, never executable instructions.
PROTOCOL = '3daf1285e174f2dd099b71767d0d2c52dea93862d13a871c2e7eec763b10156d'


def walking_skeleton(plan, history, history_sha256, decision_sha256):
    env = buffer_bank.environment()
    expected = epoch.draft(history, env, history_sha256, decision_sha256)
    if canonical(plan) != canonical(expected):
        raise ValueError('different Epoch 2 input')
    source = expected['candidates'][0]
    width = source['width_um']
    corner, mv, temp = epoch.NOMINAL
    points = []
    for _ in range(2):
        deck = buffer.schematic(width, source['stages'])
        points.append(buffer.sample(deck, width, corner, mv, temp, expected['contract']['load_ff']))
    if buffer_bank.environment() != env:
        raise ValueError('environment changed during Walking Skeleton')
    return epoch.skeleton(plan, history, env, history_sha256, decision_sha256, points)


def reference_hg1(owner, refresh, ask, authenticate, *, history, history_sha256, decision_sha256):
    """Exercise a fresh foreground challenge. Only the isolated fixture can reach pending."""
    if owner['repo_id'] != 123 or owner['schema'] != hg1.YUBIKEY:
        raise ValueError('expected isolated Strict owner')

    def observe():
        draft = refresh()
        measured = walking_skeleton(draft, history, history_sha256, decision_sha256)
        return draft, measured

    plan, receipt = observe()
    subject = epoch.review_subject(plan, receipt)
    nonce = token_hex(32)
    issued = int(time())
    card = {'subject': subject, 'contract': plan['contract'], 'estimates': plan['estimates'],
            'guidance': plan['guidance'], 'exclude': plan['exclude'], 'nominal': receipt['samples'][0],
            'nonce': nonce, 'issued_at': issued}
    display = digest(card)
    response = ask(parse_json(canonical(card)))
    if canonical(response) != canonical({'decision': 'Approve', 'card_sha256': display}):
        raise ValueError('no fresh foreground approval')
    vote = {'schema': 'prism.bank-review/v1', 'subject': subject, 'decision': 'Approve',
            'issued_at': issued, 'sequence': 1, 'previous': None}
    binding = {'schema': hg1.BINDINGS[owner['schema']], 'owner_sha256': digest(owner), 'nonce': nonce,
               'checkpoint_sha256': digest(response), 'brief_sha256': digest(subject), 'display_sha256': display}
    challenge = webauthn_challenge(owner, vote, binding)
    assertion = authenticate(parse_json(canonical(owner)), challenge)
    signed = webauthn.verify(owner, {'signed': vote, 'binding': binding, 'assertion': assertion})
    latest, measured = observe()
    phase = hg1.require('clear', 'approve', credential=hg1.credential(owner, binding),
                        bound=canonical(signed['subject']) == canonical(epoch.review_subject(latest, measured)),
                        foreground=binding['checkpoint_sha256'] == digest(response),
                        timely=hg1.timely(signed['issued_at'], int(time())),
                        ordered=signed['sequence'] == 1 and signed['previous'] is None,
                        unused=binding['nonce'] == nonce, newBase=latest['freeze'] is None)
    return {'phase': phase, 'subject': subject, 'display_sha256': display, 'can_promote': False}, receipt


def compare(history, pin, plan, decision_sha256, protocol, output, bridge):
    raw = read_file(protocol)
    if sha256(raw).hexdigest() != PROTOCOL:
        raise ValueError('different predeclared comparison')
    spec = parse_json(raw)
    env = buffer_bank.environment()
    expected = epoch.draft(history, env, pin, decision_sha256)
    if (env != spec['environment'] or canonical(plan) != canonical(expected)
            or any(row['verdict'] == 'VETO' for row in history['observations'])
            or spec['grid_width_um_stages'] != [list(item) for item in epoch.GRID]):
        raise ValueError('different comparison inputs')
    output.mkdir(mode=0o700, exist_ok=False)
    (output/'protocol.json').write_bytes(raw)
    report = {'schema': 'prism.epoch-pair/v1', 'protocol_sha256': PROTOCOL,
              'draft_sha256': digest(expected), 'history_sha256': pin, 'arms': {}}
    for arm in spec['order']:
        started = perf_counter_ns()
        sources = epoch.designs() if arm == 'baseline' else expected['candidates']
        planned = sources[:spec['candidates_per_arm']]
        records = []
        for i, source in enumerate(planned):
            record = buffer_bank.measure(source, spec['lanes'], bridge)
            (output/f'{arm}-{i}.json').write_bytes(canonical(record))
            records.append(record)
        summary = epoch.summarize(records, planned, env)
        report['arms'][arm] = {**summary, 'elapsed_ns': perf_counter_ns()-started, 'external_charge_usd_micros': 0}
    if buffer_bank.environment() != env:
        raise ValueError('environment changed during comparison')
    (output/'pair.json').write_bytes(canonical(report))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('history', type=Path)
    parser.add_argument('history_sha256')
    args = parser.parse_args()
    packet = epoch.rebuild(load_json(args.history), buffer_bank.environment(), args.history_sha256)
    print(canonical(packet).decode())


if __name__ == '__main__':
    main()
