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
from unittest.mock import patch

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

    def session(self, args, directory, prompt, lock, *, boundary=None, target=None, initial=None):
        key = directory.name.split('-')[0]
        self.order.append(key)
        self.selections.append((key, target, initial))
        self.assertEqual(target, 'phone')
        self.assertIn('target.json', prompt)
        self.assertEqual(prompt, (directory/'prompt.txt').read_text())
        self.assertEqual(len(list(self.out.rglob('prompt.txt'))), 5)
        record = dict(session_id=key, continue_batch=True, elapsed_s=3 if boundary else 100,
                      status='session_completed', iphone_use_config_changed=False, runtime_identity=dict(plugin=None, cli_version=None, cli_sha256=None))
        if boundary:
            record['isolation'] = boundary
            self.assertNotIn('PRIVATE TEST SCOPE', prompt)
            self.assertNotIn('前台可能是上一题', prompt)
            self.assertIn('主屏幕独立开始', prompt)
        else:
            self.assertIn('PRIVATE TEST SCOPE', prompt)
            marker = self.markers.get(key, '环境状态：ready')
            (directory/'final.txt').write_text(marker+'\n交接状态：safe')
        record.update(self.changes.get(key, {}))
        save(directory/'session.json', record)
        record['agent_report'] = simple.agent_report(directory/'final.txt')
        return record

    def invoke(self, *flags):
        argv = ['simple.py', '--output', str(self.out), '--isolation-prompt', str(self.policy),
                '--cases', 'T19', 'T01', *flags]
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

    def test_managed_boundary_is_distinct_and_does_not_change_scored_prompts(self):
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
