from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
import unittest

from benchmark.plan import validate_plan, weighting
from benchmark.report import render
from benchmark.results import load_run
from benchmark.scoring import compare
from benchmark.simulate import create_demo


class WeightTests(unittest.TestCase):
    def test_exact_weights_and_coverage(self):
        for suite, sizes in [('pilot-6', [1, 1, 3, 1]), ('core-15', [4, 4, 4, 3]),
                             ('real-world-22', [4, 4, 4, 5, 2, 3])]:
            policy = weighting(suite)
            groups = policy['dimensions'].values()
            self.assertEqual([len(g) for g in groups], sizes)
            weights = {k: Fraction(1, v) for k, v in policy['denominators'].items()}
            self.assertEqual(sum(weights.values()), 1)
            if suite == 'pilot-6':
                self.assertEqual(set(weights.values()), {Fraction(1, 6)})
            else:
                for g in groups:
                    self.assertEqual(sum(weights[t] for t in g), Fraction(1, len(sizes)))

    def test_fixed_suites_and_auxiliary_results(self):
        previous = {}
        expected = [('pilot-6', 18, 73.16665, 79.29630), ('core-15', 45, 70.56712, 80.01157),
                    ('real-world-22', 66, 71.89197, 70.77685)]
        for suite, n, expected_a, expected_b in expected:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                create_demo(root, suite)
                summary, _ = compare(*load_run(root))
            self.assertTrue(summary['complete'])
            self.assertFalse(summary['eligible'])
            self.assertEqual(summary['valid_pairs'], n)
            self.assertIn('主分', render(summary))
            self.assertIn('App 分项', render(summary))
            for side, target in zip('AB', (expected_a, expected_b)):
                subject = summary['subjects'][side]
                tasks = subject['tasks']
                self.assertAlmostEqual(subject['score'], target, delta=.00001)
                self.assertAlmostEqual(subject['task_equal']['score'], mean(t['score'] for t in tasks.values()))
                self.assertAlmostEqual(subject['score'], sum(
                    tasks[t]['score'] / d for t, d in summary['weighting']['denominators'].items()))
                self.assertAlmostEqual(subject['app']['contacts']['score'],
                                       (tasks['T09']['score'] + tasks['T19']['score']) / 2)
                for task, details in tasks.items():
                    key = side, task
                    self.assertEqual(previous.setdefault(key, details), details)
        a, b = summary['subjects']['A'], summary['subjects']['B']
        self.assertGreater(a['score'], b['score'])
        self.assertLess(a['task_equal']['score'], b['task_equal']['score'])

    def test_tampering_and_missing_pairs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = create_demo(root, 'core-15')
            for key in ('dimensions', 'denominators', 'method'):
                edited = deepcopy(plan)
                edited['specs']['scoring']['weighting'][key] = None
                with self.assertRaises(ValueError):
                    validate_plan(edited)
            for f in (root / 'evaluations').glob('T18-*-A.json'):
                f.unlink()
            summary, _ = compare(*load_run(root))
            self.assertFalse(summary['complete'])
            self.assertEqual(summary['valid_pairs'], 42)
            self.assertIn('缺样', render(summary))
            for side in summary['subjects'].values():
                self.assertIsNone(side['score'])
                self.assertIsNone(side['dimensions']['信息检索与定位'])
                self.assertIsNotNone(side['dimensions']['已有文本编辑'])

    def test_external_suite_not_in_demo(self):
        with TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                create_demo(Path(tmp), 'external-4')
            self.assertEqual(list(Path(tmp).iterdir()), [])
