"""Display-only locale changes must preserve the trusted inputs and machine interface."""
from collections import Counter
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from string import Formatter
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from prism_core.hg2_dossier import build_manifest
from prism_runtime.cli import main
from prism_runtime.doctor import _launch_failure, _PIN_DETAILS
from prism_runtime.i18n import catalog, display_language, language, tr
from prism_runtime.interview_display import confirmation_rows
from prism_runtime.interview_session import (
    format_interview_report_text, load_jsonl, run_interview_turn,
)
from prism_runtime.review_html import compile_review_html
from prism_runtime.review_layout import compose
from prism_runtime.review_sheet import evaluate_signoff_ssot
from test_hg2_dossier import MODELS, _audit
from test_human_review import review_layer
from test_pre_hg1 import _init_chip_repo, _sample_intent


class DisplayTests(unittest.TestCase):
    def test_catalog_parity_and_fallback(self):
        ja, en = catalog('ja'), catalog('en')
        self.assertTrue(ja)
        self.assertEqual(ja.keys(), en.keys())

        def slots(message):
            return Counter((k, fmt, conv) for _, k, fmt, conv in Formatter().parse(message) if k is not None)

        for key in ja:
            self.assertEqual(slots(ja[key]), slots(en[key]), key)
        self.assertEqual(language(), 'ja')
        with display_language('en'):
            with patch('prism_runtime.i18n.catalog', side_effect=lambda lang: ja if lang == 'ja' else {}):
                self.assertEqual(tr('gate.hold'), '[ja] ' + ja['gate.hold'])
            with self.assertRaises(ValueError):
                with display_language('../ja'):
                    self.fail()
            self.assertEqual(language(), 'en')
        self.assertEqual(language(), 'ja')

    def test_cli_readback_preserves_status_and_report(self):
        with TemporaryDirectory() as d:
            base = Path(d)
            root = base / 'chip'
            _init_chip_repo(root)
            intent = base / 'intent.json'
            record = _sample_intent()
            intent.write_text(json.dumps(record))
            link = base / 'external-link'
            link.symlink_to(intent)
            commands = [
                ['interview-check', '--root', str(root), '--intent', str(intent)],
                ['interview', '--root', str(root), '--intent', str(link), '--log', str(base/'log.jsonl')],
            ]
            for command in commands:
                outputs = []
                for lang in ('ja', 'en'):
                    for flag in ([], ['--json']):
                        with redirect_stdout(StringIO()) as out:
                            code = main([*command, '--lang', lang, *flag])
                        self.assertEqual(code, 0, str(command[0]))
                        if flag:
                            outputs.append(out.getvalue())
                        else:
                            self.assertIn('≥ 50000 uV', out.getvalue())
                            self.assertIn(catalog(lang)['cli.summary'], out.getvalue())
                self.assertEqual(outputs[0], outputs[1])
            self.assertEqual(record, json.loads(intent.read_text()))

    def test_original_answer_stays_in_external_ledger(self):
        with TemporaryDirectory() as d:
            base = Path(d)
            root = base / 'chip'
            _init_chip_repo(root)
            intent = base / 'intent.json'
            intent.write_text(json.dumps(_sample_intent()))
            args = dict(chip_root=root, log_path=base/'log.jsonl')
            source = '  threshold: 50 mV\n  条件\u2028A\u2029B\u0085C  ' + 'x' * 310 + ' private suffix'
            with display_language('en'):
                answer = run_interview_turn(intent, action='answer', dimension='pvt_mc_verification_scope',
                                            answer=source, answer_lang='ja', **args)
                run_interview_turn(intent, action='answer', dimension='resource_abort_policy',
                                   answer='recommendation', decision_source='delegated', **args)
                exported = run_interview_turn(intent, action='export', **args)
            records = load_jsonl(base/'answer_ledger.jsonl')
            self.assertEqual(records[0]['raw_human_text'], source)
            self.assertEqual(records[0]['human_locale'], 'ja')
            self.assertNotIn('raw_human_text', records[1])
            self.assertNotIn('human_locale', records[1])
            for value in (answer, exported, json.loads(intent.read_text()), load_jsonl(base/'log.jsonl')):
                self.assertNotIn('private suffix', str(value))
                self.assertNotIn('raw_human_text', str(value))
            self.assertNotIn('threshold: 50 mV', str(confirmation_rows(exported['exported_intent'])))

    def test_synthetic_intent_and_question_origin(self):
        record = _sample_intent()
        record['interview_skipped'] = True
        with display_language('en'):
            rows = str(confirmation_rows(record))
            self.assertIn('Interview skipped', rows)
            self.assertNotIn('Interview limits', rows)
            q = catalog('ja')['interview.question.budget']
            why = catalog('ja')['interview.missing.budget']
            report = dict(project='abc', ready_for_ralplan=False, weighted_clarity_permille=0,
                          ambiguity_permille=1000, max_ambiguity_permille=350,
                          next_question=dict(dimension='resource_abort_policy', question=q+' 【構造不足: '+why+'】',
                                             agent_question=q, structural_reason=why))
            out = format_interview_report_text(report)
            self.assertIn(catalog('en')['interview.question.budget'], out)
            self.assertIn(catalog('en')['interview.missing.budget'], out)
            self.assertNotIn('構造不足', out)
            report['next_question']['question'] = '自由記述 ' + q
            self.assertIn('自由記述 ' + q, format_interview_report_text(report))

    def test_localized_review_preserves_actions_measurements_and_source(self):
        audit = _audit()
        m = build_manifest(review_layer(worst='38.5'), audit, MODELS)
        source = evaluate_signoff_ssot(m, audit, attempt_budget={'used': 3, 'max': 3},
                                      coverage=[dict(test='PVT', planned=45, executed=9, failed=0)])
        baseline = deepcopy((m, audit, source['allowed_actions'], source['evidence_graph']))
        for lang in ('en', 'ja'):
            s = deepcopy(source)
            with display_language(lang):
                md = compose(s, m, '原票 · <script>untrusted()</script>', {}, audit=audit)
                page = compile_review_html('sample', md, {}, m, ssot=s)
            self.assertEqual(baseline, (m, audit, s['allowed_actions'], s['evidence_graph']))
            self.assertEqual(md.count('<!-- review:appendix -->'), 1)
            self.assertIn('lang="'+lang+'"', page)
            self.assertEqual(s['reader']['language'], lang)
            self.assertIn('原票', page)
            self.assertNotIn('<script>untrusted()', page)
            for body in [md, page]:
                for term in ['38.5°','50°','11.5°',catalog(lang)['gate.hold'],
                             'Tapeout is blocked' if lang=='en' else 'テープアウトできない理由']:
                    self.assertIn(term, body)

    def test_safe_failure_detail(self):
        report = dict(checks=[dict(name='engine', status='FAIL', detail=_PIN_DETAILS['unexpected engine origin']),
                              dict(name='workflow', status='FAIL', detail='opaque credential')])
        with display_language('en'):
            error = _launch_failure(report)
        self.assertIn('unexpected engine origin', error)
        self.assertIn('Could not check', error)
        self.assertNotIn('opaque credential', error)
        self.assertNotIn('次の操作', error)
