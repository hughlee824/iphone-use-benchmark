"""Device-free benchmark tests. Only the fake CLI can start a session."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

DIRECTORY = Path(__file__).resolve().parents[1] / 'benchmark'
sys.path.insert(0, str(DIRECTORY))
import evidence
import simple as simple_benchmark


class SimpleSessionTests(unittest.TestCase):
    def test_reported_mode_is_not_inferred_from_configuration(self):
        with tempfile.TemporaryDirectory() as temporary:
            final = Path(temporary) / 'final.txt'
            self.assertIsNone(simple_benchmark.agent_report(final).get('mode'))
            final.write_text('任务完成，默认配置为runner。\n')
            self.assertIsNone(simple_benchmark.agent_report(final).get('mode'))
            final.write_text('实际控制模式：\n任务完成。\n')
            self.assertIsNone(simple_benchmark.agent_report(final).get('mode'))
            final.write_text('任务完成。\n实际控制模式：standard\n')
            self.assertEqual(simple_benchmark.agent_report(final).get('mode'), 'standard')
            final.write_text('无法连接。\n实际控制模式：unknown\n')
            self.assertEqual(simple_benchmark.agent_report(final).get('mode'), 'unknown')
            final.write_text('实际控制模式：standard\n实际控制模式：runner\n')
            self.assertEqual(simple_benchmark.agent_report(final).get('mode'), 'standard | runner')
            final.write_text('- **实际控制模式：** `runner`\n')
            self.assertEqual(simple_benchmark.agent_report(final).get('mode'), 'runner')

    def test_configuration_snapshot_never_writes_or_infers_mode(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(
                'os.environ', {'IPHONE_USE_CONFIG_DIR': temporary}):
            path = Path(temporary) / 'config.json'
            missing = simple_benchmark.phone_configuration()
            self.assertEqual(missing['state'], 'absent')
            self.assertFalse(path.exists())
            path.write_text('{"mode":"runner","version":1}')
            original = path.read_bytes()
            before = simple_benchmark.phone_configuration()
            self.assertEqual(before['saved_mode'], 'runner')
            self.assertEqual(path.read_bytes(), original)
            self.assertFalse(simple_benchmark.configuration_changed(before, simple_benchmark.phone_configuration()))
            path.write_text('{"mode":"standard","version":1}')
            self.assertTrue(simple_benchmark.configuration_changed(before, simple_benchmark.phone_configuration()))
            path.write_text('[]')
            self.assertIsNone(simple_benchmark.phone_configuration()['saved_mode'])
            path.write_bytes(b'\xff')
            self.assertIsNone(simple_benchmark.phone_configuration()['saved_mode'])

    def test_incremental_metrics_preserve_identity_and_missing_usage(self):
        metrics = simple_benchmark.Metrics()
        metrics.add({'type': 'turn.started'}, 0)
        metrics.add({'type': 'item.started', 'item': {
            'id': 'tool', 'type': 'command_execution', 'command': 'example'}}, 1)
        self.assertEqual(metrics.result()['unfinished_tool_item_ids'], ['tool'])
        metrics.add({'type': 'item.updated', 'item': {'id': 'tool', 'aggregated_output': 'text'}}, 2)
        metrics.add({'type': 'item.completed', 'item': {'id': 'tool', 'exit_code': 1}}, 3)
        metrics.add({'type': 'turn.completed', 'usage': {'input_tokens': 12}}, 4)
        metrics.add({'type': 'turn.completed'}, 5)
        result = metrics.result()
        self.assertEqual(result['tool_items'], 1)
        self.assertEqual(result['failed_tool_items'], 1)
        self.assertEqual(result['tool_elapsed_s'], {'tool': 2})
        self.assertEqual(result['unfinished_tool_item_ids'], [])
        self.assertEqual(result['usage'], {'input_tokens': 12})
        self.assertEqual(result['usage_turns_reported'], 1)
        self.assertEqual(result['turns_completed'], 2)
        with self.assertRaises(ValueError):
            metrics.add({'type': 'item.updated', 'item': None}, 6)

    def test_default_real_app_suite_dry_run_delivers_all_success_conditions(self):
        prompts = sorted((DIRECTORY / 'simple-prompts').glob('*.md'))
        self.assertEqual([p.stem.split('-')[0] for p in prompts], [f'T{n:02d}' for n in range(1, 27)])
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'dry-run'
            subprocess.run([sys.executable, str(DIRECTORY / 'simple.py'), '--dry-run', '--cases', 'all',
                            '--codex', '/not-a-cli', '--output', str(output)],
                           capture_output=True, text=True, check=True)
            batch = json.loads((output / 'batch.json').read_text())
            self.assertEqual(batch['tasks'], [p.stem for p in prompts])
            self.assertIsNone(batch['iphone_use_mode_override'])
            self.assertEqual(len(list(output.glob('*/prompt.txt'))), 26)
            self.assertFalse(list(output.glob('*/events.jsonl')))
            for source in prompts:
                task = source.read_text()
                delivered = (output / source.stem / 'prompt.txt').read_text()
                self.assertEqual(batch['prompt_sha256'][source.stem], simple_benchmark.digest(delivered))
                self.assertNotIn('本批无需实时预览', delivered)
                self.assertIn('前台可能是上一题的 App', delivered)
                self.assertIn('进入目标后再核对', delivered)
                self.assertIn('保留旧草稿', delivered)
                self.assertIn('只释放本次拥有的连接', delivered)
                self.assertIn('## 任务', task)
                self.assertIn('## 成功条件', task)
                self.assertTrue(delivered.endswith(task.strip() + '\n'))
                self.assertNotIn('{nonce}', delivered)
                self.assertNotIn('@@', delivered)
                self.assertNotIn('Probe', task)
                self.assertNotIn('--mode', delivered)

    def test_custom_tool_keeps_shared_safety_rules_and_exact_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'plan'
            prefix = Path(tmp) / 'tool.txt'
            prefix.write_text('Custom tool. 初态不符时停止。', encoding='utf-8')
            subprocess.run([sys.executable, str(DIRECTORY / 'simple.py'), '--dry-run',
                            '--cases', 'T04', 'T08', 'T10', '--tool-prompt', str(prefix),
                            '--output', str(out)], capture_output=True, check=True)
            batch = json.loads((out / 'batch.json').read_text())
            for name in batch['tasks']:
                prompt = (out / name / 'prompt.txt').read_text()
                task = (DIRECTORY / 'simple-prompts' / (name + '.md')).read_text().strip()
                self.assertTrue(prompt.startswith(prefix.read_text()))
                self.assertTrue(prompt.endswith(task + '\n'))
                self.assertEqual(simple_benchmark.digest(prompt), batch['prompt_sha256'][name])
                guide = prompt[:-len(task)-1]
                for rule in ('切换到本题 App', '保留旧草稿', '完整 session', '核对本次连接回执',
                             '新的只读观察', '不绕过审批', '绝不重发', '交接状态：uncertain'):
                    self.assertIn(rule, guide)

    def test_metrics_do_not_double_count_items_or_claim_success(self):
        metrics = simple_benchmark.Metrics()
        metrics.add({'type': 'thread.started', 'thread_id': 'new-session'}, 0.1)
        item = {'id': 'a', 'type': 'command_execution', 'status': 'in_progress'}
        metrics.add({'type': 'item.started', 'item': item}, 1)
        metrics.add({'type': 'item.updated', 'item': item}, 2)
        metrics.add({'type': 'item.completed', 'item': {**item, 'status': 'completed', 'exit_code': 1}}, 3)
        metrics.add({'type': 'turn.completed', 'usage': {'input_tokens': 100, 'cached_input_tokens': 80,
                                                       'output_tokens': 10}}, 4)
        result = metrics.result()
        self.assertEqual(result['tool_items'], 1)
        self.assertEqual(result['failed_tool_items'], 1)
        self.assertEqual(result['tool_elapsed_s'], {'a': 2})
        self.assertEqual(result['usage']['input_tokens'], 100)
        self.assertNotIn('pass', result)
        self.assertIsNone(simple_benchmark.Metrics().result()['usage'])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fake = self.root / 'fake-codex'
        self.fake.write_text('''#!/usr/bin/env python3
import json, os, sys, uuid
from pathlib import Path
if '--version' in sys.argv:
    print('fake-codex test')
    raise SystemExit(0)
assert 'exec' in sys.argv and 'resume' not in sys.argv and 'fork' not in sys.argv
assert '--ignore-user-config' not in sys.argv
prompt = sys.stdin.read()
final = Path(sys.argv[sys.argv.index('--output-last-message') + 1])
assert (final.parent / 'prompt.txt').read_text() == prompt
assert len(list(final.parent.parent.glob('*/prompt.txt'))) == len(json.loads(
    (final.parent.parent / 'batch.json').read_text())['tasks'])
trigger = os.getenv('FAKE_CASE')
if trigger == 'interrupt':
    import signal
    os.kill(os.getppid(), signal.SIGINT)
print(json.dumps({'type': 'thread.started', 'thread_id': str(uuid.uuid4())}), flush=True)
print(json.dumps({'type': 'turn.started'}), flush=True)
if trigger == 'delegated':
    item = dict(type='collab_tool_call', id='wait', tool='wait', status='completed')
    print(json.dumps(dict(type='item.completed', item=item)))
if trigger == 'broken':
    print(json.dumps({'type': 'turn.failed'}))
    raise SystemExit(1)
if trigger == 'bytes':
    sys.stdout.buffer.write(bytes([255, 10]))
if trigger == 'pending':
    print(json.dumps({'type': 'item.started', 'item': {'id':'a', 'type':'mcp_tool_call'}}))
if trigger == 'error':
    print(json.dumps({'type': 'error', 'message': 'lost reply'}))
if trigger == 'config':
    Path(os.environ['IPHONE_USE_CONFIG_DIR'], 'config.json').write_text('{"mode":"standard"}')
if trigger != 'missing':
    final.write_text('实际控制模式：standard\\n预热请求：enabled\\n实际取帧来源：native\\n预览回退：yes\\n交接状态：'
                     + ('uncertain' if trigger == 'uncertain' else 'safe'))
directory = Path(sys.argv[sys.argv.index('-C') + 1]) / 'evidence'
directory.mkdir()
(directory / 'result.txt').write_text('fixture')
if trigger == 'link':
    (directory / 'symlink').symlink_to(final)
if trigger != 'unfinished':
    print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 10}}))
''', encoding='utf-8')
        self.fake.chmod(0o755)

    def batch(self, name, *flags, expected=0):
        out = self.root / name
        env = dict(os.environ, HOME=str(self.root), TMPDIR=str(self.root),
                   IPHONE_USE_CONFIG_DIR=str(self.root), FAKE_CASE=name)
        result = subprocess.run([sys.executable, str(DIRECTORY / 'simple.py'), '--codex', str(self.fake),
                                 '--output', str(out), *flags], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        return out

    def test_selection_and_external_authorization(self):
        plan = self.batch('preview', '--dry-run')
        tasks = json.loads((plan / 'batch.json').read_text())['tasks']
        self.assertEqual(len(tasks), 22)
        self.assertFalse({'T21', 'T22', 'T25', 'T26'}.intersection(t[:3] for t in tasks))
        for case in ('T21', 'T22', 'T25', 'T26', 'T00', 'all'):
            self.assertFalse(self.batch(case, '--approve-for-me', '--cases', case, expected=2).exists())
        self.batch('duplicate', '--cases', 'T18', 'T18', expected=2)
        self.batch('explicit', '--cases', 'T25', '--allow-external')

    def test_fresh_sessions_frozen_prompts_and_no_resume(self):
        prefix = self.root / 'tool.txt'
        prefix.write_text('Custom tool')
        flags = ['--cases', 'T18', 'T01', '--tool-prompt', str(prefix)]
        out = self.batch('success', *flags)
        summary = json.loads((out / 'summary.json').read_text())
        self.assertEqual(summary['sessions_completed'], 2)
        first, second = summary['results']
        self.assertNotEqual(first['session_id'], second['session_id'])
        self.assertNotEqual(first['workspace'], second['workspace'])
        self.assertFalse(Path(first['workspace']).exists())
        self.assertFalse(first['workspace_retained'])
        self.assertIsNone(first['task_verdict'])
        self.assertEqual(first['agent_report'], dict(mode='standard', prewarm='enabled', frame_source='native',
                                                     preview_fallback='yes', handoff='safe'))
        self.assertFalse(first['iphone_use_config_changed'])
        self.assertIn('agents.enabled=false', first['command'])
        self.assertIn('features.multi_agent=false', first['command'])
        self.assertIn('features.multi_agent_v2=false', first['command'])
        self.assertNotIn('--mode', first['command'])
        self.assertNotIn('--dangerously-bypass-approvals-and-sandbox', first['command'])
        self.assertTrue(first['case'].startswith('T18-'))
        directory = out / first['case']
        self.assertTrue((directory / 'prompt.txt').read_text().startswith('Custom tool'))
        self.assertEqual((directory / 'evidence/result.txt').read_text(), 'fixture')
        self.assertEqual(first['evidence'][0]['sha256'], hashlib.sha256(b'fixture').hexdigest())
        self.assertEqual(out.stat().st_mode & 0o077, 0)
        self.batch('success', *flags, expected=1)
        self.assertEqual(json.loads((out / 'summary.json').read_text()), summary)

    def test_collaboration_stops_before_scoring_or_starting_another_case(self):
        out = self.batch('delegated', '--cases', 'T18', 'T19', expected=1)
        first, second = sorted(out.glob('T*'))
        record = json.loads((first/'session.json').read_text())
        self.assertEqual(record['agent_report']['handoff'], 'safe')
        self.assertEqual(record['status'], 'session_error')
        self.assertIn('collaboration', record['transport_error'])
        self.assertFalse(record['continue_batch'])
        self.assertFalse((first/'telemetry.json').exists())
        self.assertFalse((second/'session.json').exists())

    def test_stop_before_next_task(self):
        for case in ('broken', 'bytes', 'pending', 'unfinished', 'error', 'link', 'missing', 'uncertain',
                     'interrupt', 'config'):
            with self.subTest(case=case):
                out = self.batch(case, '--cases', 'T01', 'T02', expected=1)
                first, second = sorted(out.glob('T*'))
                self.assertFalse((second / 'session.json').exists())
                record = json.loads((first / 'session.json').read_text())
                self.assertFalse(record['continue_batch'])
                self.assertEqual(record['status'], 'session_completed' if case in
                                 ('missing', 'uncertain', 'interrupt', 'config') else 'session_error')
                if case == 'interrupt':
                    self.assertTrue(record['stop_requested'])
                if case == 'link':
                    self.assertFalse((first / 'evidence').exists())
                    self.assertTrue(record['workspace_retained'])
                if case == 'bytes':
                    self.assertIn(bytes([255, 10]), (first / 'events.jsonl').read_bytes())

    def test_conflicting_handoff_and_trailing_content_do_not_release_batch(self):
        final = self.root / 'final.txt'
        for text in ('交接状态：uncertain\n交接状态：safe', '交接状态：safe\n未确认', '交接状态：unsafe'):
            final.write_text(text)
            self.assertNotEqual(simple_benchmark.agent_report(final).get('handoff'), 'safe')

    def test_environment_unicode_spacing_cannot_hide_duplicate_fields(self):
        final = self.root / 'final.txt'
        ready = 'setup_frames: T18 o2\nenvironment: ready\nhandoff: safe'
        for conflict, key, accepted in [('handoff\u3000：uncertain', 'handoff', 'safe'),
                                        ('\u3000交接狀態：uncertain', 'handoff', 'safe'),
                                        ('\u3000- **handoff**\u00a0: uncertain', 'handoff', 'safe'),
                                        ('1.\u3000環境狀態：setup_blocked', 'environment', 'ready'),
                                        ('environment\u00a0: reset_blocked', 'environment', 'ready'),
                                        ('初態證據\u3000：T18 o1', 'setup_frames', 'T18 o2')]:
            with self.subTest(conflict=conflict):
                final.write_text(conflict + '\n' + ready)
                report = simple_benchmark.agent_report(final, environment=True)
                self.assertNotEqual(report[key], accepted)
        final.write_text('環境狀態\u3000：ready\n交接状态\u00a0: safe')
        self.assertEqual(simple_benchmark.agent_report(final, environment=True),
                         dict(environment='ready', handoff='safe'))
        self.assertNotEqual(simple_benchmark.agent_report(final)['handoff'], 'safe')

    def test_lock_excludes_other_batches(self):
        with patch.dict(os.environ, HOME=str(self.root)), evidence.live_lock():
            self.assertFalse(self.batch('busy', '--cases', 'T18', expected=1).exists())
            self.batch('dry', '--dry-run')
        self.batch('available', '--cases', 'T18')

    def test_atomic_results_and_bounded_evidence(self):
        target = self.root / 'state.json'
        evidence.save(target, {'old': True})
        with self.assertRaises(TypeError):
            evidence.save(target, {'bad': object()})
        self.assertEqual(json.loads(target.read_text()), {'old': True})
        output = self.root / 'output'
        output.mkdir()
        source = self.root / 'evidence'
        self.assertEqual(evidence.archive(self.root, output), [])
        source.mkdir()
        (source / 'one').write_bytes(b'abc')
        (source / 'two').write_bytes(b'def')
        for key, limit in [('MAX_BYTES', 5), ('MAX_FILES', 1)]:
            with patch.object(evidence, key, limit), self.assertRaises(ValueError):
                evidence.archive(self.root, output)
            self.assertFalse((output / 'evidence').exists())


if __name__ == '__main__':
    unittest.main()
