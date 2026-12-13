"""Join this session's runner clock and optional local Codex service durations."""
from contextlib import contextmanager
from itertools import zip_longest
import json
import math
import os
from pathlib import Path
from uuid import UUID

if __package__:
    from . import diagnostics, timing
else:  # Direct invocation of benchmark/simple.py.
    import diagnostics
    import timing


def _events(directory):
    previous = 0
    with (directory / 'events.jsonl').open('rb') as events, \
            (directory / 'event-times.jsonl').open('rb') as stamps:
        for line, (raw, stamp) in enumerate(zip_longest(events, stamps), 1):
            if raw is None or stamp is None:
                raise ValueError('Incomplete event clock')
            clock = json.loads(stamp)
            seconds = clock['elapsed_s']
            if (type(clock['line']) is not int or clock['line'] != line
                    or type(seconds) not in (float, int) or not math.isfinite(seconds)
                    or seconds < previous):
                raise ValueError('Invalid event clock')
            previous = seconds
            yield json.loads(raw), round(seconds * 1_000_000)


def answer_ready_ms(directory, session_id):
    """Bind delivery to one complete final message in this runner thread."""
    final = (directory / 'final.txt').read_text(encoding='utf-8').strip()
    matches = []
    started = False
    for event, stamp in _events(directory):
        if event['type'] == 'thread.started':
            if started or not session_id or event['thread_id'] != session_id:
                raise ValueError('Wrong runner thread')
            started = True
        if (event['type'] == 'item.completed' and event['item']['type'] == 'agent_message'
                and final and event['item']['text'].strip() == final):
            if not started:
                raise ValueError('Answer outside runner thread')
            matches.append(stamp)
    return (matches[0] + 500) // 1000 if len(matches) == 1 else None


def outer_calls(directory, session_id):
    # The CLI and rollout use different call IDs. Only join a serial stream.
    thread = active = None
    seen = set()
    for event, at in _events(directory):
        if event['type'] == 'thread.started':
            if thread is not None or event['thread_id'] != session_id:
                raise ValueError('Wrong runner thread')
            thread = session_id
        item = event.get('item', {})
        if item.get('type') != 'mcp_tool_call' or item.get('server') != 'iphone-use':
            continue
        key = item['id']
        if event['type'] == 'item.started':
            if not thread or active or not key or key in seen:
                raise ValueError('Ambiguous MCP call')
            seen.add(key)
            active = (key, item['tool'], at)
        elif event['type'] == 'item.completed':
            if not active or active[:2] != (key, item['tool']):
                raise ValueError('Unmatched MCP event')
            yield active[2], at, item
            active = None
    if active:
        raise ValueError('Unfinished MCP call')


@contextmanager
def _rollout_file(path):
    if path.suffix == '.jsonl':
        with path.open('rb') as stream:
            yield stream
        return
    try:
        from compression import zstd
    except ImportError:  # Python < 3.14
        try:
            from backports import zstd
        except ImportError as exc:
            raise ValueError('Compressed logs require Python 3.14+ or backports.zstd') from exc
    try:
        with zstd.open(path, 'rb') as stream:
            yield stream
    except (zstd.ZstdError, EOFError) as exc:
        raise ValueError('Unreadable compressed rollout') from exc


def _inner(sessions, session_id):
    if str(UUID(session_id)) != session_id or not sessions.is_absolute():
        raise ValueError('Invalid local session identity')
    path, = (p for ext in ('.jsonl', '.jsonl.zst')
             for p in sessions.glob(f'????/??/??/*-{session_id}{ext}'))
    if (not path.is_file() or path.is_symlink()
            or not path.resolve().is_relative_to(sessions.resolve())):
        raise ValueError('Unexpected rollout path')
    with _rollout_file(path) as stream:
        meta = json.loads(stream.readline())
        if meta['type'] != 'session_meta' or meta['payload']['id'] != session_id:
            raise ValueError('Wrong rollout')
        for line in stream:
            event = json.loads(line)
            if event['type'] != 'event_msg':
                continue
            payload = event['payload']
            if payload.get('type') == 'item_completed':
                item = payload['item']
                if item['type'] == 'McpToolCall' and item['server'] == 'iphone-use':
                    yield item


def _service(directory, session_id, sessions, limit_us):
    calls = []
    seen = set()
    for n, (outer, inner) in enumerate(zip_longest(outer_calls(directory, session_id),
                                                   _inner(sessions, session_id)), 1):
        if outer is None or inner is None:
            raise ValueError('MCP coverage mismatch')
        key = inner.get('id')
        if not isinstance(key, str) or not key.strip() or key in seen:
            raise ValueError('Missing or duplicate service call id')
        seen.add(key)
        start, end, item = outer
        if any(item[key] != inner[key] for key in ('tool', 'arguments', 'status')):
            raise ValueError('MCP request mismatch')
        duration = inner['duration']
        sec, ns = duration['secs'], duration['nanos']
        if type(sec) is not int or sec < 0 or type(ns) is not int or not 0 <= ns < 10**9:
            raise ValueError('Invalid service clock')
        if diagnostics.approval_rejected(item):
            if sec or ns or inner.get('error') != item['error']:
                raise ValueError('Inconsistent approval status')
            continue
        us = sec * 10**6 + (ns + 500) // 1000
        if not 0 < us <= end - start:
            raise ValueError('Duration outside observed call')
        # Only elapsed time is known. Right-align inside the serial outer call.
        calls.append(dict(id=f'call-{n}', start_us=end-us, end_us=end))
    if not calls:
        return None
    result = dict(scope='mcp_service', calls=calls)
    timing.total_us(result, 'mcp_service', limit_us)
    return result


def capture(directory, session_id, *, sessions=None):
    """Extract anonymized metrics. Missing rollout data never invalidates delivery."""
    ready = answer_ready_ms(directory, session_id) if (directory / 'final.txt').is_file() else None
    counters = diagnostics.collect(event for event, _ in _events(directory))
    service = None
    if ready:
        try:
            if sessions is None:
                sessions = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')) / 'sessions'
            service = _service(directory, session_id, sessions, ready * 1000)
        except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RuntimeError):
            pass  # Never substitute outer time or zero for missing service measurements.
    return dict(answer_ready_ms=ready, tool_timing=service, diagnostics=counters)
