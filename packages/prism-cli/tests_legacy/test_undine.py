from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest

from adapters.undine.native import wait_for_run
from examples.reference.measure import PROJECT, RC, replay, run
from examples.reference.netlist import equivalent, parse
from adapters.undine.projection import measurements, render_waveform, sampler, summarize
from prism_core.canonical import digest


def hashes(folder):
    return {p.name: sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}


class PortableTests(unittest.TestCase):
    def test_graph_equivalence_with_reordered_devices_and_renamed_internal_nodes(self):
        left = parse(".subckt rc a b\nR1 a mid 1k\nC1 mid b 1n\n.ends", "rc")
        right = parse(".subckt rc in out\nCz out renamed 1e-9 m=1\nRz renamed in 1000\n.ends rc", "rc")
        wrong = parse(".subckt rc in out\nCz out in 1n\nRz renamed in 1000\n.ends rc", "rc")
        self.assertTrue(equivalent(left, right))
        self.assertFalse(equivalent(left, wrong))

    def test_value_drift_and_port_swap(self):
        baseline = parse(".subckt rc a b\nR1 a b 1k\nC1 b 0 1n\n.ends", "rc")
        drift = parse(".subckt rc a b\nR1 a b 2k\nC1 b 0 1n\n.ends", "rc")
        swap = parse(".subckt rc b a\nR1 a b 1k\nC1 b 0 1n\n.ends", "rc")
        self.assertFalse(equivalent(baseline, drift))
        self.assertFalse(equivalent(baseline, swap))

    def test_unsupported_cards_and_values_fail_closed(self):
        for card in (".include ignored", "L1 a b 1n", "R1 a b {param}", "R1 a b 1k m=2"):
            with self.subTest(card=card), self.assertRaises(ValueError):
                parse(f".subckt rc a b\n{card}\n.ends", "rc")

    def test_case_insensitive_cell_and_no_ambiguous_pins(self):
        deck = '.SUBCKT RC A B\nR1 A B 1K\n.ENDS RC'
        self.assertEqual(parse(deck, 'RC'), parse(deck.lower(), 'rc'))
        for other in (deck.replace('RC', 'OTHER'), deck.replace('A B', 'A a'), deck.replace('R1', 'X1')):
            with self.assertRaises(ValueError):
                parse(other, 'RC')

    def test_waveform_endpoints_interpolation_and_more_than_four_probes(self):
        times = [0, 2e-9]
        values = [2, 4]
        sample = sampler(times, {'out': values})
        values[1] = float('nan')
        self.assertEqual([sample('out', i) for i in range(3)], [2, 3, 4])
        for when, ns in [(times, -1), (times, 3), ([0, 0], 0), ([1, 0], 0)]:
            with self.assertRaises(ValueError):
                sampler(when, {'out': [2, 4]})('out', ns)
        for invalid in ({}, {'a': [0]}, {'b': [0, float('nan')]}):
            with self.assertRaises(ValueError):
                render_waveform('job', 'raw', times, invalid)
            with self.assertRaises(ValueError):
                sampler(times, invalid)
        html = render_waveform('job', 'raw', times, {str(i): [0, i] for i in range(6)})
        self.assertEqual(html.count('<polyline'), 6)

    def test_waveform_and_measure_validation(self):
        traces = {"v(out)": [0.0, 0.8]}
        self.assertEqual(summarize([0.0, 1.0], traces)["v(out)"]["final"], 0.8)
        self.assertIn("raw-sha", render_waveform("job", "raw-sha", [0.0, 1.0], traces))
        self.assertEqual(measurements("out_final = 8.0e-1\n", ["out_final"]), {"out_final": 0.8})
        for value in ['0.9834037', '0.983404']:
            measured = measurements(f'out_final = {value}\n', ['out_final'])
            self.assertEqual(round(measured['out_final'] * 1_000_000), 983404)
        for log in ("", "out_final = nan", "out_final = 1\nout_final = 2"):
            with self.subTest(log=log), self.assertRaises(ValueError):
                measurements(log, ["out_final"])
        with self.assertRaises(ValueError):
            summarize([0.0, 0.0], traces)
        with self.assertRaises(ValueError):
            summarize([0.0, 1.0], {"v(out)": [0.0, float("inf")]})


