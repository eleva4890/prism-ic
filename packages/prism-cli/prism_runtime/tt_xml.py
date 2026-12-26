"""Strict JUnit `results.xml` parsing for the Tiny Tapeout official precheck (P0-04).

Parsing only: extracts every testcase in document order without judging it. The pass/fail policy stays in
`prism_core.tt_evidence.validate_parsed_precheck`, which never sees XML.
"""
from __future__ import annotations

from typing import Any
from xml.etree import ElementTree as ET

from prism_core.canonical import digest
from prism_core.evidence_types import BlockerItem, ParsedPrecheckXml, ParsedTestcase
from prism_core.tt_evidence import validate_parsed_precheck


def _parse_junit_testcases(xml_text: str) -> tuple[list[ParsedTestcase], list[BlockerItem]]:
    """Strict JUnit XML parser using stdlib ElementTree (P0-04: rejects malformed/mismatched/truncated XML)."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f'malformed XML: {exc}') from exc

    if root.tag not in ('testsuites', 'testsuite'):
        raise ValueError(f'results.xml root must be <testsuites> or <testsuite>, got <{root.tag}>')

    suites: list[ET.Element] = []
    suite_errors: list[BlockerItem] = []
    if root.tag == 'testsuite':
        suites = [root]
    else:
        for child in list(root):
            if child.tag != 'testsuite':
                raise ValueError(f'unexpected child <{child.tag}> under <testsuites>')
            suites.append(child)
        if not suites:
            raise ValueError('<testsuites> contains zero <testsuite> elements')

    out: list[ParsedTestcase] = []
    for suite in suites:
        for attr in ('failures', 'errors', 'skipped'):
            raw_count = suite.attrib.get(attr)
            if raw_count is not None:
                try:
                    n = int(raw_count)
                except ValueError as exc:
                    raise ValueError(f'non-integer testsuite {attr} attribute: {raw_count!r}') from exc
                if n < 0:
                    raise ValueError(f'negative testsuite {attr} attribute: {n}')
                if n > 0:
                    suite_errors.append(BlockerItem(
                        f'testsuite_{attr}_nonzero', f'<testsuite> declares {attr}={n} (> 0)',
                    ))
        for child in list(suite):
            if child.tag in ('properties', 'system-out', 'system-err'):
                continue
            if child.tag != 'testcase':
                raise ValueError(f'unexpected element <{child.tag}> inside <testsuite>')
            raw_name = (child.attrib.get('name') or '').strip()
            status_attr = (child.attrib.get('status') or '').strip().lower()
            child_tags = {sub.tag for sub in list(child)}
            out.append(ParsedTestcase(
                name=raw_name,
                failed=('failure' in child_tags) or (status_attr in ('fail', 'failed', 'failure')),
                errored=('error' in child_tags) or (status_attr in ('error', 'errored')),
                skipped=('skipped' in child_tags) or (status_attr in ('skip', 'skipped')),
            ))
    return out, suite_errors


def parse_junit_precheck_xml(xml_text: str) -> ParsedPrecheckXml:
    """Extract precheck testcases, suite counters and the content digest, or the reason parsing was refused."""
    if not isinstance(xml_text, str) or not xml_text.strip():
        return ParsedPrecheckXml(
            parse_error_code='empty_precheck_xml', parse_error_detail='precheck results.xml is empty',
        )
    # Refuse DOCTYPE / ENTITY XML bombs
    if '<!DOCTYPE' in xml_text.upper() or '<!ENTITY' in xml_text.upper():
        return ParsedPrecheckXml(
            parse_error_code='unsafe_xml_entity',
            parse_error_detail='DOCTYPE/ENTITY declarations are forbidden in results.xml',
        )
    try:
        testcases, suite_errors = _parse_junit_testcases(xml_text)
    except ValueError as exc:
        return ParsedPrecheckXml(
            parse_error_code='malformed_precheck_xml', parse_error_detail=f'results.xml parse error: {exc}',
        )
    return ParsedPrecheckXml(
        testcases=tuple(testcases), suite_errors=tuple(suite_errors), xml_sha256=digest({'xml': xml_text}),
    )


def validate_precheck_xml(
    xml_text: str,
    *,
    shuttle: str,
    tools_sha: str,
    action_sha: str | None = None,
    exit_code: int = 0,
    input_gds_sha256: str | None = None,
    expected_gds_sha256: str | None = None,
    require_gds_binding: bool = False,
    results_md_text: str | None = None,
) -> dict[str, Any]:
    """Parse official precheck `results.xml` and apply the pinned shuttle policy (P0-03/P0-04)."""
    return validate_parsed_precheck(
        parse_junit_precheck_xml(xml_text),
        shuttle=shuttle,
        tools_sha=tools_sha,
        action_sha=action_sha,
        exit_code=exit_code,
        input_gds_sha256=input_gds_sha256,
        expected_gds_sha256=expected_gds_sha256,
        require_gds_binding=require_gds_binding,
        results_md_text=results_md_text,
    )
