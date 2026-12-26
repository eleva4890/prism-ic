"""Shared evidence vocabulary: Evidence Graph integrity check and immutable internal fact types.

Leaf module of `prism_core` (it imports only `canonical`), so evidence consumers never need the graph compiler.
The fact types describe technical conformance only. None of them carries manufacturing submission authority:
`can_tapeout` stays a literal False in every external output and is never derived from these types.
"""
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Literal

from .canonical import canonical, digest, fields, hex_digest

GRAPH_SCHEMA = 'prism.evidence-graph/v1'

NODE_KINDS = (
    'Requirement',
    'Assumption',
    'Decision',
    'Claim',
    'Evidence',
    'Verification',
    'Risk',
    'Artifact',
)
EDGE_KINDS = (
    'requires',
    'assumes',
    'decides',
    'supports',
    'verifies',
    'falsifies',
    'exposes_risk',
    'supersedes',
    'produces',
)
ORIGINS = ('mechanical', 'ai_unverified', 'human_signed')
RISK_CLASSES = ('HARD_BLOCKER', 'PENDING_CHECK', 'WAIVABLE_RISK', 'ADVISORY')

VerdictStatus = Literal['PASS', 'FAIL', 'UNVERIFIED', 'PENDING', 'SKIPPED']
ProvenanceKind = Literal['measured', 'official', 'declared', 'estimated']
PrecheckParseErrorCode = Literal['empty_precheck_xml', 'unsafe_xml_entity', 'malformed_precheck_xml']


@dataclass(frozen=True)
class EvidenceProvenance:
    """Where a fact comes from. Only `measured` and `official` sources can back a PASS."""
    kind: ProvenanceKind
    source: str

    @property
    def verifiable(self) -> bool:
        return self.kind in ('measured', 'official')


@dataclass(frozen=True)
class BlockerItem:
    """One stable reason code with its human-readable detail."""
    code: str
    detail: str

    def as_dict(self) -> dict[str, str]:
        return {'code': self.code, 'detail': self.detail}


@dataclass(frozen=True)
class ArtifactVerificationFact:
    """Verification result of one artifact. A PASS needs a digest from a verifiable source."""
    name: str
    status: VerdictStatus
    provenance: EvidenceProvenance
    sha256: str | None = None

    def __post_init__(self) -> None:
        if self.sha256 is not None:
            hex_digest(self.sha256, f'artifact.{self.name}')
        if self.status == 'PASS' and (self.sha256 is None or not self.provenance.verifiable):
            raise ValueError(f'artifact {self.name} cannot PASS without a digest from a verifiable source')


@dataclass(frozen=True)
class TechnicalSignoffSummary:
    """Technical conformance recorded by Layer 0. This is not permission to submit for manufacturing."""
    layer0_all_can_tapeout: bool
    missing_artifacts: tuple[str, ...] = ()
    hard_blockers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.layer0_all_can_tapeout) is not bool:
            raise ValueError('layer0_all_can_tapeout must be bool')
        if self.layer0_all_can_tapeout and (self.missing_artifacts or self.hard_blockers):
            raise ValueError('technical conformance contradicts missing artifacts or hard blockers')

    @classmethod
    def from_layer0(cls, layer0: dict[str, Any]) -> 'TechnicalSignoffSummary':
        return cls(
            layer0_all_can_tapeout=layer0['all_can_tapeout'],
            missing_artifacts=tuple(layer0.get('missing_artifacts') or ()),
            hard_blockers=tuple(layer0['hard_blockers']),
        )


@dataclass(frozen=True)
class ParsedTestcase:
    """One JUnit `<testcase>` as reported. An absent name stays an empty string."""
    name: str
    failed: bool
    errored: bool
    skipped: bool


