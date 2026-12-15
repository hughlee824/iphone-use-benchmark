"""Replay local CLI and Codex timestamps without accessing a real session."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from benchmark.capture import capture
from benchmark.replay import _log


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
        self.assertEqual(data['answer_ready_us'], 5000000)
        self.assertEqual(data['diagnostics']['approval_rejections'], 1)
        self.assertEqual(data['mcp_breakdown'], dict(executed_outer_us=1500000, service_us=370371,
                                                    outside_service_us=1129629, rejected_outer_us=500000))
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
        self.assertEqual(sample['mcp_breakdown']['rejected_outer_us'], 500000)

    def test_only_refusals_have_no_service_measurement(self):
        self.events = [self.events[0], *self.events[3:5], *self.events[-2:]]
        self.rollout = [self.rollout[0], self.rollout[2]]
        self.freeze()
        sample = self.run_capture()
        self.assertIsNone(sample['tool_timing'])
        self.assertEqual(sample['mcp_breakdown'], dict(executed_outer_us=0, service_us=None,
                                                      outside_service_us=None, rejected_outer_us=500000))

    def test_submillisecond_refusal_after_delivery_is_not_counted(self):
        self.events = [self.events[0], self.events[-2], *self.events[3:5], self.events[-1]]
        self.rollout = [self.rollout[0], self.rollout[2]]
        self.freeze()
        lines(self.root / 'event-times.jsonl', [dict(line=i, elapsed_s=t) for i, t in
              enumerate([0, 0.9996, 0.9997, 0.9999, 1.1], 1)])
        sample = self.run_capture()
        self.assertEqual(sample['answer_ready_ms'], 1000)
        self.assertIsNone(sample['mcp_breakdown'])

    def single_call(self, end, ready):
        start, request, reply, answer, done = self.events[:3] + self.events[-2:]
        timeline = [(0, start), (500000, request), (end, reply), (ready, answer), (1100000, done)]
        timeline.sort(key=lambda pair: pair[0])
        self.events = [event for _, event in timeline]
        self.rollout = self.rollout[:2]
        self.freeze()
        lines(self.root / 'event-times.jsonl', [dict(line=i, elapsed_s=us/1e6)
              for i, (us, _) in enumerate(timeline, 1)])
        sample = self.run_capture()
        self.assertEqual(sample['answer_ready_ms'], 1000)
        self.assertEqual(sample['answer_ready_us'], ready)
        return sample

    def replay(self, sample):
        (self.root / 'telemetry.json').write_text(json.dumps(dict(sample, session_id=self.sid)))
        return _log(self.root, self.sid, 'mcp_service', [])[1]

    def test_delivery_rounding_down_keeps_on_time_calls(self):
        for end in (1000300, 1000400):
            with self.subTest(end=end):
                sample = self.single_call(end=end, ready=1000400)
                self.assertEqual(sample['tool_timing']['calls'][0]['end_us'], end)
                self.assertEqual(sample['mcp_breakdown']['service_us'], 123457)
                facts = self.replay(sample)
                self.assertEqual(facts['tool_us'], 123457)
                self.assertEqual(facts['mcp_breakdown'], sample['mcp_breakdown'])
                with self.assertRaises(ValueError):
                    self.replay(dict(sample, answer_ready_us=1000401))

    def test_delivery_rounding_up_excludes_late_calls(self):
        sample = self.single_call(end=999900, ready=999600)
        self.assertIsNone(sample['tool_timing'])
        self.assertIsNone(sample['mcp_breakdown'])
        facts = self.replay(sample)
        self.assertIsNone(facts['tool_us'])
        self.assertIsNone(facts['mcp_breakdown'])
        # An old trace may have slipped past the rounded delivery limit.
        del sample['answer_ready_us']
        sample['tool_timing'] = dict(scope='mcp_service', calls=[dict(id='call-1', start_us=876443, end_us=999900)])
        with self.assertRaises(ValueError):
            self.replay(sample)

    def test_incomplete_or_untrusted_rollout_keeps_delivery(self):
        self.file.unlink()
        sample = self.run_capture()
        self.assertIsNone(sample['tool_timing'])
        self.assertIsNone(sample['mcp_breakdown']['outside_service_us'])
        self.assertEqual(sample['mcp_breakdown']['rejected_outer_us'], 500000)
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
        self.assertIsNone(self.run_capture()['mcp_breakdown'])
        self.events.append(self.events[-2])
        self.freeze()
        sample = self.run_capture()
        self.assertIsNone(sample['answer_ready_ms'])
        self.assertIsNone(sample['answer_ready_us'])

    def test_missing_event_time_is_not_a_shorter_call(self):
        (self.root / 'event-times.jsonl').write_text('')
        with self.assertRaises(ValueError):
            self.run_capture()
