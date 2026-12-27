"""Layer boundaries of the Tiny Tapeout XML / GDSII readers and the internal evidence types (W2-F2)."""
from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import FrozenInstanceError, fields as dataclass_fields, is_dataclass
from hashlib import sha256
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest

from adapters import gds_reader
from prism_core import evidence_graph, evidence_types, knowledge, tt_evidence
from prism_core.canonical import digest
from prism_core.evidence_types import (
    ArtifactVerificationFact,
    BlockerItem,
    EvidenceProvenance,
    ParsedPrecheckXml,
    ParsedTestcase,
    TechnicalSignoffSummary,
)
from prism_core.tt_shuttle import get_shuttle_profile, resolve_precheck_revision
from prism_runtime import documents, tt_chip, tt_xml

PACKAGE = Path(__file__).parents[1]
SHUTTLE = 'ttsky26e'
TOOLS_SHA = get_shuttle_profile(SHUTTLE, flow='custom_gds')['default_tools_sha']
CHECKS = tuple(resolve_precheck_revision(SHUTTLE, TOOLS_SHA)['checks'])
GDS_SHA = sha256(b'submission').hexdigest()


def _case(name: str, inner: str = '', attrs: str = '') -> str:
    return f'<testcase name="{name.replace("&", "&amp;")}"{attrs}>{inner}</testcase>'


def _suite(cases: list[str], attrs: str = '') -> str:
    return f'<testsuites><testsuite name="precheck"{attrs}>{"".join(cases)}</testsuite></testsuites>'


def _full(**inner: str) -> list[str]:
    """All pinned checks in order; `first='<failure/>'` puts a child into the first one."""
    return [_case(c, inner.get('first', '') if i == 0 else '') for i, c in enumerate(CHECKS)]


def _validate(xml: str, **kwargs) -> dict:
    options = {
        'shuttle': SHUTTLE, 'tools_sha': TOOLS_SHA, 'input_gds_sha256': GDS_SHA,
        'expected_gds_sha256': GDS_SHA, 'require_gds_binding': True, **kwargs,
    }
    return tt_xml.validate_precheck_xml(xml, **options)


def _record(tag: int, payload: bytes = b'') -> bytes:
    payload += b'\x00' * (len(payload) % 2)
    return struct.pack('>HH', 4 + len(payload), tag) + payload


def _gds(*cells: tuple[str, tuple[str, ...]]) -> bytes:
    stamp = b'\x00' * 24
    out = _record(0x0002, b'\x02\x58') + _record(0x0102, stamp) + _record(0x0206, b'LIB') + _record(0x0305, b'\x00' * 16)
    for name, refs in cells:
        out += _record(0x0502, stamp) + _record(0x0606, name.encode())
        for ref in refs:
            out += _record(0x0A00) + _record(0x1206, ref.encode()) + _record(0x1003, b'\x00' * 8) + _record(0x1100)
        out += _record(0x0700)
    return out + _record(0x0400)


