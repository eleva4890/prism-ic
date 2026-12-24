"""Design-independent HG2 rules over verified measurements, identity and artifacts."""
import hashlib

from .attestation import positive_id
from .canonical import hex_digest
from .dag import name

DECISIONS = ('Ship', 'NextEpoch', 'Reject', 'Hold', 'EarlyPivot')


def ci_fresh(generated, measured, latest, success, bound, matched, assigned):
    return (positive_id(generated) != positive_id(measured) and latest is True and success is True
            and bound is True and matched is True and assigned is True)


def clearance(current, verdict, coverage):
    return (current is True and verdict in ('PASS', 'WARN') and isinstance(coverage, list) and bool(coverage)
            and all(status == 'Pass' for status in coverage))


def tapeout(integrated, clear):
    return integrated is True and clear is True


def violation(failed, worst, maximum):
    """Strict exceedance of a frozen nonnegative integer bound in the same unit."""
    return (failed is True and type(worst) is int and type(maximum) is int
            and 0 <= maximum < worst < 2**53)


def eligible(decision, ready, pivot):
    if decision in ('Ship', 'NextEpoch'):
        return ready is True and pivot is False
    if decision == 'EarlyPivot':
        return ready is False and pivot is True
    return decision in ('Reject', 'Hold')


def effect(decision, ready, pivot, verified):
    """Finite kernel. A pivot grants only the ordinary next-epoch effect."""
    if verified is not True or not eligible(decision, ready, pivot):
        return None
    return 'NextEpoch' if decision == 'EarlyPivot' else decision


def file_digests(artifacts):
    """Hash closed, immutable payloads before the final refresh."""
    if not isinstance(artifacts, dict) or not artifacts:
        raise ValueError('expected nonempty artifact inventory')
    hashes = {}
    for role, payload in artifacts.items():
        if type(payload) is not bytes or not payload:
            raise ValueError('expected immutable nonempty artifact bytes')
        hashes[name(role)] = hashlib.sha256(payload).hexdigest()
    return hashes


def release(decision, ready, pivot, verified, current, *, expected, actual):
    """The reviewed role set must be nonempty and identical to the remeasured set."""
    if (not isinstance(expected, dict) or not isinstance(actual, dict)
            or not expected or expected.keys() != actual.keys()):
        return False
    matches = [hex_digest(expected[key], name(key)) == hex_digest(actual[key], key) for key in expected]
    return effect(decision, ready, pivot, verified) == 'Ship' and current is True and all(matches)
