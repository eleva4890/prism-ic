"""Fail-closed graph comparison for a single, flat passive R/C SPICE subcircuit."""
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, localcontext
from itertools import permutations
import re

_NAME = re.compile(r"[a-z0-9_][a-z0-9_.-]*\Z")
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?"
_SUFFIXES = {"": 0, "t": 12, "g": 9, "meg": 6, "k": 3, "m": -3,
             "u": -6, "n": -9, "p": -12, "f": -15}


@dataclass(frozen=True)
class Circuit:
    pins: tuple
    devices: tuple


def _value(token):
    match = re.fullmatch(f"({_NUMBER})([a-z]*)", token)
    if len(token) > 32 or not match or match[2] not in _SUFFIXES:
        raise ValueError(f"unsupported R/C value: {token}")
    number = Decimal(match[1])
    if number <= 0 or not -100 <= number.adjusted() <= 100:
        raise ValueError(f"R/C value outside supported range: {token}")
    with localcontext() as ctx:
        ctx.prec = 40
        return number.scaleb(_SUFFIXES[match[2]])


def parse(text, cell, *, embedded=False):
    """Read one DUT from standalone candidate SPICE or from an Undine deck."""
    cell = cell.lower()
    if not _NAME.fullmatch(cell):
        raise ValueError('invalid SPICE cell name')
    block = None
    pins = None
    devices = {}
    for line in text.lower().splitlines():
        bits = line.split()
        if not bits or bits[0].startswith("*"):
            continue
        card, *args = bits
        if card == ".subckt":
            if block is not None or not args:
                raise ValueError("nested or malformed .subckt")
            block, *ports = args
            if block == cell:
                if pins is not None or not ports or not all(_NAME.fullmatch(p) for p in ports):
                    raise ValueError(f"invalid or repeated .subckt {cell}")
                if len(set(ports)) != len(ports) or "0" in ports:
                    raise ValueError("duplicate or invalid external pins")
                pins = tuple(ports)
            elif not embedded:
                raise ValueError(f"unexpected .subckt {block}")
        elif card == ".ends":
            if block is None or args not in ([], [block]):
                raise ValueError("unexpected .ends")
            block = None
        elif block == cell:
            if (card[0] not in "rc" or not _NAME.fullmatch(card) or card in devices
                    or len(args) not in (3, 4) or not all(_NAME.fullmatch(n) for n in args[:2])
                    or (len(args) == 4 and args[3] != "m=1")):
                raise ValueError(f"unsupported or duplicate DUT card: {line.strip()}")
            devices[card] = (card[0], *args[:2], _value(args[2]))
        elif not embedded and bits != [".end"]:
            raise ValueError(f"unexpected standalone DUT line: {line.strip()}")
    if block is not None or not pins or not devices or len(devices) > 64:
        raise ValueError(f"missing, empty, unterminated or oversized DUT: {cell}")
    return Circuit(pins, tuple(devices.values()))


def equivalent(left, right):
    def internals(circuit):
        return sorted({n for _, a, b, _ in circuit.devices for n in (a, b)} - {"0", *circuit.pins})

    def signature(circuit, ids):
        return Counter((kind, *sorted((ids[a], ids[b])), value) for kind, a, b, value in circuit.devices)

    a, b = internals(left), internals(right)
    if len(left.pins) != len(right.pins) or len(a) != len(b) or len(left.devices) != len(right.devices):
        return False
    if len(a) > 6:
        raise ValueError("flat R/C comparison is limited to six internal nodes")
    ids = list(range(len(left.pins) + len(a) + 1))
    expected = signature(left, dict(zip(["0", *left.pins, *a], ids)))
    return any(expected == signature(right, dict(zip(["0", *right.pins, *perm], ids))) for perm in permutations(b))
