from copy import deepcopy
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
import csv
import json
import unittest

from benchmark import diagnostics, dual
from benchmark.evidence import save
from benchmark.plan import CONFIG_KEYS, SUITES, make_plan, validate_plan
from benchmark.replay import replay
from benchmark.report import render
from benchmark.results import load_run, read_json, runtime_matches, sha
from benchmark.scoring import compare
from benchmark.simulate import create_demo


class DualTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.plan = create_demo(self.root, dual=True)

    def test_new_scoring_and_both_weightings(self):
        for suite in ('pilot-6', 'core-15', 'real-world-22'):
            with TemporaryDirectory() as tmp:
                plan = create_demo(Path(tmp), suite, dual=True)
                summary, rows = compare(*load_run(tmp))
            self.assertTrue(summary['complete'])
            self.assertIn('工具执行分', render(summary))
            self.assertFalse(summary['eligible'])
            for row in rows:
                if not row['success']:
                    self.assertEqual((row['score'], row['tool_score']), (0, 0))
                else:
                    t = row['timing_ms']['answer_ready']
                    ref = plan['reference']['tasks'][row['task_id']]
                    self.assertAlmostEqual(row['score'], 60 + 40 * 2**(-t/ref['answer_ms']))
                    self.assertAlmostEqual(row['tool_score'], 60 + 40 * 2**(-row['tool_us']/ref['tool_us']))
            for side in summary['subjects'].values():
                for key in ('score', 'tool_score'):
                    weights = summary['weighting']['denominators']
                    self.assertAlmostEqual(side[key], sum(side['tasks'][t][key]/n for t, n in weights.items()))
                    self.assertAlmostEqual(side['task_equal'][key], mean(t[key] for t in side['tasks'].values()))
                    self.assertIn(key, side['app']['contacts'])
        self.assertEqual(dual.exponential(True, 200, 100), 70)
        self.assertEqual(dual.exponential(False, None, 100), 0)

    def test_reference_drift(self):
        for value in [True, 0, -100, 1.5, 42000]:
            plan = deepcopy(self.plan)
            plan['reference']['tasks']['T03']['answer_ms'] = value
            with self.assertRaises(ValueError):
                validate_plan(plan)
        with self.assertRaises(ValueError):
            dual.check_reference(self.plan['reference'], SUITES['core-15'])

    def replace(self, **changes):
        result = self.root / 'attempts/T03-R01-A/result.json'
        review = self.root / 'evaluations/T03-R01-A.json'
        save(result, dict(read_json(result), **changes))
        save(review, dict(read_json(review), result_sha256=sha(result)))

    def test_unbounded_trace_does_not_hide_missing_delivery(self):
        times = read_json(self.root / 'attempts/T03-R01-A/result.json')['timing_ms']
        times.update(answer_ready=None, session_end=None)
        self.replace(timing_ms=times)
        summary, _ = compare(*load_run(self.root))
        self.assertEqual(summary['excluded']['T03-R01'], ['missing_delivery'])
        self.assertIsNone(summary['subjects']['A']['score'])

    def test_reference_cannot_exceed_wall_time(self):
        ref = self.plan['reference']
        ref['tasks']['T03'].update(answer_ms=1, tool_us=1501)
        with self.assertRaisesRegex(ValueError, 'exceeds'):
            dual.check_reference(ref, SUITES['pilot-6'])

    def test_empty_evidence_cannot_prove_success_even_with_matching_hash(self):
        path = self.root / 'attempts/T03-R01-A'
        manifest = read_json(path / 'result.json')['evidence']
        file = path / 'evidence' / next(iter(manifest))
        file.write_bytes(b'')
        manifest[file.name] = sha(file)
        self.replace(evidence=manifest)
        with self.assertRaisesRegex(ValueError, 'evidence'):
            load_run(self.root)

    def test_runtime_checks_are_portable_and_check_planned_builds(self):
        subject = dict(tool='other', version='v2')
        self.assertTrue(runtime_matches(subject, dict(version='v2')))
        self.assertFalse(runtime_matches(subject, dict(tool='other', version='v1')))
        self.assertFalse(runtime_matches(subject, dict(tool='wrong', version='v2')))
        subject.update(cli_version='development', cli_sha256='a'*64,
                       plugin_version='v2', plugin_sha256='b'*64)
        runtime = dict(cli_version='development', cli_sha256='a'*64, plugin=dict(version='v2', sha256='b'*64))
        self.assertTrue(runtime_matches(subject, runtime))
        for override in ({'cli_sha256': 'c'*64}, {'plugin': None},
                         {'plugin': dict(version='v2', sha256='c'*64)}):
            self.assertFalse(runtime_matches(subject, dict(runtime, **override)))

    def test_version_drift_blocks_ranking_without_dropping_attempts(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo = create_demo(root, 'core-15', dual=True)
            config = {k: demo[k] for k in CONFIG_KEYS | {'reference'}}
            plan = make_plan(dict(config, synthetic=False))
            save(root / 'plan.json', plan)
            for item in plan['schedule']:
                aid = item['attempt_id']
                result = root / 'attempts' / aid / 'result.json'
                judge = root / 'evaluations' / (aid + '.json')
                version = plan['subjects'][item['subject_id']]['version']
                save(result, dict(read_json(result), synthetic=False, plan_sha256=plan['plan_sha256'],
                                  runtime_identity=dict(version=version)))
                save(judge, dict(read_json(judge), judge='program', result_sha256=sha(result)))
            good, before = compare(*load_run(root))
            self.assertTrue(good['eligible'])
            for identity in (None, dict(version='wrong')):
                save(result, dict(read_json(result), runtime_identity=identity))
                save(judge, dict(read_json(judge), result_sha256=sha(result)))
                summary, after = compare(*load_run(root))
                self.assertFalse(summary['eligible'])
                self.assertFalse(summary['complete'])
                self.assertEqual(len(after), len(before))
                self.assertEqual(summary['subjects'], good['subjects'])
                self.assertIn('运行版本缺失或与计划不符', render(summary))
                self.assertIn(aid, render(summary))

    def test_missing_clock_never_improves_score(self):
        self.replace(tool_timing=None)
        summary, _ = compare(*load_run(self.root))
        self.assertFalse(summary['complete'])
        self.assertIn('T03-R01-A', render(summary))
        a = summary['subjects']['A']
        self.assertIsNone(a['tool_score'])
        self.assertIsNone(a['tasks']['T03']['tool_score'])
        self.assertIsNotNone(a['score'])
        self.assertIsNotNone(summary['subjects']['B']['tool_score'])

    def test_wrong_scope_and_invalid_diagnostics(self):
        self.replace(tool_timing=dict(scope='host_core', calls=[dict(id='1', start_us=0, end_us=1)]))
        with self.assertRaises(ValueError):
            load_run(self.root)
        for val in (True, -1, 1):
            counts = dict.fromkeys(diagnostics.KEYS, 0)
            counts['unstable'] = val
            self.replace(tool_timing=None, diagnostics=counts)
            with self.assertRaises(ValueError):
                load_run(self.root)

    def test_tool_sequence_coverage_and_first_tool_boundary(self):
        record = read_json(self.root / 'attempts/T03-R01-A/result.json')
        for case in ('early', 'partial'):
            trace = deepcopy(record['tool_timing'])
            if case == 'early':
                trace['calls'][0]['start_us'] = 0
            else:
                trace['calls'].pop()
            self.replace(tool_timing=trace)
            with self.assertRaises(ValueError):
                load_run(self.root)

    def test_ungraded_pair_suppresses_both_headlines(self):
        (self.root / 'evaluations/T03-R01-A.json').unlink()
        s, _ = compare(*load_run(self.root))
        for side in s['subjects'].values():
            self.assertIsNone(side['score'])
            self.assertIsNone(side['tool_score'])


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'records'
        self.root.mkdir()
        reports = self.root / 'reports'
        reports.mkdir()
        tasks = SUITES['pilot-6']
        self.ref = self.root / 'reference.json'
        save(self.ref, dict(scope='mcp_service', id='test', tasks={
            t: dict(answer_ms=4000, tool_us=500000) for t in tasks}))
        with (reports / 'results.csv').open('w') as f:
            w = csv.writer(f)
            w.writerow(['round', 'task', 'verified_success', 'answer_s'])
            for t in tasks:
                w.writerow([1, t, int(t != 'T03'), 4])
                self.attempt(t)

    def attempt(self, task):
        path = self.root / 'R1' / (task+'-fixture')
        path.mkdir(parents=True)
        (path/'prompt.txt').write_text(task)
        save(path/'session.json', dict(session_id=task, status='session_completed', continue_batch=True,
             model_requested='test', effort_requested='test', prompt_sha256=sha(path/'prompt.txt'),
             agent_report=dict(cli_version='test', plugin_version='test', cli_sha256='a'*64,
                               mode='standard', handoff='safe')))
        item = dict(id='a', tool='observe', server='iphone-use', type='mcp_tool_call')
        events = [{'type':'thread.started','thread_id':task}, {'type':'item.started','item':item},
                  {'type':'item.completed','item':dict(item, result={'content':[]})},
                  {'type':'item.completed','item':dict(type='agent_message',text='done')}]
        (path/'final.txt').write_text('done')
        (path/'events.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in events))
        (path/'event-times.jsonl').write_text(''.join(json.dumps(dict(line=i, elapsed_s=i))+'\n'
                                                     for i in range(1,5)))
        save(path/'telemetry.json', dict(session_id=task, diagnostics=diagnostics.collect(events), answer_ready_ms=4000,
             tool_timing=dict(scope='mcp_service', calls=[dict(id='a', start_us=2500000, end_us=3000000)])))

    def test_single_arm_and_review_binding(self):
        s = replay(self.root, self.ref, self.root.parent/'out')
        self.assertEqual(s['rounds'][0]['successes'], 5)
        self.assertEqual(s['rounds'][0]['outside_service_s'], 3)
        self.assertEqual(s['rounds'][0]['rejected_outer_s'], 0)
        self.assertEqual(s['summary']['tool_score'], 400/6)
        self.assertEqual(s['summary']['score'], 400/6)
        self.assertFalse(s['eligible'])
        self.assertIsNone(s['sd']['score'])
        (self.root/'R1/T03-fixture/final.txt').write_text('different')
        with self.assertRaises(ValueError):
            replay(self.root, self.ref, self.root.parent/'bad')

    def test_replay_uses_measured_code_even_with_same_plugin_label(self):
        for path in (self.root/'R1').glob('*/session.json'):
            session = read_json(path)
            session['runtime_identity'] = dict(cli_version='development', cli_sha256='a'*64,
                                               plugin=dict(version='0.4.11', sha256='b'*64))
            save(path, session)
        measured = replay(self.root, self.ref, self.root.parent/'measured')['identity']
        self.assertEqual(measured['cli'], 'development')
        self.assertEqual(measured['plugin_sha256'], 'b'*64)
        for value in ('c'*64, None):
            session['runtime_identity']['plugin']['sha256'] = value
            save(path, session)
            with self.assertRaisesRegex(ValueError, 'mixed benchmark subjects'):
                replay(self.root, self.ref, self.root.parent/'mixed')

    def test_recompute_breakdown_from_events_without_filling_missing_service_time(self):
        path = self.root / 'R1/T03-fixture/telemetry.json'
        data = read_json(path)
        data['mcp_breakdown'] = dict(outside_service_us=1, rejected_outer_us=999)
        save(path, data)
        s = replay(self.root, self.ref, self.root.parent/'measured-times')
        self.assertEqual(s['rounds'][0]['outside_service_s'], 3)
        self.assertEqual(s['rounds'][0]['rejected_outer_s'], 0)
        save(path, dict(data, tool_timing=None))
        incomplete = replay(self.root, self.ref, self.root.parent/'missing-times')
        self.assertIsNone(incomplete['rounds'][0]['outside_service_s'])
        self.assertIsNone(incomplete['rounds'][0]['tool_s'])
        self.assertEqual(incomplete['rounds'][0]['rejected_outer_s'], 0)

    def test_stored_measurements_must_match_session_call_and_time_window(self):
        path = self.root / 'R1/T03-fixture/telemetry.json'
        original = read_json(path)
        for changes in (dict(session_id='T05'), dict(id='other'), dict(start_us=0, end_us=500000),
                        dict(start_us=1900000), dict(end_us=2900000)):
            data = deepcopy(original)
            if 'session_id' in changes:
                data.update(changes)
            else:
                data['tool_timing']['calls'][0].update(changes)
            save(path, data)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replay(self.root, self.ref, self.root.parent / 'bad')

    def test_wrong_thread_and_malformed_build_identity(self):
        path = self.root / 'R1/T03-fixture/session.json'
        original = read_json(path)
        for changes in (dict(mode='other'), dict(cli_sha256='not-a-hash')):
            save(path, dict(original, agent_report=dict(original['agent_report'], **changes)))
            with self.assertRaises(ValueError):
                replay(self.root, self.ref, self.root.parent / 'bad')
        save(path, original)
        events = path.with_name('events.jsonl')
        events.write_text(events.read_text().replace('T03', 'wrong-thread'))
        with self.assertRaises(ValueError):
            replay(self.root, self.ref, self.root.parent / 'bad')

    def test_unreviewed_round(self):
        (self.root/'R2').mkdir()
        with self.assertRaises(ValueError):
            replay(self.root, self.ref, self.root.parent/'bad')

    def test_duplicate_and_missing_review(self):
        path = self.root/'reports/results.csv'
        rows = path.read_text().splitlines()
        for data in (rows[:-1], rows+[rows[1]]):
            path.write_text('\n'.join(data)+'\n')
            with self.assertRaises(ValueError):
                replay(self.root, self.ref, self.root.parent/'bad')