@unittest.skipUnless(os.environ.get('PRISM_TEST_REPLAY') == '1', 'requires ngspice, iverilog and vvp')
class ReplayTests(unittest.TestCase):
    def test_rc_and_skeleton(self):
        rc = replay('rc', ohms=1062)['measurements_uv']
        self.assertLessEqual(abs(rc['out_final'] - 989990), 1)
        self.assertLessEqual(abs(rc['out_peak'] - 990890), 1)
        # 42 and 47 can disagree on row counts and output precision. Neither identifies a job.
        for ohms, expected in [(1193, 983404), (1200, 983002), (1400, 969577)]:
            rc = replay('rc', ohms=ohms)['measurements_uv']
            self.assertLessEqual(abs(rc['out_final'] - expected), 1)
        trace = replay('skeleton')['trace']
        self.assertEqual(trace['samples_mv'], [213, 523, 710, 824, 893, 723, 439, 266, 161, 98])
        self.assertEqual((trace['above'], trace['ready']), ('0001100000', '0000100000'))
        for bad in [0, 1401, 1000.0, '1k']:
            with self.assertRaises(ValueError):
                replay('rc', ohms=bad)


@unittest.skipUnless(os.environ.get("PRISM_TEST_UNDINE") == "1", "requires local Undine and ngspice")
class UndineIntegrationTests(unittest.TestCase):
    def test_one_reference_run_and_independent_ui_job(self):
        from undine.server.api import Server

        with tempfile.TemporaryDirectory() as tmp:
            root = run(Path(tmp), 'rc')
            artifact = root / "evidence"
            snapshots = hashes(artifact)
            record = json.loads((artifact / "EvidenceRecord.json").read_bytes())
            review = json.loads((artifact / "ReviewManifest.json").read_bytes())
            spec = json.loads((artifact / "BuildSpec.json").read_bytes())
            self.assertEqual(record['build_sha256'], digest(spec))
            self.assertEqual(record['raw_sha256'], snapshots['simulation.raw'])
            self.assertEqual(record['env_sha256'], snapshots['EnvDigest.json'])
            self.assertEqual(review['sha256'], {k: v for k, v in snapshots.items() if k != 'ReviewManifest.json'})
            self.assertIn(record['raw_sha256'], (artifact / 'waveform.html').read_text())
            self.assertTrue(record['netlist_match'])
            self.assertFalse(record['can_promote'])
            self.assertGreater(record['measurements_uv']['out_final'], 980000)
            self.assertLess(record['measurements_uv']['out_peak'], 1010000)
            project = root / "projects" / PROJECT
            self.assertEqual(len(list((project / "runs").glob("*/status.json"))), 1)

            # Same operation called by Undine's UI; it gets its own job, outside the bundle.
            server = Server(root / "projects", {}, [], llm_policy="none", job_root=False)
            job = server.start_sim(PROJECT, "analog", "tb_rc_filter", timeout_s=30)
            wait_for_run(server, job)
            self.assertNotEqual(job.id, record['run_id'])
            self.assertEqual(snapshots, hashes(artifact))

    def test_single_analog_run_matches_rtl_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = run(Path(tmp), 'skeleton')
            record = json.loads((root / 'evidence/EvidenceRecord.json').read_bytes())
            self.assertEqual(record['trace'], replay('skeleton')['trace'])
            self.assertEqual(len(list((root / 'projects' / PROJECT / 'runs').glob('*/status.json'))), 1)
            self.assertFalse(record['can_promote'])

    def test_candidate_drift_does_not_run_or_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            candidate = output / "wrong.spice"
            candidate.write_text((RC / 'candidate.spice').read_text().replace('1k', '2k'))
            with self.assertRaisesRegex(ValueError, 'not equivalent'):
                run(output, 'rc', candidate=candidate)
            self.assertFalse(list(output.glob('*/evidence')))
            self.assertFalse(list(output.glob('*/projects/*/runs/*/status.json')))
