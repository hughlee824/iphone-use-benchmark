"""Count iphone-use receipt facts. Do not export UI contents or infer task success."""
import json


KEYS = ('calls', 'core_calls', 'actions', 'observations', 'extra_observes',
        'repeated_observes', 'repeat_total', 'ax_unavailable', 'ax_total',
        'unstable', 'stability_total', 'guard_rejections', 'guard_total',
        'approval_rejections')
ACTIONS = frozenset(('open', 'tap', 'double_tap', 'long_press', 'swipe', 'pinch',
                     'home', 'type', 'press', 'focus', 'clear'))
CORE = ACTIONS | {'observe', 'text_prepare', 'text_finish'}


def _obj(value):
    return value if isinstance(value, dict) else {}


def _receipt(result):
    # Some Codex versions wrap MCP content in a second JSON text block.
    body = _obj(result)
    for _ in range(2):
        blocks = body.get('content')
        if not isinstance(blocks, list):
            break
        text = next((b.get('text') for b in blocks if _obj(b).get('type') == 'text'), None)
        if not isinstance(text, str):
            return {}
        if text.startswith('obs='):
            return {'result': {'text': text}}
        try:
            body = _obj(json.loads(text))
        except ValueError:
            return {}
    return body


def _sample(counts, observation):
    stable = _obj(observation.get('stability')).get('stable')
    if type(stable) is bool:
        counts['stability_total'] += 1
        counts['unstable'] += not stable
    text = _obj(observation.get('result')).get('text')
    if not isinstance(text, str):
        return None
    lines = text.splitlines()
    if lines and 'ax=unavailable' in lines[0].split():
        counts['ax_total'] += 1
        counts['ax_unavailable'] += 1
        return None
    # Compare the actual AX rows, excluding observation flags and local file paths.
    for index, line in enumerate(lines):
        if line.startswith('[app]'):
            counts['ax_total'] += 1
            return tuple(row for row in lines[index:] if not row.startswith('screenshot='))
    return None


def approval_rejected(item):
    """Only explicit pre-dispatch refusals are excluded from the tool count."""
    message = _obj(item.get('error')).get('message')
    return (item.get('result') is None and isinstance(message, str)
            and message.startswith(('This action was rejected due to unacceptable risk',
                                    'This action was rejected by the user')))


def collect(events):
    """One attempt. An approval refusal never dispatched a call or changed the screen."""
    counts = dict.fromkeys(KEYS, 0)
    seen = set()
    previous = None
    previous_session = None
    for event in events:
        item = _obj(event.get('item'))
        if (event.get('type') != 'item.completed' or item.get('type') != 'mcp_tool_call'
                or item.get('server') != 'iphone-use'):
            continue
        key = item.get('id')
        if not isinstance(key, str) or not key:
            raise ValueError('Missing MCP call ID')
        if key in seen:
            continue
        seen.add(key)
        if approval_rejected(item):
            counts['approval_rejections'] += 1
            continue
        tool = item.get('tool')
        counts['calls'] += 1
        if tool not in CORE:
            previous = None
            continue
        counts['core_calls'] += 1
        counts['actions'] += tool in ACTIONS
        receipt = _receipt(item.get('result'))
        action = _obj(receipt.get('action', receipt))
        guard = _obj(_obj(action.get('result')).get('screenGuard')).get('accepted')
        if type(guard) is bool:
            counts['guard_total'] += 1
            counts['guard_rejections'] += not guard
        session = _obj(item.get('arguments')).get('session')
        ax = _sample(counts, _obj(receipt.get('observation', receipt)))
        if tool == 'observe':
            counts['observations'] += 1
            counts['extra_observes'] += counts['observations'] > 1
            if previous is not None and ax is not None and session and session == previous_session:
                counts['repeat_total'] += 1
                counts['repeated_observes'] += ax == previous
            previous = None
        else:
            previous = ax
            previous_session = session
    return counts if seen else dict.fromkeys(KEYS)


def aggregate(samples):
    """Sum available counters only when every attempt supplies the counter."""
    rows = list(samples)
    totals = {}
    for key in KEYS:
        values = [_obj(row).get(key) for row in rows]
        if any(v is not None and (type(v) is not int or v < 0) for v in values):
            raise ValueError(f'Invalid diagnostic count: {key}')
        totals[key] = sum(values) if values and None not in values else None
    return totals
