from copy import deepcopy
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
import csv
import json
import unittest

from benchmark import diagnostics, dual
from benchmark.evidence import save
from benchmark.plan import CONFIG_KEYS, SUITES, load_specs, make_plan, validate_plan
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

    def phase(self, path, sid, order, *, task=False, managed=False, setup=None):
        """Build an owned connection with real archive digests and a serial event clock."""
        path.mkdir(parents=True, exist_ok=True)
        home, app = 'com.apple.springboard', 'example.app'
        session = 'control-' + sid
        device = dict(deviceID='phone', sessionGeneration='gen-' + sid)
        connect = dict(device='phone', hostPid=1, mode='standard', reused=False,
                       lifecycle=dict(ownership='created', disconnectOnFinish=True),
                       result=dict(device, controlAvailable=True))
        close = dict(id='close', result=dict(hostPid=1, reason='disconnect', requestID='close',
                     session=session, backend=device, cleanup=dict(shutdownAcknowledged=True,
                     connectionsClosed=True, releaseUncertain=False)))
        events = [dict(type='thread.started', thread_id=sid)]
        stamps = [0]
        calls, files, times = [], [], []

        def call(tool, reply, ref=None, bundle=home):
            raw = dict(reply, ok=True, session=session)
            dest = path/'evidence'/str(len(calls))
            dest.mkdir(parents=True, exist_ok=True)
            save(dest/'receipt.json', raw)
            if ref:
                metadata = dict(device, axStatus='available', sourceTruncated=False,
                                axApplicationBundleId=bundle, sourceBundleId=bundle)
                save(dest/'snapshot.json', dict(observation=ref, metadata=metadata, nodes=[{}]))
                (dest/'screenshot.png').write_bytes(b'\x89PNG\r\n\x1a\nfixture')
            artifacts = {f.stem: str(f) for f in dest.iterdir()}
            files.extend(dict(path=str(f.relative_to(path/'evidence')), sha256=sha(f)) for f in dest.iterdir())
            calls.append(dict(tool=tool, artifacts=artifacts, exit_code=0))
            if managed:
                return
            item = dict(id=str(len(calls)), server='iphone-use', tool=tool, status='completed',
                        type='mcp_tool_call', result=dict(raw, artifacts=artifacts),
                        arguments=dict(device='phone') if tool == 'connect' else dict(session=session))
            events.extend(dict(type='item.'+state, item=item) for state in ('started', 'completed'))
            start = len(calls)*0.5
            stamps.extend([start, start + (0.4 if tool == 'disconnect' else 0.3)])
            end = round(stamps[-1] * 1e6)
            times.append(dict(id=item['id'], start_us=end-(100000 if tool == 'disconnect' else 200000), end_us=end))

        call('connect', connect)
        call('observe', dict(result=dict(observation='o1')), 'o1', home if task else app)
        if not task:
            action = dict(ok=True, session=session, outcome='completed', result=dict(button='home',
                          buttonReleaseQueued=True, transportStatus='sent', sourceObservationID='o1',
                          afterObservationID='o2'))
            call('home', dict(action=action, observation=dict(ok=True, result=dict(observation='o2'))), 'o2')
            call('observe', dict(result=dict(observation='o3')), 'o3')
        call('disconnect', close)
        if setup and not managed:
            receipt = path/'evidence/apps/receipt.json'
            receipt.parent.mkdir(exist_ok=True)
            save(receipt, dict(ok=True, session=session, result=dict(offset=0, nextOffset=None,
                 apps=[dict(name=load_specs()['tasks'][setup]['app'], bundleId=app)])))
            files.append(dict(path='apps/receipt.json', sha256=sha(receipt)))
        final = ('done' if task else '环境状态：ready') + '\n交接状态：safe'
        if setup:
            final = f'初态证据：{setup} o1\n' + final
        events.append(dict(type='item.completed', item=dict(type='agent_message', text=final)))
        stamps.append(4)
        (path/'events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
        (path/'event-times.jsonl').write_text(''.join(json.dumps(dict(line=i, elapsed_s=t))+'\n'
                                                     for i, t in enumerate(stamps, 1)))
        (path/'final.txt').write_text(final)
        (path/'prompt.txt').write_text(sid)
        record = dict(session_id=sid, status='session_completed', continue_batch=True, workspace=str(path),
                      iphone_use_config_before=dict(saved_mode='standard'), iphone_use_config_changed=False,
                      started_at=f'2026-01-01T00:{order:02d}:00+00:00', ended_at=f'2026-01-01T00:{order:02d}:05+00:00',
                      prompt_sha256=sha(path/'prompt.txt'), evidence=files)
        if task:
            save(path/'telemetry.json', dict(session_id=sid, diagnostics=diagnostics.collect(events),
                 answer_ready_ms=4000, tool_timing=dict(scope='mcp_service', calls=times)))
            return dict(read_json(path/'session.json'), **record, case=path.name)
        record['agent_report'] = dict(handoff='safe', environment='ready')
        if setup:
            record['agent_report']['setup_frames'] = setup + ' o1'
        if managed:
            record['executor'] = dict(protocol='home-v2', device='phone', expected_apps=[app], released=True,
                                      session=session, calls=calls, cli_sha256='a'*64)
        return record

    def isolate(self, protocol='home-v1', *, legacy=False):
        root = self.root/'R1'
        keys = [task+'-fixture' for task in SUITES['pilot-6']]
        policy = dict(protocol=protocol, policy_sha256='c'*64)
        operators, prompts = {}, {}
        catalog, queried = load_specs()['tasks'], set()
        for i, key in enumerate([*keys, None]):
            name = f'environment/{i:02d}'
            env = self.phase(root/name, f'env{i}', 2*i, managed=protocol == 'home-v2',
                             setup=key[:3] if key and not legacy else None)
            if protocol == 'home-v2':
                trace = env['executor']
                labels = [catalog[k[:3]]['app'] for k in keys[max(0, i-1):i+1]]
                if not legacy:
                    trace['target_apps'] = dict.fromkeys(labels, 'example.app')
                if key and labels[-1] not in queried:
                    queried.add(labels[-1])
                    receipt = root/name/'evidence/apps/receipt.json'
                    receipt.parent.mkdir(exist_ok=True)
                    save(receipt, dict(ok=True, session=trace['session'], result=dict(offset=0, nextOffset=None,
                         apps=[dict(name=labels[-1], bundleId='example.app')])))
                    trace['calls'].insert(2, dict(tool='apps', artifacts=dict(receipt=str(receipt)), exit_code=0))
                    env['evidence'].append(dict(path='apps/receipt.json', sha256=sha(receipt)))
            operators[name] = env['prompt_sha256']
            save(root/name/'session.json', env)
            if key:
                row = self.phase(root/key, key[:3], 2*i+1, task=True)
                prompts[key] = row['prompt_sha256']
                boundary = dict(policy, status='complete', before=f'env{i}', after=f'env{i+1}')
                if not legacy:
                    boundary['device'] = 'phone'
                save(root/key/'session.json', dict(row, isolation=boundary))
        save(root/'batch.json', dict(tasks=keys, dry_run=False, prompt_sha256=prompts,
             isolation=dict(policy, device='phone', cli_sha256='a'*64, prompt_sha256=operators)))

    def test_isolation_keeps_environment_work_out_of_scores(self):
        legacy = self.root.parent/'legacy'
        before = replay(self.root, self.ref, legacy)
        self.assertNotIn('isolation', before['identity'])
        self.assertIn('连续执行', (legacy/'report.md').read_text())
        for protocol in ('home-v1', 'home-v2'):
            with self.subTest(protocol=protocol):
                self.isolate(protocol)
                isolated = self.root.parent/protocol
                after = replay(self.root, self.ref, isolated)
                self.assertEqual(after['identity']['isolation'], dict(protocol=protocol, policy_sha256='c'*64))
                self.assertIn(f'主屏隔离 · {protocol}', (isolated/'report.md').read_text())
                self.assertEqual(before['rounds'], after['rounds'])
                for field in ('score', 'tool_score', 'missing_tool'):
                    self.assertEqual(before['summary'][field], after['summary'][field])

    def test_complete_marker_cannot_replace_an_isolated_batch(self):
        root = self.root/'R1'
        for key in root.glob('T*/session.json'):
            save(key, dict(read_json(key), isolation=dict(protocol='home-v2', policy_sha256='c'*64,
                 before=key.parent.name+'-in', after=key.parent.name+'-out', status='complete')))
        with self.assertRaisesRegex(ValueError, 'isolation'):
            replay(self.root, self.ref, self.root.parent/'missing')

    def test_isolated_manifest_cannot_be_replayed_without_task_boundaries(self):
        self.isolate('home-v2')
        for path in (self.root/'R1').glob('T*/session.json'):
            record = read_json(path)
            del record['isolation']
            save(path, record)
        with self.assertRaisesRegex(ValueError, 'Missing task isolation'):
            replay(self.root, self.ref, self.root.parent/'missing')

    def test_legacy_continuous_round_with_manifest(self):
        save(self.root/'R1/batch.json', dict(tasks=list(SUITES['pilot-6']), dry_run=False))
        result = replay(self.root, self.ref, self.root.parent/'legacy')
        self.assertNotIn('isolation', result['identity'])
        self.assertTrue(result['complete'])

    def test_isolation_requires_live_evidence_in_original_order(self):
        self.isolate('home-v2')
        root = self.root/'R1'
        env = root/'environment/01/session.json'
        original = read_json(env)
        for change in (dict(started_at='2026-01-01T00:00:00+00:00'), dict(session_id='wrong'),
                       dict(executor=dict(original['executor'], released=False))):
            save(env, dict(original, **change))
            with self.subTest(change=list(change)), self.assertRaisesRegex(ValueError, 'isolation'):
                replay(self.root, self.ref, self.root.parent/'invalid')
        save(env, original)
        for relative in ('environment/01/session.json', 'environment/06/evidence/3/screenshot.png',
                         'T03-fixture/evidence/1/snapshot.json', 'environment/02/prompt.txt'):
            path = root/relative
            data = path.read_bytes()
            path.unlink()
            with self.subTest(relative=relative), self.assertRaisesRegex(ValueError, 'isolation'):
                replay(self.root, self.ref, self.root.parent/'invalid')
            path.write_bytes(data)

    def test_operator_cannot_offer_contacts_as_settings_evidence(self):
        self.isolate()
        i = SUITES['pilot-6'].index('T18')
        directory = self.root/'R1/environment'/f'{i:02d}'
        session = directory/'session.json'
        record = read_json(session)
        receipt = directory/'evidence/apps/receipt.json'
        original = read_json(receipt)
        for name, change in [('wrong app', dict(apps=[dict(name='Settings', bundleId='settings')])),
                             ('missing app', dict(apps=[])), ('partial', dict(offset=10))]:
            save(receipt, dict(original, result=dict(original['result'], **change)))
            record['evidence'][-1]['sha256'] = sha(receipt)
            save(session, record)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'isolation'):
                replay(self.root, self.ref, self.root.parent/'bad')

    def test_environment_requires_its_own_unique_final_event(self):
        folder = self.root/'R1/environment/00'
        for protocol in ('home-v1', 'home-v2'):
            self.isolate(protocol)
            events, times = folder/'events.jsonl', folder/'event-times.jsonl'
            original = events.read_text().splitlines()
            clock = times.read_text().splitlines()
            blocked = json.loads(original[-1])
            blocked['item']['text'] = '环境状态：setup_blocked\n交接状态：uncertain'
            extra = json.dumps(dict(line=len(clock)+1, elapsed_s=4))
            for case, messages, stamps in [
                ('empty', [], []),
                ('conflict', original[:-1]+[json.dumps(blocked)], clock),
                ('superseded', original+[json.dumps(blocked)], clock+[extra]),
                ('duplicate', original+[original[-1]], clock+[extra]),
                ('failed', original+[json.dumps(dict(type='turn.failed'))], clock+[extra]),
                ('error', original+[json.dumps(dict(type='error'))], clock+[extra]),
            ]:
                with self.subTest(protocol=protocol, case=case):
                    events.write_text(''.join(line+'\n' for line in messages))
                    times.write_text(''.join(line+'\n' for line in stamps))
                    with self.assertRaisesRegex(ValueError, 'isolation'):
                        replay(self.root, self.ref, self.root.parent/f'{protocol}-{case}')

    def test_replay_checks_delegation_in_the_original_single_session_stream(self):
        for protocol in ('continuous', 'home-v1', 'home-v2'):
            for role in (['T18-fixture'] if protocol == 'continuous' else ['T18-fixture', 'environment/00']):
                with self.subTest(protocol=protocol, role=role):
                    if protocol != 'continuous':
                        self.isolate(protocol)
                    folder = self.root/'R1'/role
                    events, times = folder/'events.jsonl', folder/'event-times.jsonl'
                    event = dict(type='item.completed', item=dict(type='collab_tool_call', id='child', tool='wait'))
                    with events.open('a') as stream:
                        stream.write(json.dumps(event)+'\n')
                    with times.open('a') as stream:
                        stream.write(json.dumps(dict(line=len(events.read_text().splitlines()), elapsed_s=4))+'\n')
                    session = folder/'session.json'
                    legacy = read_json(session)
                    legacy.pop('command', None)
                    save(session, legacy)
                    out = self.root.parent/f'{protocol}-{folder.name}'
                    self.assertTrue(replay(self.root, self.ref, out)['complete'])
                    command = ['codex', 'exec', '-c', 'agents.enabled=false', '-c', 'features.multi_agent=false',
                               '-c', 'features.multi_agent_v2=false']
                    save(session, dict(legacy, command=command))
                    with self.assertRaisesRegex(ValueError, 'collaboration'):
                        replay(self.root, self.ref, out.with_suffix('.invalid'))

    def test_new_environment_fields_require_original_event_and_setup_frames(self):
        self.isolate('home-v2')
        folder = self.root/'R1/environment/00'
        record = read_json(folder/'session.json')
        events = folder/'events.jsonl'
        lines = events.read_text().splitlines()
        message = json.loads(lines[-1])
        frames = record['agent_report']['setup_frames']
        for label, selection in [('setup_frames', frames), ('初態證據', frames), ('setup_frames', frames+' o9')]:
            body = f'{label}: {selection}\nenvironment: ready\nhandoff: safe'
            (folder/'final.txt').write_text(body)
            message['item']['text'] = body
            events.write_text('\n'.join(lines[:-1]+[json.dumps(message)])+'\n')
            if selection == frames:
                self.assertTrue(replay(self.root, self.ref, self.root.parent/label)['complete'])
            else:
                with self.assertRaisesRegex(ValueError, 'isolation'):
                    replay(self.root, self.ref, self.root.parent/'invalid')

    def test_replay_matches_marked_app_names_but_requires_unique_identity(self):
        folder = self.root/'R1/environment/00'
        session, receipt = folder/'session.json', folder/'evidence/apps/receipt.json'
        for protocol in ('home-v1', 'home-v2'):
            self.isolate(protocol)
            record, raw = read_json(session), read_json(receipt)
            apps = raw['result']['apps']
            apps[0]['name'] = '\u200eNotes'
            apps.append(dict(name=None, bundleId='helper'))
            save(receipt, raw)
            record['evidence'][-1]['sha256'] = sha(receipt)
            if protocol == 'home-v2':
                record['executor']['target_apps'] = {'\u200eNotes': 'example.app'}
            save(session, record)
            self.assertTrue(replay(self.root, self.ref, self.root.parent/protocol)['complete'])
            if protocol == 'home-v2':
                record['executor']['target_apps']['notes'] = 'example.app'
            else:
                apps.append(dict(name='Notes', bundleId='other.app'))
                save(receipt, raw)
                record['evidence'][-1]['sha256'] = sha(receipt)
            save(session, record)
            with self.subTest(protocol=protocol), self.assertRaisesRegex(ValueError, 'isolation'):
                replay(self.root, self.ref, self.root.parent/('invalid-'+protocol))

    def test_managed_app_receipts_bind_setup_even_before_mapping_was_recorded(self):
        folder = self.root/'R1/environment/00'
        session, receipt = folder/'session.json', folder/'evidence/apps/receipt.json'
        for legacy in (False, True):
            self.isolate('home-v2', legacy=legacy)
            record, raw = read_json(session), read_json(receipt)
            raw['result']['apps'][0]['bundleId'] = 'other.app'
            save(receipt, raw)
            record['evidence'][-1]['sha256'] = sha(receipt)
            save(session, record)
            with self.subTest(legacy=legacy), self.assertRaisesRegex(ValueError, 'isolation'):
                replay(self.root, self.ref, self.root.parent/f'invalid-{legacy}')

    def test_managed_expected_apps_requires_unique_bundle_list(self):
        session = self.root/'R1/environment/00/session.json'
        for legacy in (False, True):
            self.isolate('home-v2', legacy=legacy)
            record = read_json(session)
            for apps in ({'example.app': 'other.app'}, ['example.app', 'example.app']):
                record['executor']['expected_apps'] = apps
                save(session, record)
                with self.subTest(legacy=legacy, apps=apps), self.assertRaisesRegex(ValueError, 'isolation'):
                    replay(self.root, self.ref, self.root.parent/f'invalid-{legacy}-{len(apps)}')

    def test_managed_mapping_requires_a_query_before_reuse(self):
        self.isolate('home-v2')
        root = self.root/'R1/environment'
        first = root/'00/session.json'
        original = read_json(first)
        missing = deepcopy(original)
        del missing['executor']['calls'][2]
        save(first, missing)
        with self.assertRaisesRegex(ValueError, 'isolation'):
            replay(self.root, self.ref, self.root.parent/'missing')
        save(first, original)
        # T03 and T05 share Notes. A cache hit needs no second apps call.
        again = root/'01/session.json'
        record = read_json(again)
        self.assertNotIn('apps', [call['tool'] for call in record['executor']['calls']])
        self.assertTrue(replay(self.root, self.ref, self.root.parent/'valid')['complete'])
        record['executor']['target_apps']['notes'] = 'other.app'
        record['executor']['expected_apps'] = ['other.app']
        snapshot = again.parent/'evidence/1/snapshot.json'
        data = read_json(snapshot)
        data['metadata'].update(axApplicationBundleId='other.app', sourceBundleId='other.app')
        save(snapshot, data)
        next(a for a in record['evidence'] if a['path'] == '1/snapshot.json')['sha256'] = sha(snapshot)
        save(again, record)
        with self.assertRaisesRegex(ValueError, 'isolation'):
            replay(self.root, self.ref, self.root.parent/'invalid')

    def test_isolation_before_setup_frame_markers(self):
        self.isolate('home-v2', legacy=True)
        self.assertTrue(replay(self.root, self.ref, self.root.parent/'old-isolated')['complete'])

    def test_isolation_checks_original_setup_selection(self):
        self.isolate('home-v2')
        folder = self.root/'R1/environment/00'
        report = folder/'final.txt'
        report.write_text(report.read_text().replace('o1', 'o3'))
        events = folder/'events.jsonl'
        rows = events.read_text().splitlines()
        rows[-1] = rows[-1].replace('o1', 'o3')
        events.write_text('\n'.join(rows)+'\n')
        with self.assertRaisesRegex(ValueError, 'Setup evidence disagrees'):
            replay(self.root, self.ref, self.root.parent/'bad')
        path = folder/'session.json'
        record = read_json(path)
        record['agent_report']['setup_frames'] = 'T03 o3'
        save(path, record)
        with self.assertRaisesRegex(ValueError, 'unbound_setup_frames'):
            replay(self.root, self.ref, self.root.parent/'bad')

    def test_isolation_binds_frozen_manifest_and_device(self):
        self.isolate('home-v2')
        path = self.root/'R1/batch.json'
        batch = read_json(path)
        for change in (dict(device='other'), dict(cli_sha256='b'*64), dict(policy_sha256='f'*64)):
            save(path, dict(batch, isolation=dict(batch['isolation'], **change)))
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'isolation'):
                replay(self.root, self.ref, self.root.parent/'invalid')

    def test_isolation_rechecks_mcp_connection_and_release(self):
        self.isolate()
        path = self.root/'R1/T03-fixture/events.jsonl'
        data = path.read_text()
        for before, after in (('"tool": "connect"', '"tool": "observe"'), ('"reused": false', '"reused": true'),
                              ('"releaseUncertain": false', '"releaseUncertain": true')):
            self.assertIn(before, data)
            updated = data.replace(before, after)
            path.write_text(updated)
            # Match the clock and counters too, so the isolation checks must reject it.
            telemetry = path.with_name('telemetry.json')
            counts = diagnostics.collect(map(json.loads, updated.splitlines()))
            save(telemetry, dict(read_json(telemetry), diagnostics=counts))
            with self.subTest(before=before), self.assertRaisesRegex(ValueError, 'isolation'):
                replay(self.root, self.ref, self.root.parent/'invalid')

    def test_isolation_rejects_incomplete_or_mixed_sessions(self):
        self.isolate()
        path = self.root/'R1/T03-fixture/session.json'
        record = read_json(path)
        original = record.pop('isolation')
        save(path, record)
        with self.assertRaisesRegex(ValueError, 'isolation'):
            replay(self.root, self.ref, self.root.parent/'mixed')
        for changes in (None, dict(status='pending'), dict(protocol='other'), dict(protocol='home-v2'),
                        dict(policy_sha256='C'*64), dict(policy_sha256='d'*64),
                        dict(before=' '), dict(after=None), dict(before='env1'),
                        dict(before='env2'), dict(after='env3'), dict(before='env6'),
                        dict(before='T03'), dict(after='T19')):
            with self.subTest(changes=changes):
                save(path, dict(record, isolation=dict(original, **changes) if changes else None))
                with self.assertRaisesRegex(ValueError, 'isolation'):
                    replay(self.root, self.ref, self.root.parent/'invalid')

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