class PrecheckXmlBoundaryTests(unittest.TestCase):
    def test_every_error_code_survives_the_split(self):
        good = _suite(_full())
        swapped = [_case(c) for c in (CHECKS[1], CHECKS[0], *CHECKS[2:])]
        cases = {
            'precheck_nonzero_exit': (good, {'exit_code': 1}),
            'missing_precheck_gds_sha256': (good, {'input_gds_sha256': None}),
            'missing_expected_gds_sha256': (good, {'expected_gds_sha256': None}),
            'precheck_gds_sha_mismatch': (good, {'input_gds_sha256': 'a' * 64}),
            'empty_precheck_xml': (' \n', {}),
            'unsafe_xml_entity': ('<!DOCTYPE testsuites>' + good, {}),
            'malformed_precheck_xml': (good[:-3], {}),
            'empty_testcases': (_suite([]), {}),
            'unnamed_testcase': (_suite([*_full(), _case('')]), {}),
            'duplicate_check': (_suite([*_full(), _case(CHECKS[0])]), {}),
            'precheck_failure': (_suite(_full(first='<failure/>')), {}),
            'precheck_error': (_suite(_full(first='<error/>')), {}),
            'precheck_skipped': (_suite(_full(first='<skipped/>')), {}),
            'missing_precheck_items': (_suite(_full()[:-1]), {}),
            'unexpected_precheck_items': (_suite([*_full(), _case('Unknown check')]), {}),
            'precheck_order_mismatch': (_suite(swapped), {}),
            'empty_results_md': (good, {'results_md_text': ' '}),
            'testsuite_failures_nonzero': (_suite(_full(), ' failures="1"'), {}),
            'testsuite_errors_nonzero': (_suite(_full(), ' errors="2"'), {}),
            'testsuite_skipped_nonzero': (_suite(_full(), ' skipped="3"'), {}),
        }
        self.assertEqual(len(cases), 20)
        for code, (xml, kwargs) in cases.items():
            with self.subTest(code=code):
                res = _validate(xml, **kwargs)
                expected = {code, 'missing_precheck_items'} if code == 'empty_testcases' else {code}
                self.assertEqual({e['code'] for e in res['errors']}, expected)
                self.assertFalse(res['ok'])
                unverified = code in ('missing_precheck_gds_sha256', 'missing_expected_gds_sha256')
                self.assertEqual(res['status'], 'UNVERIFIED' if unverified else 'FAIL')

        ok = _validate(good)
        self.assertEqual((ok['status'], ok['errors'], ok['checks_found']), ('PASS', [], list(CHECKS)))
        self.assertEqual(ok['xml_sha256'], digest({'xml': good}))
        self.assertIs(ok['precheck_sufficient_for_tapeout'], False)

    def test_parser_keeps_order_names_and_flags_without_judging(self):
        xml = (
            '<testsuites><testsuite failures="1" skipped="2"><properties/>'
            + _case(' b ', '<failure message="x"/>') + _case('a', attrs=' status="Skipped"') + _case('')
            + '</testsuite><testsuite errors="0">' + _case('a', '<error/><skipped/>') + '<system-out/></testsuite></testsuites>'
        )
        parsed = tt_xml.parse_junit_precheck_xml(xml)
        self.assertTrue(parsed.ok)
        self.assertEqual(parsed.testcases, (
            ParsedTestcase('b', failed=True, errored=False, skipped=False),
            ParsedTestcase('a', failed=False, errored=False, skipped=True),
            ParsedTestcase('', failed=False, errored=False, skipped=False),
            ParsedTestcase('a', failed=False, errored=True, skipped=True),
        ))
        self.assertEqual([e.code for e in parsed.suite_errors], ['testsuite_failures_nonzero', 'testsuite_skipped_nonzero'])
        self.assertEqual(parsed.xml_sha256, digest({'xml': xml}))
        with self.assertRaises(FrozenInstanceError):
            parsed.testcases = ()  # type: ignore[misc]

    def test_malformed_documents_carry_only_their_parse_error(self):
        case = _case('a')
        for label, xml in {
            'not text': None, 'truncated': '<testsuites><testsuite>', 'crossed tags': '<testsuites><testsuite></testsuites></testsuite>',
            'wrong root': f'<report>{case}</report>', 'no suite': '<testsuites/>',
            'foreign suite child': '<testsuites><testsuite><note/></testsuite></testsuites>',
            'foreign root child': f'<testsuites>{case}</testsuites>',
            'text counter': _suite([case], ' failures="many"'), 'negative counter': _suite([case], ' errors="-1"'),
            'entity': '<!ENTITY e "x">' + _suite([case]), 'lone surrogate': _suite([_case('\ud800')]),
        }.items():
            with self.subTest(xml=label):
                parsed = tt_xml.parse_junit_precheck_xml(xml)  # type: ignore[arg-type]
                self.assertFalse(parsed.ok)
                self.assertEqual((parsed.testcases, parsed.suite_errors, parsed.xml_sha256), ((), (), None))
                res = _validate(xml)  # type: ignore[arg-type]
                self.assertEqual([e['code'] for e in res['errors']], [parsed.parse_error_code])
                self.assertEqual(res['status'], 'FAIL')
                self.assertNotIn('xml_sha256', res)

    def test_core_policy_accepts_only_parsed_testcases(self):
        self.assertFalse(hasattr(tt_evidence, 'validate_precheck_xml'))
        for raw in (_suite(_full()), b'<testsuites/>', {'testcases': []}, None):
            with self.subTest(raw=type(raw).__name__), self.assertRaisesRegex(ValueError, 'ParsedPrecheckXml'):
                tt_evidence.validate_parsed_precheck(raw, shuttle=SHUTTLE, tools_sha=TOOLS_SHA)
        # A result can never look parsed without a content digest, or carry testcases next to a parse error.
        case = ParsedTestcase('a', failed=False, errored=False, skipped=False)
        for bad in (
            {}, {'testcases': (case,)}, {'xml_sha256': 'a' * 64, 'parse_error_detail': 'x'},
            {'parse_error_code': 'malformed_precheck_xml'},
            {'parse_error_code': 'malformed_precheck_xml', 'parse_error_detail': 'x', 'testcases': (case,)},
        ):
            with self.subTest(fields=sorted(bad)), self.assertRaises(ValueError):
                ParsedPrecheckXml(**bad)