@dataclass(frozen=True)
class ParsedPrecheckXml:
    """Lossless precheck `results.xml` content: every testcase in document order, before any policy decision."""
    testcases: tuple[ParsedTestcase, ...] = ()
    suite_errors: tuple[BlockerItem, ...] = ()
    xml_sha256: str | None = None
    parse_error_code: PrecheckParseErrorCode | None = None
    parse_error_detail: str | None = None

    def __post_init__(self) -> None:
        if self.ok:
            if self.xml_sha256 is None or self.parse_error_detail is not None:
                raise ValueError('parsed precheck XML needs a content digest and no parse error')
        elif self.parse_error_detail is None or self.xml_sha256 or self.testcases or self.suite_errors:
            raise ValueError('refused precheck XML carries only its parse error')

    @property
    def ok(self) -> bool:
        return self.parse_error_code is None


def verify_graph(graph: dict[str, Any]) -> str:
    """Enforce structural, provenance, DUT equivalence, and Merkle stale invariants on G."""
    if not isinstance(graph, dict) or graph.get('schema') != GRAPH_SCHEMA:
        raise ValueError('unsupported evidence graph schema')
    canonical(graph)  # Strictly reject floats, NaNs, or non-canonical types.

    by_id: dict[str, dict[str, Any]] = {}
    for n in graph.get('nodes') or []:
        fields(n, {'id', 'kind', 'origin', 'scope', 'status', 'summary', 'attrs'}, 'graph.node')
        if n['kind'] not in NODE_KINDS or n['origin'] not in ORIGINS:
            raise ValueError(f'invalid node kind or origin: {n["id"]}')
        if n['id'] in by_id:
            raise ValueError(f'duplicate node id: {n["id"]}')
        if n['kind'] == 'Risk':
            rc = n['attrs'].get('risk_class')
            if rc not in RISK_CLASSES:
                raise ValueError(f'invalid risk_class on {n["id"]}: {rc!r}')
        by_id[n['id']] = n

    verified_claims: set[str] = set()
    for e in graph.get('edges') or []:
        fields(e, {'from', 'to', 'kind'}, 'graph.edge')
        if e['kind'] not in EDGE_KINDS:
            raise ValueError(f'invalid edge kind: {e["kind"]}')
        if e['from'] not in by_id or e['to'] not in by_id:
            raise ValueError(f'dangling edge: {e["from"]} -> {e["to"]}')
        src = by_id[e['from']]
        dst = by_id[e['to']]
        # Invariant 1: No AI self-certification!
        if e['kind'] == 'verifies':
            if src['origin'] == 'ai_unverified':
                raise ValueError(f'ai_unverified node cannot emit verifies edge: {src["id"]}')
            if dst['kind'] == 'Claim':
                verified_claims.add(dst['id'])

    stale_scopes = set((graph.get('meta') or {}).get('stale_scopes') or [])
    for nid, n in by_id.items():
        if n['kind'] == 'Claim' and n['status'] == 'Verified':
            if nid not in verified_claims:
                raise ValueError(f'Verified Claim lacks mechanical verifies edge: {nid}')
            # Invariant 3: Merkle Stale Propagation!
            if n['scope'] in stale_scopes:
                raise ValueError(f'Claim in stale DAG scope cannot be Verified: {nid}')

    # Invariant 2: Mechanical DUT Equivalence Check!
    duts_per_scope: dict[str, set[str]] = defaultdict(set)
    for b in ((graph.get('tables') or {}).get('bindings') or []):
        if b.get('dut_sha256'):
            duts_per_scope[b['scope']].add(b['dut_sha256'])
    blocker_scopes = {
        n['scope'] for n in by_id.values()
        if n['kind'] == 'Risk' and n['attrs'].get('risk_class') == 'HARD_BLOCKER'
        and n['attrs'].get('category') == 'DUT Equivalence Mismatch'
    }
    for scope, shas in duts_per_scope.items():
        if len(shas) > 1 and scope not in blocker_scopes:
            raise ValueError(f'unrecorded DUT equivalence mismatch for scope {scope}')

    return digest(graph)
