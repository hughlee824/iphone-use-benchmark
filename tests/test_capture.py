"""Replay local CLI and Codex timestamps without accessing a real session."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from benchmark.capture import capture


def lines(path, events):
    path.write_text(''.join(json.dumps(e) + '\n' for e in events), encoding='utf-8')


class CaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sid = str(uuid4())
        self.sessions = self.root / 'sessions'
        self.file = self.sessions / '2026/01/02' / f'rollout-test-{self.sid}.jsonl'
        self.file.parent.mkdir(parents=True)
        self.events = [{'type': 'thread.started', 'thread_id': self.sid}]
        self.rollout = [{'type': 'session_meta', 'payload': {'id': self.sid}}]
        for n, tool in enumerate(('connect', 'type', 'tap', 'disconnect')):
            item = dict(id=f'item-{n}', server='iphone-use', tool=tool,
                        arguments={'input': 'private'}, type='mcp_tool_call', status='in_progress')
            self.events.append(dict(type='item.started', item=item.copy()))
            item.update(status='failed' if n in (1, 2) else 'completed')
            if tool == 'type':
                item['error'] = {'message': 'This action was rejected due to unacceptable risk.'}
            else:
                item['result'] = {'content': []}
            self.events.append(dict(type='item.completed', item=item))
            service = dict(item, type='McpToolCall', id=f'exec-{n}',
                           duration=dict(secs=0, nanos=0 if n == 1 else 123456789))
            self.rollout.append(dict(type='event_msg', payload=dict(type='item_completed', item=service)))
        self.events.append(dict(type='item.completed', item=dict(type='agent_message', text='Done')))
        self.events.append(dict(type='turn.completed'))
        (self.root / 'final.txt').write_text('Done\n')
        self.freeze()

    def freeze(self):
        lines(self.file, self.rollout)
        lines(self.root / 'events.jsonl', self.events)
        lines(self.root / 'event-times.jsonl',
              [dict(line=i, elapsed_s=i/2) for i in range(1, len(self.events)+1)])

    def run_capture(self):
        return capture(self.root, self.sid, sessions=self.sessions)

    def test_delivery_and_inner_measurements(self):
        data = self.run_capture()
        self.assertEqual(data['answer_ready_ms'], 5000)
        self.assertEqual(data['diagnostics']['approval_rejections'], 1)
        self.assertNotIn('private', json.dumps(data))
        self.assertNotIn(self.sid, json.dumps(data))
        self.assertEqual(data['tool_timing'], dict(scope='mcp_service', calls=[
            dict(id=f'call-{n}', start_us=end-123457, end_us=end)
            for n, end in [(1, 1500000), (3, 3500000), (4, 4500000)]]))

    def test_compressed_rollout_matches_plain_and_ambiguous_sources_are_rejected(self):
        try:
            from compression import zstd
        except ImportError:
            try:
                from backports import zstd
            except ImportError:
                self.skipTest('Optional Zstandard support is unavailable')
        expected = self.run_capture()
        compressed = self.file.with_suffix('.jsonl.zst')
        compressed.write_bytes(zstd.compress(self.file.read_bytes()))
        self.assertIsNone(self.run_capture()['tool_timing'])
        self.file.unlink()
        self.assertEqual(self.run_capture(), expected)
        compressed.write_bytes(b'bad zstd')
        self.assertIsNone(self.run_capture()['tool_timing'])

    def test_refusal_excluded_from_both_service_and_counts(self):
        message = 'This action was rejected by the user.'
        self.events[4]['item']['error']['message'] = message
        self.freeze()
        sample = self.run_capture()
        self.assertEqual(sample['diagnostics']['approval_rejections'], 1)
        self.assertEqual(sample['diagnostics']['calls'], len(sample['tool_timing']['calls']))

    def test_incomplete_or_untrusted_rollout_keeps_delivery(self):
        self.file.unlink()
        self.assertIsNone(self.run_capture()['tool_timing'])
        for key, value in [('id', None), ('id', 'exec-2'), ('duration', None), ('duration', dict(secs=1, nanos=0)),
                           ('duration', dict(secs=False, nanos=0)), ('arguments', {}),
                           ('tool', 'another'), ('server', 'another')]:
            with self.subTest(key=key):
                item = self.rollout[1]['payload']['item']
                initial, item[key] = item[key], value
                self.freeze()
                data = self.run_capture()
                self.assertIsNone(data['tool_timing'])
                self.assertEqual(data['answer_ready_ms'], 5000)
                item[key] = initial
        self.rollout[0]['payload']['id'] = str(uuid4())
        self.freeze()
        self.assertIsNone(self.run_capture()['tool_timing'])

    def test_overlap_and_duplicate_final_message(self):
        self.events[2], self.events[3] = self.events[3], self.events[2]
        self.freeze()
        self.assertIsNone(self.run_capture()['tool_timing'])
        self.events.append(self.events[-2])
        self.freeze()
        self.assertIsNone(self.run_capture()['answer_ready_ms'])

    def test_missing_event_time_is_not_a_shorter_call(self):
        (self.root / 'event-times.jsonl').write_text('')
        with self.assertRaises(ValueError):
            self.run_capture()
