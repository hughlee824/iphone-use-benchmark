"""Run the real batch scheduler; replace only the external CLI and phone evidence."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import json
import os
import sys
import tempfile
import signal
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from benchmark import simple
from benchmark.evidence import save


class IsolationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root/'batch'
        self.policy = self.root/'scope'
        self.policy.write_text('PRIVATE TEST SCOPE')
        self.order = []
        self.changes = {}
        self.markers = {}
        self.devices = {}
        self.selections = []
        self.setup = {}
        self.discoveries = []

    def discover(self, expected=None, *, wired=False):
        phones = self.discoveries.pop(0) if self.discoveries else ['phone']
        return simple.managed.select_device(dict(result=dict(devices=[
            dict(id=phone, connection={'transport':'wired'}) for phone in phones
        ])), expected, wired=wired)

    def baseline(self, directory, record, case, expected):
        if case in self.setup:
            raise ValueError('missing initial evidence')
        return [([case], b'image')]

    def session(self, args, directory, prompt, lock, *, boundary=None, target=None, initial=None,
                environment=False, manager=None):
        self.assertEqual(environment, boundary is None)
        key = directory.name.split('-')[0]
        self.order.append(key)
        self.selections.append((key, target, initial))
        self.assertEqual(manager.device if manager else target, 'phone')
        self.assertIn('environment.json' if manager else 'target.json', prompt)
        self.assertEqual(prompt, (directory/'prompt.txt').read_text())
        batch = json.loads((self.out/'batch.json').read_text())
        self.assertEqual(len(list(self.out.rglob('prompt.txt'))), 2 * len(batch['tasks']) + 1)
        record = dict(session_id=key, continue_batch=True, elapsed_s=3 if boundary else 100,
                      status='session_completed', iphone_use_config_changed=False, runtime_identity=dict(plugin=None, cli_version=None, cli_sha256=None))
        if boundary:
            record['isolation'] = boundary
            self.assertNotIn('PRIVATE TEST SCOPE', prompt)
            self.assertNotIn('前台可能是上一题', prompt)
            self.assertIn('主屏幕独立开始', prompt)
        else:
            if manager:
                record['executor'] = manager.trace
            self.assertIn('PRIVATE TEST SCOPE', prompt)
            marker = self.markers.get(key, '环境状态：ready')
            (directory/'final.txt').write_text(marker+'\n交接状态：safe')
        record.update(self.changes.get(key, {}))
        save(directory/'session.json', record)
        record['agent_report'] = simple.agent_report(directory/'final.txt', environment=environment)
        return record

    def invoke(self, *flags):
        argv = ['simple.py', '--output', str(self.out), '--isolation-prompt', str(self.policy)]
        if '--cases' not in flags and '--suite' not in flags:
            argv.extend(['--cases', 'T19', 'T01'])
        argv.extend(flags)

        def check(directory, result, *, first):
            self.assertEqual(first, directory.name.startswith('T'))
            return self.devices.get(directory.name.split('-')[0], 'phone'), ['test-app']
        with patch.object(sys, 'argv', argv), patch.object(simple, 'run_case', self.session), \
             patch.object(simple, 'live_lock', simple.nullcontext), redirect_stdout(StringIO()), \
             patch.object(simple, 'discover', self.discover), \
             patch.object(simple.isolation, 'setup_evidence', self.baseline), \
             patch.object(simple.subprocess, 'run') as child, patch.object(simple.isolation, 'check_home', check):
            child.return_value.stdout = 'test'
            code = simple.main()
            if '--dry-run' in flags:
                child.assert_not_called()
            return code

    def summary(self):
        return json.loads((self.out/'summary.json').read_text())

    def test_separate_sessions_share_one_boundary_and_never_add_reset_time(self):
        self.markers['00'] = '环境状态：ready  '
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.order, ['00', 'T19', '01', 'T01', '02'])
        data = self.summary()
        self.assertEqual(data['sessions_recorded'], 2)
        self.assertEqual([r['elapsed_s'] for r in data['results']], [3, 3])
        self.assertEqual([r['elapsed_s'] for r in data['environment']], [100]*3)
        for i, r in enumerate(data['results']):
            iso = r['isolation']
            self.assertEqual((iso['before'], iso['after'], iso['status']), (f'0{i}', f'0{i+1}', 'complete'))
            self.assertTrue(r['continue_batch'])
            self.assertEqual(r, json.loads((self.out/r['case']/'session.json').read_text()))

    def test_dry_run_freezes_operator_and_task_separately(self):
        self.assertEqual(self.invoke('--dry-run'), 0)
        self.assertEqual(self.order, [])
        b = json.loads((self.out/'batch.json').read_text())
        self.assertEqual(len(b['prompt_sha256']), 2)
        for key, digest in b['isolation']['prompt_sha256'].items():
            prompt = (self.out/key/'prompt.txt').read_text()
            self.assertEqual(simple.digest(prompt), digest)
            self.assertEqual('上题复原' in prompt, key != 'environment/00')
            self.assertEqual('下题准备' in prompt, key != 'environment/02')
        self.assertNotIn('PRIVATE TEST SCOPE', json.dumps(b))

    def test_last_reset_does_not_prepare_other_tasks_named_in_scope(self):
        self.policy.write_text('允许 T19、T01、T18。T18 只查看蓝牙状态。')
        for protocol, flags in [('v1', []), ('v2', ['--environment-device', 'phone'])]:
            self.out = self.root/protocol
            self.assertEqual(self.invoke('--dry-run', '--cases', 'T19', 'T01', *flags), 0)
            phases = [(self.out/f'environment/{i:02d}/prompt.txt').read_text() for i in range(3)]
            for prompt in phases[:2]:
                self.assertIn('setup_blocked', prompt)
                self.assertNotIn('本批没有下一题', prompt)
            last = phases[-1]
            for term in ('T18 只查看蓝牙状态', '上题复原 T01', '本批没有下一题',
                         'reset_blocked', 'uncertain', 'environment: ready', 'handoff: safe'):
                self.assertIn(term, last)
            for term in ('setup_blocked', 'setup_frames:', '下题准备'):
                self.assertNotIn(term, last)

    def test_standard_unconfirmed_input_guidance_is_shared_by_environment_phases_only(self):
        for protocol, flags in [('v1', []), ('v2', ['--environment-device', 'phone'])]:
            self.out = self.root/protocol
            self.assertEqual(self.invoke('--dry-run', *flags), 0)
            for i in range(3):
                prompt = (self.out/f'environment/{i:02d}/prompt.txt').read_text()
                for cue in ('outcome=unknown', 'native_input_unacknowledged', 'transportStatus=sent',
                            '随附截图和 AX', '只读 observe', '确认预期变化已完成', '绝不重放',
                            'not_dispatched 表示未派发', '审批拒绝后停止', '不能报告 ready'):
                    self.assertIn(cue, prompt)
                self.assertNotIn('或失败即停', prompt)
            for file in self.out.glob('T*/prompt.txt'):
                self.assertNotIn('native_input_unacknowledged', file.read_text())

    def test_command_disables_model_and_feature_delegation_for_the_current_process(self):
        self.assertEqual(self.invoke('--dry-run', '--environment-device', 'phone',
                                     '--profile', 'fixture', '--approve-for-me'), 0)
        commands = list(self.out.rglob('command.example.json'))
        self.assertEqual(len(commands), 5)
        for file in commands:
            args = json.loads(file.read_text())
            overrides = [args[i+1] for i, arg in enumerate(args) if arg == '-c']
            self.assertIn('agents.enabled=false', overrides)
            self.assertIn('features.multi_agent=false', overrides)
            self.assertIn('features.multi_agent_v2=false', overrides)
            self.assertEqual(args[args.index('--profile')+1], 'fixture')
            self.assertIn('--approve-for-me', args)

    def environment_run(self, items, *, managed=True):
        self.out.mkdir()
        work = self.out/'work'
        work.mkdir()
        args = SimpleNamespace(codex='fixture', model='test', effort='low', profile=None, approve_for_me=False)
        manager = Mock(cli=self.root/'cli', trace={'cli_version':'development'})
        (self.out/'final.txt').write_text('environment: ready\nhandoff: safe')
        events = [dict(type='thread.started', thread_id='thread'), dict(type='turn.started'),
                  *items, dict(type='turn.completed')]
        with patch.object(simple.tempfile, 'mkdtemp', return_value=str(work)), \
             patch.object(simple.subprocess, 'Popen') as popen:
            child = popen.return_value.__enter__.return_value
            child.pid = 1
            child.stdout = [(json.dumps(e)+'\n').encode() for e in events]
            child.wait.return_value = 0
            record = simple.run_case(args, self.out, 'test', 0,
                                     manager=manager if managed else None, environment=True)
        if managed:
            manager.release.assert_called_once_with()
        return record, manager

    def test_child_wait_blocks_home_even_when_parent_reports_ready(self):
        for phase, key in [('completed', 'wait'), ('started', 'answer'), ('updated', 'answer')]:
            with self.subTest(phase=phase):
                self.out = self.root/phase
                record, manager = self.environment_run([
                    dict(type='item.'+phase, item=dict(id=key, type='collab_tool_call', tool='wait')),
                    dict(type='item.completed', item=dict(id='answer', type='agent_message',
                                                          text='environment: ready\nhandoff: safe'))])
                self.assertIn('collaboration', record['transport_error'])
                self.assertFalse(record['continue_batch'])
                self.assertFalse((self.out/'telemetry.json').exists())
                manager.finish.assert_not_called()

    def test_environment_final_must_match_event_before_home_or_handoff(self):
        ready = 'environment: ready\nhandoff: safe'
        blocked = 'environment: reset_blocked\nhandoff: uncertain'
        for managed in (True, False):
            for case, messages in [('missing', []), ('conflict', [blocked]), ('duplicate', [ready, ready]),
                                   ('superseded', [ready, blocked]), ('valid', ['progress', ready])]:
                with self.subTest(managed=managed, case=case):
                    self.out = self.root/f'{managed}-{case}'
                    record, manager = self.environment_run([
                        dict(type='item.completed', item=dict(id=str(i), type='agent_message', text=msg))
                        for i, msg in enumerate(messages)], managed=managed)
                    self.assertEqual(record['continue_batch'], case == 'valid')
                    self.assertEqual(manager.finish.call_count, int(managed and case == 'valid'))
                    if case != 'valid':
                        self.assertTrue(record['workspace_retained'])

    def test_only_the_scored_agent_must_keep_the_draft(self):
        for protocol, flags in [('v1', []), ('v2', ['--environment-device', 'phone'])]:
            self.out = self.root/protocol
            self.assertEqual(self.invoke('--dry-run', '--cases', 'T19', 'T06', 'T07', *flags), 0)
            phases = [(self.out/f'environment/{i:02d}/prompt.txt').read_text() for i in range(4)]
            for i, case in enumerate(('T19', 'T06', 'T07')):
                spec = simple.isolation.load_specs()['tasks'][case]
                task = next(self.out.glob(case+'-*/prompt.txt')).read_text()
                self.assertIn(spec['constraints'], task)
                self.assertNotIn(spec['reset'], task)
                self.assertIn(spec['setup'], phases[i])
                self.assertIn('setup_frames: '+case+' oN', phases[i])
                self.assertIn(spec['reset'], phases[i+1])
                self.assertIn('initial_state/', phases[i+1])
                for prompt in phases:
                    self.assertNotIn(spec['constraints'], prompt)
                    self.assertNotIn('## 成功条件', prompt)
                    self.assertNotIn('若已有旧测试草稿', prompt)
                    self.assertIn('审批拒绝后停止', prompt)
                    self.assertTrue(prompt.endswith('environment: ready\nhandoff: safe\n'))
            self.assertNotIn('setup_frames', phases[-1])
            self.assertNotIn('上题复原', phases[0])
            self.assertIn('用例丙31', phases[1])
            self.assertIn('TestGroup', phases[-1])

    def test_operator_uses_frozen_test_data_without_scored_instructions(self):
        task = '# T09 联系人\n新建名“测试乙”，电话“+1 202 555 0100”。\n## 成功条件\n“仅用于评分”'
        phases = simple.isolation.prepare('fixture', {'T09-case': task}, self.out,
                                          simple.isolation.load_specs()['tasks'])
        for prompt in phases.values():
            self.assertIn('测试乙', prompt)
            self.assertIn('+1 202 555 0100', prompt)
            self.assertNotIn('仅用于评分', prompt)
            self.assertNotIn('新建名', prompt)

    def test_setup_preserves_read_only_selection_without_asking_for_the_answer(self):
        self.assertEqual(self.invoke('--dry-run', '--cases', 'T14', 'T15', 'T20'), 0)
        prompts = [(self.out/f'environment/{i:02d}/prompt.txt').read_text() for i in range(3)]
        self.assertIn('duolingo', prompts[0])
        self.assertIn('第一篇至少含两张静态图片', prompts[0])
        self.assertIn('苹果派做法', prompts[1])
        self.assertIn('清晰食材或做法文字', prompts[1])
        self.assertIn('空气炸锅苹果派', prompts[2])
        self.assertIn('第二个查询结果中的第一篇', prompts[2])
        for prompt in prompts:
            self.assertNotIn('报告作者', prompt)

    def test_environment_field_aliases_do_not_change_scored_handoff(self):
        final = self.root/'final.txt'
        for frames, state, handoff in [('setup_frames', 'environment', 'handoff'),
                                       ('初态证据', '环境状态', '交接状态'),
                                       ('初態證據', '環境狀態', '交接狀態'),
                                       ('初態證據', '环境状态', '交接状态')]:
            final.write_text(f'已核对\n**{frames}**：T12 o2 o4\n{state}: ready\n{handoff}: safe\n')
            self.assertEqual(simple.agent_report(final, environment=True),
                             dict(setup_frames='T12 o2 o4', environment='ready', handoff='safe'))
            if handoff != '交接状态':
                self.assertNotEqual(simple.agent_report(final).get('handoff'), 'safe')

    def test_environment_fields_still_reject_ambiguous_or_incomplete_handoffs(self):
        final = self.root/'final.txt'
        ok = 'environment: ready\nhandoff: safe'
        for body in ('交接狀態：uncertain\n'+ok, '环境状态：reset_blocked\n'+ok, ok+'\n附注',
                     '-  handoff: uncertain\n'+ok, '1.  環境狀態：setup_blocked\n'+ok,
                     'environment: ready\n附注\nhandoff: safe', 'handoff: safe\nenvironment: ready',
                     '可能 environment: ready\nhandoff: safe', 'environment: ready\nhandoff: unsafe'):
            final.write_text(body)
            report = simple.agent_report(final, environment=True)
            self.assertNotEqual((report.get('environment'), report.get('handoff')), ('ready', 'safe'), body)
        final.write_text('初態證據：T12 o1\nsetup_frames: T12 o2\n'+ok)
        record = dict(agent_report=simple.agent_report(final, environment=True))
        with self.assertRaisesRegex(ValueError, 'invalid_setup_frames'):
            simple.isolation.setup_evidence(self.root, record, 'T12', 'notes')

    def test_mcp_connection_rule_is_frozen_for_scored_tasks_only(self):
        tool = self.root/'tool'
        tool.write_text('CUSTOM TOOL')
        self.assertEqual(self.invoke('--dry-run', '--tool-prompt', str(tool)), 0)
        batch = json.loads((self.out/'batch.json').read_text())
        rule = '首个 iphone-use MCP 调用必须是 connect'
        for key, digest in batch['prompt_sha256'].items():
            prompt = (self.out/key/'prompt.txt').read_text()
            self.assertEqual(simple.digest(prompt), digest)
            self.assertTrue(prompt.startswith('CUSTOM TOOL'))
            self.assertIn(rule, prompt)
            self.assertIn('禁止用 CLI 建连', prompt)
            self.assertIn('通过 MCP 独立 observe', prompt)
            self.assertIn('不释放它', prompt)
        for key in batch['isolation']['prompt_sha256']:
            self.assertNotIn(rule, (self.out/key/'prompt.txt').read_text())

    def test_managed_core_runs_one_batch_with_separate_environment_time(self):
        cases = simple.plan.SUITES['core-15']
        with patch.dict(os.environ, IPHONE_USE_CLI=sys.executable):
            self.assertEqual(self.invoke('--suite', 'core-15', '--environment-device', 'phone'), 0)
        expected = ['00']
        for i, case in enumerate(cases, 1):
            expected.extend([case, f'{i:02d}'])
        self.assertEqual(self.order, expected)
        data = self.summary()
        self.assertEqual([r['elapsed_s'] for r in data['results']], [3] * 15)
        self.assertEqual([r['elapsed_s'] for r in data['environment']], [100] * 16)
        policy = json.loads((self.out/'batch.json').read_text())['isolation']['policy_sha256']
        for i, result in enumerate(data['results']):
            boundary = result['isolation']
            self.assertEqual(boundary['policy_sha256'], policy)
            self.assertEqual((boundary['before'], boundary['after'], boundary['status']),
                             (f'{i:02d}', f'{i+1:02d}', 'complete'))

    def test_only_managed_wechat_drafts_delegate_account_check(self):
        flags = ('--dry-run', '--suite', 'core-15')
        self.assertEqual(self.invoke(*flags), 0)
        original = self.out
        self.out = self.root/'managed'
        self.assertEqual(self.invoke(*flags, '--environment-device', 'phone'), 0)
        specs = simple.isolation.load_specs()['tasks']
        for i, case in enumerate(simple.plan.SUITES['core-15']):
            key = simple.TASKS[case]
            before, after = [(d/key/'prompt.txt').read_text() for d in (original, self.out)]
            self.assertIn('重新核对账号、对象及初态', before)
            if case not in {'T06', 'T08'}:
                self.assertEqual(after, before, case)
                continue
            setup = (self.out/f'environment/{i:02d}/prompt.txt').read_text()
            reset = (self.out/f'environment/{i+1:02d}/prompt.txt').read_text()
            self.assertIn(specs[case]['setup'], setup)
            self.assertIn('setup_frames: '+case+' oN', setup)
            self.assertIn(specs[case]['reset'], reset)
            self.assertNotIn('重新核对账号、对象及初态', after)
            self.assertNotIn(specs[case]['setup'], after)
            self.assertNotIn('PRIVATE TEST SCOPE', after)
            for rule in ('环境准备阶段负责核对', '核对当前已登录', '目标为“测试群”', '输入框为空',
                         '切号迹象', '身份不明', '已有草稿', '不能按题面覆盖旧数据',
                         specs[case]['constraints'], '审批拒绝时停止', '绝不重发'):
                self.assertIn(rule, after)
            self.assertEqual(before.split('## 任务')[-1], after.split('## 任务')[-1])

    def test_managed_account_policy_follows_selected_cases_not_order(self):
        def freeze(name, *cases):
            self.out = self.root/name
            self.assertEqual(self.invoke('--dry-run', '--environment-device', 'phone', '--cases', *cases), 0)
            batch = json.loads((self.out/'batch.json').read_text())
            self.assertEqual(batch['tasks'], [simple.TASKS[c] for c in cases])
            return batch['isolation']['policy_sha256'], batch['prompt_sha256']

        normal, prompts = freeze('normal', 'T10', 'T07')
        mixed, all_prompts = freeze('mixed', 'T08', 'T10', 'T06', 'T07')
        self.assertNotEqual(normal, mixed)
        self.assertEqual((mixed, all_prompts), freeze('reversed', 'T07', 'T06', 'T10', 'T08'))
        for case in ('T06', 'T08'):
            policy, draft = freeze(case, case)
            self.assertEqual(policy, mixed)
            prompts.update(draft)
        self.assertEqual(prompts, all_prompts)

    def test_missing_wechat_setup_stops_mixed_batch_before_input(self):
        self.setup['T06'] = True
        with patch.dict(os.environ, IPHONE_USE_CLI=sys.executable):
            self.assertEqual(self.invoke('--cases', 'T10', 'T06', 'T08', '--environment-device', 'phone'), 1)
        self.assertEqual(self.order, ['00', 'T10', '01'])
        self.assertEqual(self.summary()['results'][0]['isolation']['status'], 'environment_blocked')

    def test_suite_cannot_mix_with_explicit_cases_or_select_external_actions(self):
        for flags in [('--suite', 'core-15', '--cases', 'T01'), ('--suite', 'external-4', '--allow-external')]:
            with patch.object(sys, 'stderr', StringIO()), self.assertRaises(SystemExit):
                self.invoke('--dry-run', *flags)
            self.assertFalse(self.out.exists())

    def test_managed_boundary_preserves_non_draft_prompts(self):
        self.assertEqual(self.invoke('--dry-run'), 0)
        original = json.loads((self.out/'batch.json').read_text())
        self.out = self.root/'managed'
        self.assertEqual(self.invoke('--dry-run', '--environment-device', 'phone'), 0)
        current = json.loads((self.out/'batch.json').read_text())
        self.assertEqual(current['prompt_sha256'], original['prompt_sha256'])
        self.assertEqual(current['isolation']['protocol'], 'home-v2')
        self.assertNotEqual(current['isolation']['policy_sha256'], original['isolation']['policy_sha256'])
        for name in current['isolation']['prompt_sha256']:
            text = (self.out/name/'prompt.txt').read_text()
            self.assertIn('environment.json', text)
            self.assertNotIn('使用自己新建的连接', text)

    def test_device_without_scope_is_invalid_even_in_dry_run(self):
        with patch.object(sys, 'argv', ['simple.py', '--output', str(self.out), '--environment-device',
                                        'phone', '--dry-run']), patch.object(sys, 'stderr', StringIO()), \
                self.assertRaises(SystemExit):
            simple.main()
        self.assertFalse(self.out.exists())

    def test_task_keeps_setup_even_if_the_task_allows_overwriting_a_draft(self):
        self.assertEqual(self.invoke('--dry-run', '--cases', 'T08'), 0)
        prompt = next(self.out.glob('T08-*/prompt.txt')).read_text()
        self.assertIn('确认输入框为空', prompt)
        self.assertIn('不能按题面覆盖旧数据', prompt)
        self.assertNotIn('PRIVATE TEST SCOPE', prompt)

    def test_discovery_error_preserves_environment_record_without_starting_agent(self):
        workspace = self.root/'unused'
        workspace.mkdir()
        argv = ['simple.py', '--cases', 'T19', '--output', str(self.out), '--isolation-prompt',
                str(self.policy), '--environment-device', 'phone']
        with patch.object(sys, 'argv', argv), patch.object(simple, 'live_lock', simple.nullcontext), \
                patch.dict(os.environ, IPHONE_USE_CLI=sys.executable), patch.object(simple.tempfile,
                'mkdtemp', return_value=str(workspace)), patch.object(simple, 'archive', return_value=[]), \
                patch.object(simple.subprocess, 'run') as command, patch.object(simple.subprocess, 'Popen') as spawn, \
                patch.object(simple.managed.Environment, 'begin', side_effect=ValueError('coredevice_timeout')), \
                patch.object(simple.managed.Environment, 'release') as release, redirect_stdout(StringIO()):
            command.return_value.stdout = 'fake'
            self.assertEqual(simple.main(), 1)
            release.assert_called_once()
            spawn.assert_not_called()
        self.assertEqual(self.summary()['sessions_recorded'], 0)
        self.assertFalse(self.summary()['environment'][0]['ready'])
        self.assertIsNone(self.summary()['environment'][0]['reported'])
        saved = json.loads((self.out/'environment/00/session.json').read_text())
        self.assertEqual(saved['recorder_error'], 'coredevice_timeout')
        self.assertFalse(saved['continue_batch'])

    def test_environment_error_prevents_first_attempt(self):
        self.markers['00'] = '**环境状态**：blocked\n环境状态：ready'
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.order, ['00'])
        self.assertEqual(self.summary()['sessions_recorded'], 0)

    def test_home_alone_cannot_prove_restore(self):
        for apps in ([], ['different']):
            with self.assertRaisesRegex(ValueError, 'missing_app_evidence'), patch.object(
                    simple.isolation, 'check_home', return_value=('phone', apps)):
                simple.isolation.ready(self.root, dict(continue_batch=True, iphone_use_config_changed=False,
                    session_id='new', agent_report={'environment':'ready'}), first=False, device='phone',
                    used=set(), previous_app='contacts')

    def test_unsafe_task_never_launches_reset(self):
        self.changes['T19'] = dict(continue_batch=False)
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.order, ['00','T19'])
        self.assertEqual(self.summary()['results'][0]['isolation']['status'], 'task_blocked')

    def test_reset_failure_stops_next_attempt_without_losing_first(self):
        self.markers['01'] = '环境状态：blocked'
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.order, ['00','T19','01'])
        self.assertFalse(self.summary()['results'][0]['continue_batch'])
        self.assertEqual(self.summary()['results'][0]['isolation']['status'], 'environment_blocked')

    def test_wrong_phone_and_reused_session(self):
        self.devices['T19'] = 'another'
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.order, ['00','T19'])
        self.devices.clear()
        self.order.clear()
        self.out = self.root/'second'
        self.changes['01'] = dict(session_id='00')
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.order, ['00','T19','01'])

    def test_wrong_or_ambiguous_device_stops_before_starting_the_agent(self):
        for i, phones in enumerate((['other'], ['phone','other'], [])):
            self.order.clear()
            self.out = self.root / f'run{i}'
            self.discoveries = [['phone'], phones]
            with self.subTest(phones=phones), patch.object(sys, 'stderr', StringIO()), self.assertRaises(SystemExit):
                self.invoke()
            self.assertEqual(self.order, ['00'])
            self.assertEqual(self.summary()['sessions_recorded'], 0)

    def test_initial_state_only_reaches_the_following_reset(self):
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.selections, [('00','phone',None), ('T19','phone',None),
                         ('01','phone',[(['T19'], b'image')]), ('T01','phone',None),
                         ('02','phone',[(['T01'], b'image')])])
        self.out = self.root/'missing'
        self.setup['T01'] = False
        self.order.clear()
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.order, ['00', 'T19', '01'])
        self.assertEqual(self.summary()['results'][0]['isolation']['status'], 'environment_blocked')

    def test_expose_only_declared_scope_to_scored_prompt(self):
        self.policy.write_text('  任务范围：PRIVATE TEST SCOPE\n任务范围：只允许本地测试目录\n模拟复原规则')
        self.assertEqual(self.invoke('--dry-run'), 0)
        for file in self.out.glob('T*/prompt.txt'):
            prompt = file.read_text()
            self.assertIn('任务范围：只允许本地测试目录', prompt)
            self.assertNotIn('PRIVATE TEST SCOPE', prompt)
            self.assertNotIn('模拟复原规则', prompt)

    def test_interrupt_during_archive_keeps_release_and_cannot_advance(self):
        self.out.mkdir()
        workspace = self.root/'interrupted'
        workspace.mkdir()
        args = SimpleNamespace(codex='unused', model='test', effort='low', profile=None, approve_for_me=False)
        class Manager:
            trace = {'released':False}

            def begin(self, path, record, *, stopping):
                record['executor'] = self.trace
                raise ValueError('setup failed after connection')

            def release(self):
                self.trace['released'] = True
        with patch.object(simple.tempfile, 'mkdtemp', return_value=str(workspace)), \
                patch.object(simple, 'archive', side_effect=lambda *a: signal.raise_signal(signal.SIGINT)), \
                self.assertRaises(KeyboardInterrupt):
            simple.run_case(args, self.out, 'test', 0, manager=Manager())
        saved = json.loads((self.out/'session.json').read_text())
        self.assertFalse(saved['continue_batch'])
        self.assertTrue(saved['executor']['released'])
        self.assertEqual(saved['status'], 'session_error')

    def test_last_cleanup_must_also_finish(self):
        self.changes['02'] = dict(iphone_use_config_changed=None)
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.summary()['results'][-1]['isolation']['status'], 'environment_blocked')

    def test_external_actions_and_empty_scope_are_rejected(self):
        with self.assertRaises(SystemExit), patch.object(sys, 'stderr', StringIO()):
            self.invoke('--cases', 'T25', '--allow-external')
        self.assertFalse(self.out.exists())
        self.policy.write_text(' ')
        with self.assertRaises(SystemExit) as err, patch.object(sys, 'stderr', StringIO()):
            self.invoke('--dry-run')
        self.assertEqual(err.exception.code, 1)
        self.assertFalse(self.out.exists())
