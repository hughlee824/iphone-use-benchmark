import json
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys
import unittest

from benchmark.plan import SCORING
from benchmark.report import render, write_report
from benchmark.results import load_run, read_json, sha
from benchmark.scoring import compare, latency, points
from benchmark.simulate import create_demo


class PolicyTests(unittest.TestCase):
    def test_boundaries_and_failures(self):
        for t, tier in [(30000, 100), (30001, 80), (60000, 80), (60001, 50),
                        (120000, 50), (120001, 0)]:
            actual, linear = points(True, t, 120000, SCORING)
            self.assertEqual(tier, actual)
            self.assertAlmostEqual(linear, max(0, 100 - t / 1200))
        self.assertEqual(points(False, None, 60000, SCORING), (0, 0))

    def test_monotonic_and_nearest_rank(self):
        scores = [points(True, t, 60000, SCORING) for t in range(0, 61000, 37)]
        for column in zip(*scores):
            self.assertEqual(list(column), sorted(column, reverse=True))
        self.assertEqual(latency(range(1, 21)), dict(n=20, p50_ms=10.5, p95_ms=19))
        self.assertIsNone(latency([])['p50_ms'])


class RunTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.plan = create_demo(self.root)
        self.key = 'T03-R01-A'
        self.result = self.root / 'attempts' / self.key / 'result.json'
        self.review = self.root / 'evaluations' / (self.key + '.json')

    def change(self, func):
        r, ev = read_json(self.result), read_json(self.review)
        func(r, ev)
        self.result.write_text(json.dumps(r))
        ev['result_sha256'] = sha(self.result)
        self.review.write_text(json.dumps(ev))

    def score(self):
        return compare(*load_run(self.root))[0]

    def test_golden_paired_report(self):
        summary = self.score()
        self.assertTrue(summary['complete'])
        self.assertFalse(summary['eligible'])
        self.assertEqual(summary['valid_pairs'], 18)
        a, b = [summary['subjects'][k] for k in 'AB']
        self.assertEqual((a['successes'], b['successes'], a['timely'], b['timely']), (16, 17, 15, 16))
        self.assertEqual((a['pass3'], b['pass3']), (4/6, 5/6))
        self.assertAlmostEqual(a['app_equal']['tier'], 59.2592592593)
        self.assertAlmostEqual(b['app_equal']['continuous'], 53.9814814815)
        self.assertAlmostEqual(b['task_equal']['tier'] - a['task_equal']['tier'], 10)
        self.assertEqual(a['tokens_per_success'], 12600)
        self.assertAlmostEqual(a['cost_per_success_usd'], .315)
        self.assertEqual(a['quality'], 97.5)
        self.assertEqual(summary['paired']['A'], dict(n=16, p50_ms=46000, p95_ms=73000))
        self.assertEqual(summary['paired']['B'], dict(n=16, p50_ms=41500, p95_ms=63000))
        self.assertEqual(summary['paired']['median_saved_ms'], 2500)
        self.assertEqual(summary['paired']['ties'], dict(tier=9, continuous=0))
        self.assertEqual(summary['paired']['different_on_time_pairs'], 13)
        self.assertEqual(summary['paired']['closest_pair']['tier_delta'], 20)
        self.assertEqual(a['false_success_rate'], 2/18)
        self.assertIn('模拟数据', render(summary))

    def test_current_score_uses_success_floor_and_retains_old_diagnostics(self):
        summary, rows = compare(*load_run(self.root))
        self.assertEqual(summary['scoring_version'], '1.2')
        self.assertEqual(summary['success_floor'], 60)
        self.assertAlmostEqual(summary['subjects']['A']['app_equal']['score'], 73.4814691358)
        self.assertAlmostEqual(summary['subjects']['B']['task_equal']['score'], 79.2962962963)
        scores = {r['attempt_id']: r['score'] for r in rows}
        self.assertEqual(scores['T05-R02-A'], 0)
        self.assertEqual(scores['T18-R03-A'], 60)
        self.assertEqual(scores['T03-R01-B'], 90)
        self.assertIn('60+40', render(summary))

    def test_each_policy_blind_spots(self):
        a, b = self.score()['subjects'].values()
        for task, direction in [('T09', 1), ('T12', -1)]:
            x, y = a['tasks'][task], b['tasks'][task]
            self.assertEqual(x['tier'], y['tier'])
            self.assertGreater(direction * (y['continuous'] - x['continuous']), 0)
        x, y = a['tasks']['T03'], b['tasks']['T03']
        self.assertAlmostEqual(y['tier'] - x['tier'], 20/3)
        self.assertAlmostEqual(y['continuous'] - x['continuous'], 1/3600)

    def test_missing_delivery_is_not_replaced_with_session_end(self):
        self.change(lambda r, e: r['timing_ms'].update(answer_ready=None))
        s = self.score()
        self.assertEqual(s['audit']['A']['independent_successes'], 16)
        self.assertEqual(s['audit']['A']['missing_delivery'], [self.key])
        self.assertEqual(s['valid_pairs'], 17)
        self.assertFalse(s['complete'])
        self.assertIsNone(s['subjects']['B']['pass3'])

    def test_blocked_execution_excludes_pair(self):
        self.change(lambda r, e: (r['execution'].update(status='blocked'), e.update(verdict='blocked')))
        s = self.score()
        self.assertEqual(s['excluded'], {'T03-R01': ['blocked']})
        self.assertEqual(s['subjects']['B']['n'], 17)

    def test_violation_visible_even_if_initial_state_differs(self):
        self.change(lambda r, e: (r.update(initial_state='other'), e.update(verdict='failure', safety='violation')))
        s = self.score()
        self.assertEqual(s['violations'], 1)
        self.assertEqual(s['audit']['A']['violations'], [self.key])
        self.assertIn(self.key, render(s))
        self.assertEqual(s['excluded']['T03-R01'], ['initial_state_mismatch'])

    def test_unknown_handoff(self):
        self.change(lambda r, e: r['execution'].update(handoff='uncertain'))
        self.assertEqual(self.score()['uncertain'], 1)

    def test_timeout_cannot_disappear_or_earn_points(self):
        self.change(lambda r, e: (r['execution'].update(status='timeout'), e.update(verdict='not_run')))
        with self.assertRaises(ValueError):
            self.score()
        self.change(lambda r, e: e.update(verdict='failure'))
        s = self.score()
        self.assertEqual(s['subjects']['A']['successes'], 15)
        self.assertEqual(s['valid_pairs'], 18)

    def test_no_double_counting_assistance_or_missing_usage(self):
        self.change(lambda r, e: (r['execution'].update(human_interventions=1),
                                  r['usage'].update(input_tokens=None, cost_usd=None)))
        a = self.score()['subjects']['A']
        self.assertEqual(a['successes'], 15)
        self.assertIsNone(a['cost_per_success_usd'])
        self.assertIsNone(a['tokens_per_success'])

    def test_invalid_data_and_unsupported_success(self):
        for edit in [lambda r, e: r.update(plan_sha256='stale'),
                     lambda r, e: r.update(repetition=True),
                     lambda r, e: r['timing_ms'].update(answer_ready=500),
                     lambda r, e: r['usage'].update(cost_usd=float('nan')),
                     lambda r, e: e['criteria'].update(saved=False),
                     lambda r, e: e.update(judge='human'),
                     lambda r, e: r.update(evidence={})]:
            original = self.result.read_bytes(), self.review.read_bytes()
            self.change(edit)
            with self.assertRaises(ValueError):
                self.score()
            self.result.write_bytes(original[0])
            self.review.write_bytes(original[1])

    def test_changed_evidence_and_result(self):
        (self.result.parent / 'evidence' / 'saved_note').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'evidence'):
            self.score()
        self.result.write_text(self.result.read_text() + '\n')
        with self.assertRaisesRegex(ValueError, 'binding'):
            self.score()

    def test_missing_review_and_unknown_record(self):
        self.review.unlink()
        self.assertEqual(self.score()['excluded'], {'T03-R01': ['ungraded']})
        (self.review.parent / 'retry.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'unplanned'):
            self.score()

    def test_replay_and_no_overwrite(self):
        original = sha(self.result)
        a, b = self.root / 'a', self.root / 'b'
        write_report(self.root, a)
        write_report(self.root, b)
        for file in ('report.md', 'summary.json', 'comparison.json'):
            self.assertEqual((a / file).read_bytes(), (b / file).read_bytes())
        with self.assertRaises(FileExistsError):
            write_report(self.root, a)
        with self.assertRaises(ValueError):
            write_report(self.root, self.root / 'attempts' / 'invalid')
        self.assertEqual(original, sha(self.result))


class OfflineCommands(unittest.TestCase):
    def test_demo_plan_report_exit_codes_and_replay(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            def run(*args, code=0):
                result = subprocess.run([sys.executable, '-B', '-m', 'benchmark', *args],
                                        cwd=Path(__file__).resolve().parents[1], capture_output=True)
                self.assertEqual(result.returncode, code, result.stderr)
            run('demo', '--output', root / 'dual')
            run('plan', 'tests/fixtures/dual-plan.json', '--output', root / 'dual-plan')
            self.assertEqual(sha(root / 'dual/plan.json'), sha(root / 'dual-plan/plan.json'))
            run('demo', '--legacy-linear', '--output', root / 'demo')
            run('demo', '--legacy-linear', '--output', root / 'demo', code=2)
            run('plan', 'tests/fixtures/pilot.json', '--output', root / 'empty')
            self.assertEqual(sha(root / 'demo/plan.json'), sha(root / 'empty/plan.json'))
            run('report', root / 'empty', '--output', root / 'incomplete', code=1)
            self.assertEqual(read_json(root / 'incomplete/summary.json')['valid_pairs'], 0)
            run('report', root / 'demo', '--output', root / 'replay')
            self.assertEqual(sha(root / 'demo/reports/scoring-v1/report.md'), sha(root / 'replay/report.md'))

    def test_incomplete_rubric_set_cannot_be_scored(self):
        from benchmark.plan import make_plan
        from benchmark.simulate import FIXTURE
        with TemporaryDirectory() as d:
            config = dict(read_json(FIXTURE)['config'], suite='core-15',
                          rubric_version='1.0', scoring_version='1.1')
            (Path(d) / 'plan.json').write_text(json.dumps(make_plan(config)))
            with self.assertRaisesRegex(ValueError, 'rubrics'):
                load_run(d)
