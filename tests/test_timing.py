import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from benchmark.timing import ProcessTimer, historical, total_us


class TimingTests(unittest.TestCase):
    def test_union_handles_unsorted_nested_and_touching_spans(self):
        calls = [dict(id=str(i), start_us=a, end_us=b)
                 for i, (a, b) in enumerate([(8, 10), (2, 7), (3, 4), (6, 8), (12, 15)])]
        timing = dict(scope='mcp_service', calls=calls)
        self.assertEqual(total_us(timing, 'mcp_service', 15), 11)
        self.assertIsNone(total_us(None, 'mcp_service', 15))

    def test_invalid_intervals_cannot_earn_a_fast_score(self):
        call = dict(id='a', start_us=0, end_us=9)
        timing = dict(scope='host_core', calls=[call])
        bad = [dict(timing, calls=[]), dict(timing, calls=[call, call]),
               dict(timing, scope='tool_process'), dict(timing, scope='other'),
               dict(timing, calls=[{}]), dict(timing, extra=0), False]
        for field, values in [('start_us', [-1, 9, 10, True, 0.0]), ('end_us', [11, False, 5.1, None]),
                              ('id', ['', ' ', 1, []])]:
            bad.extend(dict(timing, calls=[dict(call, **{field: v})]) for v in values)
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                total_us(value, 'host_core', 10)
        for limit in (False, 10.0, None, 0):
            with self.assertRaises(ValueError):
                total_us(timing, 'host_core', limit)

    def test_process_preserves_failure_and_rejects_duplicate_before_launch(self):
        origin = time.monotonic_ns()
        timer = ProcessTimer(origin)
        self.assertIsNone(timer.snapshot())
        with self.assertRaises(subprocess.CalledProcessError) as error:
            timer.run('one', [sys.executable, '-c', 'raise SystemExit(7)'], check=True)
        self.assertEqual(error.exception.returncode, 7)
        with patch('benchmark.timing.subprocess.run') as run:
            with self.assertRaises(ValueError):
                timer.run('one', ['unused'])
            run.assert_not_called()
        snapshot = timer.snapshot()
        self.assertEqual(len(snapshot['calls']), 1)
        self.assertGreater(total_us(snapshot, 'tool_process', (time.monotonic_ns()-origin)//1000), 0)

    def test_timeout_is_recorded_once_and_pending_journal_is_not_returned(self):
        timer = ProcessTimer(time.monotonic_ns())

        def timeout(argv):
            with self.assertRaises(ValueError):
                timer.snapshot()
            raise subprocess.TimeoutExpired(argv, 1)

        with patch('benchmark.timing.subprocess.run', side_effect=timeout) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                timer.run('two', ['private'])
            run.assert_called_once()
        self.assertNotIn('private', str(timer.snapshot()))

    def rows(self):
        operations = [('connect', 'lifecycle', ''), ('tap', 'rejected', ''),
                      ('observe', 'observation', '0.5'), ('tap', 'request', '0.0010022'),
                      ('disconnect', 'lifecycle', '')]
        return [dict(round='1', task='T18', seq=str(i), tool=t, match=m,
                     outer_s='6', inner_s='0' if m == 'rejected' else '1', host_s=h)
                for i, (t, m, h) in enumerate(operations, 1)]

    def test_import_uses_measured_host_only(self):
        timing = historical(iter(self.rows()))
        self.assertEqual(total_us(timing, 'host_core', 501002), 501002)
        self.assertEqual([x['id'] for x in timing['calls']], ['3', '4'])

    def test_borrowed_connection_has_no_owned_teardown(self):
        self.assertEqual(historical(self.rows()[:-1], borrowed=True), historical(self.rows()))
        with self.assertRaises(ValueError):
            historical(self.rows(), borrowed=True)

    def test_invalid_archive(self):
        rows = self.rows()
        for bad in ([], rows[:-1], rows[1:], rows[:1] + rows[2:]):
            with self.assertRaises(ValueError):
                historical(bad)
        for i, changes in [(0, dict(tool='tap')), (1, dict(host_s='0')), (1, dict(inner_s='1')),
                           (2, dict(task='T19')), (2, dict(round='2')), (2, dict(seq='1')),
                           (2, dict(tool='tap')), (2, dict(host_s='')), (2, dict(host_s='1.1')),
                           (2, dict(outer_s='0.99')), (2, dict(inner_s='inf')), (3, dict(host_s='NaN')),
                           (3, dict(match='lifecycle')), (3, dict(host_s='0')), (4, dict(host_s='0.1'))]:
            copy = self.rows()
            copy[i].update(changes)
            with self.subTest(i=i, changes=changes), self.assertRaises(ValueError):
                historical(copy)
