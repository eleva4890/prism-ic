"""Shared constraints for structured proposals. Schemas guide authors, never grant acceptance."""
import re

from .canonical import fields
from .dag import IDENTIFIER

AXES = ('cross_block_coupling', 'transient_modes', 'corner_statistics', 'fidelity_gaps', 'tb_integrity')
VERDICTS = ('PASS', 'WARN', 'VETO')
VETO_TESTS = ('unsupported_causality', 'overgeneralization', 'not_actionable', 'duplicate_or_conflict')
OPERATIONS = ('ADD', 'SUPERSEDE', 'EXPIRE')
MAX_TTL = 10
MAX_DELTAS = 6
MAX_TEXT = 320
# Portable guidance without lookaround or Unicode property escapes. Python remains authoritative.
_HIDDEN = r'\u0000-\u001f\u007f-\u00a0\u00ad\u2000-\u200f\u2028-\u202f\u2060-\u206f\u3000\ufeff'
TEXT = {'type': 'string', 'minLength': 1, 'maxLength': MAX_TEXT,
        'pattern': rf'^ *[^\s{_HIDDEN}][^{_HIDDEN}]*$',
        'description': 'One nonblank printable line. List entries must differ after trimming and case folding.'}
ID = {'type': 'string', 'pattern': f'^{IDENTIFIER}$'}
HASH = {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}
FLAG = {'type': 'boolean'}


def model_alias(model):
    return isinstance(model, str) and bool(re.fullmatch(
        r'[a-z0-9][a-z0-9_-]*/[A-Za-z0-9][A-Za-z0-9_./-]*:(off|minimal|low|medium|high|xhigh|max)', model))


_OPENROUTER_VENDORS: dict[str, str] = {
    'openai': 'openai',
    'anthropic': 'anthropic',
    'google': 'google',
    'deepseek': 'deepseek',
    'minimax': 'minimax',
    'qwen': 'qwen',
    'x-ai': 'xai',
    'meta-llama': 'meta',
    'mistralai': 'mistral',
}
_FLOATING_MODEL_RE = re.compile(r'(^|[-_./:])(latest|auto|default|free|beta)$')


def _is_floating_model_id(name: str) -> bool:
    low = name.lower()
    return '~' in low or bool(_FLOATING_MODEL_RE.search(low))


def vendor(model):
    if not model_alias(model):
        return None
    # A broker name alone is not a vendor. Only classify known provider / family pairs,
    # and reject floating/mutable aliases (e.g. -latest, ~..., auto, default).
    provider, family = model.rsplit(':', 1)[0].split('/', 1)
    if _is_floating_model_id(family):
        return None
    if provider in ('openai', 'openai-codex', 'azure-openai-responses') and family.startswith(('gpt-', 'o1', 'o3', 'o4')):
        return 'openai'
    if provider == 'anthropic' and family.startswith('claude-'):
        return 'anthropic'
    if provider in ('google', 'google-vertex', 'google-ai-ultra', 'google-gemini-cli') and family.startswith('gemini-'):
        return 'google'
    if provider == 'deepseek' and family.startswith('deepseek-'):
        return 'deepseek'
    if provider == 'minimax' and family.startswith('minimax-'):
        return 'minimax'
    # OpenRouter: classify strictly by registered upstream vendor namespace (<vendor>/<pinned-model>).
    if provider == 'openrouter':
        parts = family.split('/')
        if len(parts) != 2 or not parts[0] or not parts[1]:
            return None
        upstream, model_id = parts[0].lower(), parts[1]
        if _is_floating_model_id(model_id):
            return None
        return _OPENROUTER_VENDORS.get(upstream)
    return None


def text(value, label):
    if (not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT
            or any(not c.isprintable() for c in value)):
        raise ValueError(f'expected a short, nonempty single line: {label}')
    return value.strip()


def obj(**properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}


def choice(values):
    return {'type': 'string', 'enum': list(values)}


def integer(low, high):
    return {'type': 'integer', 'minimum': low, 'maximum': high}


def array(item, low, high):
    return {'type': 'array', 'items': item, 'minItems': low, 'maxItems': high}


NARRATIVE = obj(decision=TEXT, rejected_alternative=TEXT, handoff_risk=TEXT)
AUDIT = obj(verdict=choice(VERDICTS), axes=obj(**dict.fromkeys(AXES, TEXT)),
            falsification_scenarios={**array(TEXT, 3, 5), 'uniqueItems': True},
            unverified_blind_spots={**array(TEXT, 1, 5), 'uniqueItems': True}, assertion_candidate=TEXT)
DELTA = obj(id=ID, scope=ID, op=choice(OPERATIONS), target={'anyOf': [ID, {'type': 'null'}]},
            valid_while=HASH, ttl_epochs=integer(1, MAX_TTL), evidence_refs=array(HASH, 1, 1), action=TEXT)
VOTE = obj(id=ID, reason=TEXT, **dict.fromkeys(VETO_TESTS, FLAG))
EDV = {'proposal': obj(deltas=array(DELTA, 0, MAX_DELTAS)), 'verify': obj(votes=array(VOTE, 0, MAX_DELTAS))}


def validate_audit(audit):
    fields(audit, AUDIT['required'], 'AuditReport')
    if audit['verdict'] not in VERDICTS:
        raise ValueError('invalid Reviewer verdict')
    fields(audit['axes'], AXES, 'audit axes')
    for axis in AXES:
        text(audit['axes'][axis], axis)
    text(audit['assertion_candidate'], 'assertion candidate')
    for key in ('falsification_scenarios', 'unverified_blind_spots'):
        values = audit[key]
        bounds = AUDIT['properties'][key]
        if (not isinstance(values, list) or not bounds['minItems'] <= len(values) <= bounds['maxItems']
                or len({text(v, key).casefold() for v in values}) != len(values)):
            raise ValueError(f'missing or duplicate {key}')