class GdsReaderBoundaryTests(unittest.TestCase):
    def test_reader_is_the_public_tt_chip_function_and_imports_only_stdlib(self):
        self.assertIs(tt_chip.inspect_gds_top_cells, gds_reader.inspect_gds_top_cells)
        tree = ast.parse((PACKAGE / 'adapters/gds_reader.py').read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                self.assertIn((node.module or '').split('.')[0], sys.stdlib_module_names)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertIn(alias.name.split('.')[0], sys.stdlib_module_names)

    def test_states_and_result_shape(self):
        good = _gds(('top', ('a', 'b')), ('a', ('leaf',)), ('b', ('leaf',)), ('leaf', ()))
        cases = {
            'verified': (good, 'VERIFIED', ['top']),
            'two tops': (_gds(('top', ()), ('orphan', ())), 'AMBIGUOUS', ['top', 'orphan']),
            'cycle': (_gds(('top', ()), ('a', ('b',)), ('b', ('a',))), 'INVALID', []),
            'undefined reference': (_gds(('top', ('gone',))), 'INVALID', []),
            'truncated': (good[:-2], 'INVALID', []),
            'trailing bytes': (good + b'x', 'INVALID', []),
            'empty': (b'', 'INVALID', []),
        }
        base_keys = {'status', 'path', 'top_cells', 'defined_cells', 'observed_top_cell', 'detail'}
        with TemporaryDirectory(prefix='prism-gds-boundary-') as td:
            path = Path(td) / 'x.gds'
            for label, (stream, status, tops) in cases.items():
                with self.subTest(stream=label):
                    path.write_bytes(stream)
                    res = gds_reader.inspect_gds_top_cells(path)
                    self.assertEqual((res['status'], res['top_cells']), (status, tops), res['detail'])
                    self.assertEqual(res['observed_top_cell'], 'top' if status == 'VERIFIED' else None)
                    has_digest = status in ('VERIFIED', 'AMBIGUOUS')
                    self.assertEqual(set(res), base_keys | ({'sha256'} if has_digest else set()))
                    if has_digest:
                        self.assertEqual(res['sha256'], sha256(stream).hexdigest())
            self.assertEqual(gds_reader.inspect_gds_top_cells(Path(td) / 'none.gds')['status'], 'MISSING')

    def test_file_limits_match_the_runtime_reader(self):
        with TemporaryDirectory(prefix='prism-gds-boundary-') as td:
            real = Path(td) / 'real.gds'
            real.write_bytes(_gds(('top', ())))
            link = Path(td) / 'link.gds'
            link.symlink_to(real)
            large = Path(td) / 'large.gds'
            with large.open('wb') as stream:
                stream.truncate(4 * 1024**2 + 1)
            self.assertEqual(gds_reader.inspect_gds_top_cells(real)['status'], 'VERIFIED')
            for path in (link, large):
                with self.subTest(path=path.name):
                    with self.assertRaises(ValueError) as ctx:
                        documents.read_file(path)
                    res = gds_reader.inspect_gds_top_cells(path)
                    self.assertEqual((res['status'], res['detail']), ('INVALID', f'cannot read GDS file: {ctx.exception}'))


class EvidenceTypeTests(unittest.TestCase):
    def test_types_are_frozen_and_carry_no_manufacturing_authority(self):
        types = [t for t in vars(evidence_types).values() if is_dataclass(t) and isinstance(t, type)]
        self.assertGreaterEqual(len(types), 6)
        for cls in types:
            with self.subTest(type=cls.__name__):
                self.assertTrue(cls.__dataclass_params__.frozen)  # type: ignore[attr-defined]
                self.assertFalse({'can_tapeout', 'can_ship', 'can_promote'} & {*dir(cls), *(f.name for f in dataclass_fields(cls))})

    def test_technical_summary_reports_layer0_without_granting_authority(self):
        ready = TechnicalSignoffSummary.from_layer0({'all_can_tapeout': True, 'hard_blockers': []})
        self.assertIs(ready.layer0_all_can_tapeout, True)
        blocked = TechnicalSignoffSummary.from_layer0(
            {'all_can_tapeout': False, 'missing_artifacts': ['final_gds'], 'hard_blockers': ['missing_required_artifact:final_gds']})
        self.assertEqual((blocked.layer0_all_can_tapeout, blocked.missing_artifacts), (False, ('final_gds',)))
        for bad in (
            {'all_can_tapeout': True, 'hard_blockers': ['x']},
            {'all_can_tapeout': True, 'hard_blockers': [], 'missing_artifacts': ['final_gds']},
            {'all_can_tapeout': 1, 'hard_blockers': []},
        ):
            with self.subTest(layer0=bad), self.assertRaises(ValueError):
                TechnicalSignoffSummary.from_layer0(bad)

    def test_artifact_pass_needs_a_digest_from_a_verifiable_source(self):
        measured = EvidenceProvenance('measured', 'oracle-dag#I_top')
        self.assertEqual(ArtifactVerificationFact('final_gds', 'PASS', measured, GDS_SHA).sha256, GDS_SHA)
        ArtifactVerificationFact('final_gds', 'UNVERIFIED', EvidenceProvenance('declared', 'info.yaml'))
        for provenance, value in (
            (measured, None), (measured, 'MISSING'),
            (EvidenceProvenance('declared', 'info.yaml'), GDS_SHA), (EvidenceProvenance('estimated', 'model'), GDS_SHA),
        ):
            with self.subTest(kind=provenance.kind, sha256=value), self.assertRaises(ValueError):
                ArtifactVerificationFact('final_gds', 'PASS', provenance, value)
        self.assertEqual(BlockerItem('code', 'why').as_dict(), {'code': 'code', 'detail': 'why'})

    def test_one_graph_check_is_shared_and_still_guards_knowledge_extraction(self):
        self.assertIs(evidence_graph.verify_graph, evidence_types.verify_graph)
        self.assertIs(knowledge.verify_graph, evidence_types.verify_graph)
        for name in ('GRAPH_SCHEMA', 'NODE_KINDS', 'EDGE_KINDS', 'ORIGINS', 'RISK_CLASSES'):
            self.assertIs(getattr(evidence_graph, name), getattr(evidence_types, name))
        graph = evidence_graph.compile_evidence_graph(project='w2f2', epoch=1, candidate_id='cand_1')
        self.assertEqual(knowledge.extract_compiled_guards(graph), {'proven_infeasibilities': [], 'promoted_assertions': []})
        forged = deepcopy(graph)
        forged['nodes'].append({
            'id': 'CLM:forged', 'kind': 'Claim', 'origin': 'ai_unverified', 'scope': 'Top',
            'status': 'Verified', 'summary': 'unbacked', 'attrs': {},
        })
        for extract in (knowledge.extract_compiled_guards, knowledge.extract_bayesian_priors):
            with self.subTest(extract=extract.__name__), self.assertRaisesRegex(ValueError, 'lacks mechanical verifies edge'):
                extract(forged)


if __name__ == '__main__':
    unittest.main()
