import copy
import json
import unittest
from unittest.mock import patch

from benchmark.plan import load_specs, make_plan, validate_plan


def config():
    return dict(protocol_version='1.0', schema_version='1.0', suite_version='1.0',
                rubric_version='1.0', scoring_version='1.0', experiment_id='example',
                comparison_type='version', suite='pilot-6', repetitions=3, seed=23, synthetic=True,
                subjects={'A': dict(tool='sample', version='1', agent='same'),
                          'B': dict(tool='sample', version='2', agent='same')},
                environment=dict(device='test', os='test', language='zh-CN',
                                 tool_start='cold', app_start='warm'))


class PlanTests(unittest.TestCase):
    def test_suites_and_prompt_coverage(self):
        specs = load_specs()
        self.assertEqual(len(specs['prompt_sha256']), 26)
        suites = {key: set(value) for key, value in specs['suites'].items()}
        self.assertLess(suites['pilot-6'], suites['core-15'])
        self.assertLess(suites['core-15'], suites['real-world-22'])
        self.assertFalse(suites['real-world-22'] & suites['external-4'])
        self.assertEqual(suites['real-world-22'] | suites['external-4'], set(specs['tasks']))
        for name, tasks in suites.items():
            self.assertEqual(len(tasks), int(name.split('-')[-1]))

    def test_seeded_interleaving_is_balanced_per_task_and_round(self):
        for suite in ('pilot-6', 'core-15'):
            cfg = dict(config(), suite=suite)
            plan = make_plan(cfg)
            validate_plan(json.loads(json.dumps(plan)))
            rows = plan['schedule']
            self.assertEqual(make_plan(cfg), plan)
            self.assertNotEqual(make_plan(dict(cfg, seed=42))['schedule'], rows)
            tasks = plan['specs']['suites'][suite]
            self.assertEqual(len(rows), 6 * len(tasks))
            self.assertEqual(len({r['attempt_id'] for r in rows}), len(rows))
            for x, y in zip(rows[::2], rows[1::2]):
                self.assertEqual(x['pair_id'], y['pair_id'])
                self.assertEqual({x['subject_id'], y['subject_id']}, {'A', 'B'})
            for key, values in [('task_id', tasks), ('repetition', (1, 2, 3))]:
                for value in values:
                    starts = [r['subject_id'] for r in rows[::2] if r[key] == value]
                    self.assertLessEqual(abs(starts.count('A') - starts.count('B')), 1)

    def test_frozen_data_and_order_are_verified(self):
        source = config()
        original = make_plan(source)
        source['subjects']['A']['version'] = 'changed'
        validate_plan(original)
        for path, value in [
            (('schedule', 0, 'repetition'), True),
            (('specs', 'scoring', 'tiers', 0, 1), 90),
            (('specs', 'tasks', 'T03', 'budget_ms'), 5000),
            (('subjects', 'B', 'agent'), 'other'),
            (('environment', 'device'), 'other'),
            (('plan_sha256',), ''),
        ]:
            altered = copy.deepcopy(original)
            target = altered
            for k in path[:-1]:
                target = target[k]
            target[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                validate_plan(altered)
        original['schedule'].reverse()
        with self.assertRaises(ValueError):
            validate_plan(original)

    def test_comparison_types_and_invalid_inputs(self):
        for key, value in [('repetitions', True), ('repetitions', 0), ('seed', False),
                           ('synthetic', 'false'), ('suite', 'unknown'), ('protocol_version', '2'),
                           ('environment', {}), ('subjects', []), ('comparison_type', 'tool')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                make_plan(dict(config(), **{key: value}))
        cfg = config()
        cfg['subjects']['B']['tool'] = 'competitor'
        with self.assertRaises(ValueError):
            make_plan(cfg)
        make_plan(dict(cfg, comparison_type='tool'))
        cfg['subjects']['B']['agent'] = 'other'
        with self.assertRaises(ValueError):
            make_plan(dict(cfg, comparison_type='tool'))
        make_plan(dict(cfg, comparison_type='product'))

    def test_scoring_version_pins_the_policy(self):
        old = make_plan(config())
        self.assertNotIn('success_floor', old['specs']['scoring'])
        validate_plan(old)
        new = make_plan(dict(config(), scoring_version='1.1'))
        self.assertEqual(new['schedule'], old['schedule'])
        self.assertNotEqual(new['plan_sha256'], old['plan_sha256'])
        new['specs']['scoring']['success_floor'] = 70
        with self.assertRaises(ValueError):
            validate_plan(new)
        with self.assertRaises(ValueError):
            make_plan(dict(config(), scoring_version='1.2'))

    def test_invalid_rubric_weight_and_external_flag(self):
        specs = load_specs('1.1')
        for field in ('weight', 'external', 'evidence'):
            bad = copy.deepcopy(specs)
            if field == 'weight':
                weights = bad['rubrics']['T05']['criteria']
                weights[next(iter(weights))] += 1
            elif field == 'evidence':
                bad['rubrics']['T03']['evidence'] = ['../invalid']
            else:
                bad['tasks']['T25']['external_effects'] = False
            with patch('benchmark.plan.json.loads', side_effect=[bad['tasks'], bad['rubrics']]):
                with self.assertRaises(ValueError):
                    load_specs('1.1')
