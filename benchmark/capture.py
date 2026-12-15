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


def is_collaboration(event):
    item = event.get('item')
    return (event.get('type') in ('item.started', 'item.updated', 'item.completed')
            and isinstance(item, dict) and item.get('type') == 'collab_tool_call')


def event_metrics(directory, session_id, *, require_handoff=False, single_session=False):
    """Bind delivery and diagnostics in one pass over the image-bearing event log."""
    path = directory / 'final.txt'
    final = path.read_text(encoding='utf-8').strip() if path.is_file() else ''
    matches = []

    def events():
        started = False
        for event, stamp in _events(directory):
            if single_session and is_collaboration(event):
                raise ValueError('Agent collaboration outside the measured session')
            if event['type'] == 'thread.started':
                if started or not session_id or event['thread_id'] != session_id:
                    raise ValueError('Wrong runner thread')
                started = True
            if require_handoff and event['type'] in ('turn.failed', 'error'):
                raise ValueError('Failed environment session')
            if event['type'] == 'item.completed' and event['item']['type'] == 'agent_message':
                if require_handoff and matches:
                    raise ValueError('Agent message after reported handoff')
                if final and event['item']['text'].strip() == final:
                    if not started:
                        raise ValueError('Answer outside runner thread')
                    matches.append(stamp)
            yield event

    counts = diagnostics.collect(events())
    if len(matches) != 1:
        return None, None, counts
    return (matches[0] + 500) // 1000, matches[0], counts


def check_environment_handoff(directory, session_id, *, single_session):
    # No service timing or rollout is required to verify the operator's answer.
    ready, _, _ = event_metrics(directory, session_id, require_handoff=True, single_session=single_session)
    if ready is None:
        raise ValueError('Missing or conflicting environment final event')


def answer_ready_ms(directory, session_id):
    return event_metrics(directory, session_id)[0]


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


def mcp_breakdown(directory, session_id, trace, ready_us):
    """Split serial requests without inferring when approval or transport occurred."""
    service = timing.total_us(trace, 'mcp_service', ready_us)
    calls = trace['calls'] if trace else []
    executed = rejected = count = requests = 0
    after_delivery = False
    for requests, (start, end, item) in enumerate(outer_calls(directory, session_id), 1):
        after_delivery |= end > ready_us
        if diagnostics.approval_rejected(item):
            rejected += end - start
            continue
        if trace:
            if count >= len(calls):
                raise ValueError('Missing service call')
            call = calls[count]
            if (call['id'] not in (item['id'], f'call-{requests}') or call['start_us'] < start
                    or call['end_us'] != end):
                raise ValueError('Telemetry outside matching MCP call')
        count += 1
        executed += end - start
    if trace and count != len(calls):
        raise ValueError('Extra service call')
    if not requests or after_delivery:
        return None
    return dict(executed_outer_us=executed, service_us=service,
                outside_service_us=executed - service if service is not None else None,
                rejected_outer_us=rejected)


def outer_breakdown(directory, session_id, ready_us):
    """Missing service evidence must not turn an incomplete outer clock into a score error."""
    try:
        return mcp_breakdown(directory, session_id, None, ready_us)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError):
        return None


def capture(directory, session_id, *, sessions=None):
    """Extract anonymized metrics. Missing rollout data never invalidates delivery."""
    ready, ready_us, counters = event_metrics(directory, session_id)
    service = breakdown = None
    if ready:
        try:
            if sessions is None:
                sessions = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')) / 'sessions'
            # Milliseconds are for the delivery score. Tool intervals use the original clock.
            service = _service(directory, session_id, sessions, ready_us)
        except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RuntimeError):
            pass  # Never substitute outer time or zero for missing service measurements.
        breakdown = (mcp_breakdown(directory, session_id, service, ready_us)
                     if service else outer_breakdown(directory, session_id, ready_us))
    return dict(answer_ready_ms=ready, answer_ready_us=ready_us, tool_timing=service,
                diagnostics=counters, mcp_breakdown=breakdown)
