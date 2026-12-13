"""One timing boundary per attempt. All offsets are integer monotonic microseconds."""
import math
import subprocess
import threading
import time


SCOPES = ('host_core', 'tool_process', 'mcp_service')


def _valid_id(value):
    return isinstance(value, str) and bool(value) and value.strip() == value


def total_us(timing, scope, limit_us):
    """Return the union of actual execution intervals. Missing evidence stays unknown."""
    if timing is None:
        return None
    if (scope not in SCOPES or not isinstance(timing, dict) or set(timing) != {'scope', 'calls'}
            or timing['scope'] != scope or type(limit_us) is not int or limit_us <= 0
            or not isinstance(timing['calls'], list) or not timing['calls']):
        raise ValueError('Invalid tool timing scope, boundary or call list')
    ids, intervals = set(), []
    for call in timing['calls']:
        if not isinstance(call, dict) or set(call) != {'id', 'start_us', 'end_us'}:
            raise ValueError('Invalid tool interval fields')
        key, start, end = call['id'], call['start_us'], call['end_us']
        if not _valid_id(key) or key in ids:
            raise ValueError('Invalid or duplicate tool call id')
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= limit_us:
            raise ValueError('Invalid or out-of-bounds tool interval')
        ids.add(key)
        intervals.append((start, end))

    total = right = 0
    for start, end in sorted(intervals):
        total += max(0, end - max(right, start))
        right = max(right, end)
    return total


class ProcessTimer:
    """Adapter for approved tool subprocesses. Create once per attempt, not per call."""

    def __init__(self, origin_ns):
        if type(origin_ns) is not int or origin_ns < 0 or origin_ns > time.monotonic_ns():
            raise ValueError('Expected the attempt start from time.monotonic_ns()')
        self._origin = origin_ns
        self._lock = threading.Lock()
        self._calls = {}

    def run(self, call_id, argv, **kwargs):
        """Call only after approval. Preserve subprocess.run results and exceptions."""
        with self._lock:
            if not _valid_id(call_id) or call_id in self._calls:
                raise ValueError('Invalid or duplicate tool call id')
            self._calls[call_id] = None
        start = time.monotonic_ns()
        try:
            return subprocess.run(argv, **kwargs)
        finally:
            end = time.monotonic_ns()
            with self._lock:
                self._calls[call_id] = dict(id=call_id, start_us=(start - self._origin) // 1000,
                                           end_us=(end - self._origin) // 1000)

    def snapshot(self):
        """No command, argument, output or private identifier beyond the supplied call id."""
        with self._lock:
            if None in self._calls.values():
                raise ValueError('Tool calls are still pending')
            if not self._calls:
                return None
            return dict(scope='tool_process', calls=[dict(v) for v in self._calls.values()])


def _seconds(value):
    if not isinstance(value, str):
        raise ValueError('Expected CSV seconds')
    seconds = float(value)
    if not math.isfinite(seconds) or not 0 <= seconds < 2**53 / 1_000_000:
        raise ValueError('Invalid CSV seconds')
    return seconds


def historical(rows, *, borrowed=False):
    """Import one serial calls.csv group. Packed offsets preserve only the measured sum."""
    rows = list(rows)
    if not rows or any(not isinstance(r, dict) for r in rows):
        raise ValueError('Expected one complete recorded session')
    calls, offset = [], 0
    identity = (rows[0].get('round'), rows[0].get('task'))
    if not all(_valid_id(v) for v in identity):
        raise ValueError('Missing recording identity')
    for n, row in enumerate(rows, 1):
        if (set(row) != {'round', 'task', 'seq', 'tool', 'match', 'outer_s', 'inner_s', 'host_s'}
                or (row['round'], row['task']) != identity or row['seq'] != str(n)
                or not _valid_id(row['tool'])):
            raise ValueError('Missing, mixed or out-of-order recorded calls')
        match, tool = row['match'], row['tool']
        outer, inner = _seconds(row['outer_s']), _seconds(row['inner_s'])
        if not outer or inner > outer:
            raise ValueError('Invalid service timing')
        if n == 1 or (n == len(rows) and not borrowed):
            expected = 'connect' if n == 1 else 'disconnect'
            if tool != expected or match != 'lifecycle' or row['host_s'] != '' or not inner:
                raise ValueError('Missing or malformed connection boundary')
            continue
        if tool in ('connect', 'disconnect'):
            raise ValueError('Unexpected connection boundary')
        if match == 'rejected':
            if inner or row['host_s'] != '':
                raise ValueError('Rejected calls cannot have execution time')
            continue
        if match != 'request' and not (match == 'observation' and tool == 'observe'):
            raise ValueError('Unmatched host operation')
        host = _seconds(row['host_s'])
        duration = round(host * 1_000_000)
        if duration <= 0 or host > inner:
            raise ValueError('Invalid host timing')
        calls.append(dict(id=row['seq'], start_us=offset, end_us=offset + duration))
        offset += duration
    if not calls:
        raise ValueError('No measured host operations')
    return dict(scope='host_core', calls=calls)
