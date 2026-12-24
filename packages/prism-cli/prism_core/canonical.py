"""Deterministic JSON subset shared by projections and evidence references."""
import hashlib
import json
import re


def hex_digest(value, label, length=64):
    if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{%d}' % length, value) or value == '0' * length:
        raise ValueError(f'invalid {label}: expected {length} lowercase hex digits, non-null')
    return value


def commit_sha(value):
    return hex_digest(value, 'Git commit SHA', 40)


def fields(obj, required, label):
    if not isinstance(obj, dict) or set(obj) != set(required):
        raise ValueError(f'{label}: expected exactly {", ".join(sorted(required))}')


def _check(value, depth=0):
    if depth > 64:
        raise ValueError('JSON nesting limit exceeded')
    if value is None or isinstance(value, (str, bool)):
        return
    if type(value) is int and abs(value) < 2**53:
        return
    if isinstance(value, list):
        for item in value:
            _check(item, depth + 1)
    elif isinstance(value, dict) and all(isinstance(k, str) for k in value):
        for item in value.values():
            _check(item, depth + 1)
    else:
        raise ValueError('expected JSON with string keys and safe integer quantities (no floats)')


def canonical(value):
    _check(value)
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def port_digest(node, port, value):
    return digest({'schema': 'prism.port/v1', 'node': node, 'port': port, 'value': value})
