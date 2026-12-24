"""Single-session HG2 pipes. No endpoint, input file, target discovery or issuance authority."""
from copy import deepcopy
import json

from prism_core import hg2
from prism_core.canonical import canonical, digest, fields, hex_digest
from prism_core.hg1 import RP

LIMIT = 65536


def write(stream, step, **data):
    line = canonical({'step': step, **data}) + b'\n'
    if len(line) > LIMIT or stream.write(line) != len(line):
        raise ValueError('incomplete HG2 write')
    stream.flush()


def read(stream, step, *keys):
    raw = stream.readline(LIMIT + 1)
    if not raw or len(raw) > LIMIT or not raw.endswith(b'\n'):
        raise ValueError('incomplete HG2 message')
    msg = json.loads(raw)
    fields(msg, ('step', *keys), 'HG2 message')
    if msg['step'] != step or canonical(msg) + b'\n' != raw:
        raise ValueError('unexpected or noncanonical HG2 message')
    return msg


class Gatekeeper:
    """Callbacks for a trusted verifier. Never read a brief, identity or eligibility from the client."""

    def __init__(self, server, incoming, outgoing):
        self.server, self.incoming, self.outgoing = server, incoming, outgoing

    def record(self, root, repo_id, *, engine_root, originals, refresh):
        """Only the protected server supplies handles. The UI can send a choice and an assertion."""
        from prism_runtime import hg2_originals, hg2_review

        result = hg2_review.ceremony(root, repo_id, engine_root=engine_root, ask=self.ask,
                                     authenticate=self.authenticate, **hg2_originals.bind(root, originals, refresh))
        self.finish(result)
        return result

    def ask(self, card):
        write(self.outgoing, 'hg2-review', card=card)
        return read(self.incoming, 'hg2-answer', 'answer')['answer']

    def authenticate(self, owner, challenge, issued_at):
        import bridge

        def send(kind, options):
            if kind != 'authenticate':
                raise ValueError('HG2 only accepts existing credentials')
            write(self.outgoing, 'hg2-authenticate', issued_at=issued_at, options=dict(options.public_key))
            return read(self.incoming, 'hg2-assertion', 'assertion')['assertion']

        return bridge.authenticate(self.server, owner, challenge, send)

    def finish(self, result):
        write(self.outgoing, 'hg2-recorded', result={k: result[k] for k in
              ('schema', 'brief_sha256', 'card_sha256', 'decision_sha256', 'decision', 'can_ship')})


def preflight(root, repo_id, *, engine_root, originals, refresh, decision_sha256):
    from prism_runtime import hg2_originals, hg2_review

    return hg2_review.preflight(root, repo_id, engine_root=engine_root, decision_sha256=decision_sha256,
                                **hg2_originals.bind(root, originals, refresh))


def interact(incoming, outgoing, repo, repo_id, choose, authenticate):
    """Windows independently derives the expected WebAuthn challenge from exactly what was shown."""
    from fido2.webauthn import PublicKeyCredentialRequestOptions

    card = read(incoming, 'hg2-review', 'card')['card']
    hg2.validate_card(card)
    brief = card['brief']
    candidate = brief['candidate']
    if (type(repo_id) is not int or type(candidate['repo_id']) is not int
            or candidate['repo'] != repo or candidate['repo_id'] != repo_id):
        raise ValueError('different HG2 repository')
    view = deepcopy(card)
    reply = choose(view)
    if reply is None:
        raise ValueError('HG2 cancelled')
    if canonical(view) != canonical(card):
        raise ValueError('changed HG2 display')
    fields(reply, {'decision', 'reason'}, 'review choice')
    answer = {**reply, 'card_sha256': digest(card)}
    hg2.card_challenge(card, card['displayed_at'], answer)
    write(outgoing, 'hg2-answer', answer=answer)
    msg = read(incoming, 'hg2-authenticate', 'issued_at', 'options')
    expected = hg2.card_challenge(card, msg['issued_at'], answer)
    options = PublicKeyCredentialRequestOptions.from_dict(msg['options'])
    credentials = options.allow_credentials or []
    if (options.challenge != expected or options.rp_id != RP
            or options.hints != ['security-key'] or options.user_verification != 'required'
            or options.extensions or len(credentials) != 1 or not credentials[0].id
            or credentials[0].type != 'public-key' or canonical(dict(options)) != canonical(msg['options'])):
        raise ValueError('unexpected HG2 authentication request')
    write(outgoing, 'hg2-assertion', assertion=dict(authenticate(options)))
    result = read(incoming, 'hg2-recorded', 'result')['result']
    fields(result, {'schema', 'brief_sha256', 'card_sha256', 'decision_sha256', 'decision', 'can_ship'},
           'HG2 recording result')
    if (result['schema'] != 'prism.hg2-evaluation/v2' or result['brief_sha256'] != digest(brief)
            or result['card_sha256'] != digest(card) or result['decision'] != answer['decision']
            or result['can_ship'] is not False):
        raise ValueError('different HG2 response')
    return answer['decision'], hex_digest(result['decision_sha256'], 'HG2 decision')
