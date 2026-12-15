"""Independent delivery and tool scores, with one frozen reference per task and clock."""
from statistics import mean

from . import diagnostics, timing


def check_reference(ref, tasks):
    if (not isinstance(ref, dict) or set(ref) != {'scope', 'id', 'tasks'}
            or ref['scope'] not in timing.SCOPES or not isinstance(ref['id'], str)
            or not ref['id'].strip() or not isinstance(ref['tasks'], dict)
            or set(ref['tasks']) != set(tasks)):
        raise ValueError('Expected named timing references covering the exact suite')
    for pair in ref['tasks'].values():
        if (not isinstance(pair, dict) or set(pair) != {'answer_ms', 'tool_us'}
                or any(type(x) is not int or not 0 < x < 2**63 for x in pair.values())):
            raise ValueError('References must be positive integer milliseconds and microseconds')
        if pair['tool_us'] > pair['answer_ms'] * 1000 + 500:
            raise ValueError('Tool reference exceeds the delivery reference')


def measurements(record, scope):
    times = record['timing_ms']
    limit = times['answer_ready'] or times.get('session_end')
    # Only archived millisecond-only attempts need the rounded fallback.
    limit_us = limit * 1000 if limit else None
    if 'answer_ready_us' in record and record['answer_ready_us'] is not None:
        limit_us = record['answer_ready_us']
        if type(limit_us) is not int or limit_us <= 0 or (limit_us + 500) // 1000 != times['answer_ready']:
            raise ValueError('Inconsistent delivery clock')
    trace = record.get('tool_timing')
    if limit is None:
        # Missing delivery excludes a successful pair. Do not score an unbounded trace.
        trace = None
    duration = timing.total_us(trace, scope, limit_us)
    counts = record.get('diagnostics')
    if counts is not None:
        if (not isinstance(counts, dict) or set(counts) != set(diagnostics.KEYS)
                or any(x is not None and (type(x) is not int or x < 0) for x in counts.values())):
            raise ValueError('Invalid diagnostic counters')
        for num, den, _ in RATES:
            if counts[num] is not None and counts[den] is not None and counts[num] > counts[den]:
                raise ValueError('Diagnostic numerator exceeds denominator')
    if trace:
        if scope == 'tool_process':
            expected = record.get('operations', {}).get('tool_calls')
        else:
            expected = (counts or {}).get('core_calls' if scope == 'host_core' else 'calls')
        if type(expected) is not int or len(trace['calls']) != expected:
            raise ValueError('Incomplete tool trace')
        first = times.get('first_tool')
        if (scope != 'host_core' and first is not None
                and min(c['start_us'] for c in trace['calls']) < first * 1000 - 500):
            raise ValueError('Execution before the first tool event')
    return dict(tool_us=duration, diagnostics=counts)


def exponential(success, elapsed, reference):
    if not success:
        return 0
    return None if elapsed is None else 60 + 40 * 2 ** (-elapsed / reference)


def points(row, ref):
    task = ref['tasks'][row['task_id']]
    return dict(score=exponential(row['success'], row['timing_ms']['answer_ready'], task['answer_ms']),
                tool_score=exponential(row['success'], row['tool_us'], task['tool_us']))


RATES = [('ax_unavailable', 'ax_total', 'AX 不可用'),
         ('unstable', 'stability_total', '未判稳'),
         ('guard_rejections', 'guard_total', '前置校验拦截'),
         ('repeated_observes', 'repeat_total', '复看时 AX 相同')]


def diagnostic_lines(info):
    counts = info['diagnostics']
    if not counts:
        return ['诊断数据缺失']
    lines = []
    for key, label in [('calls', '已执行工具调用'), ('core_calls', '核心请求'), ('actions', '动作请求'),
                       ('observations', '独立观察'), ('extra_observes', '额外观察'),
                       ('approval_rejections', '审批拒绝')]:
        n = counts[key]
        if n is not None:
            lines.append(f'{label} {n} 次（每题 {n / info["n"]:.2f}）')
    for num, den, label in RATES:
        n, d = counts[num], counts[den]
        lines.append(f'{label} {n}/{d}（{n/d:.1%}）' if d and n is not None else f'{label} —')
    return lines


def average(values):
    values = list(values)
    return mean(values) if values and None not in values else None


def summarize(rows, policy, complete):
    """Average repeats first. No redistribution for a missing task or tool measurement."""
    info = {'n': len(rows), 'tasks': {}, 'app': {}, 'dimensions': {}, 'task_equal': {}, 'app_equal': {}}
    counts = [r['diagnostics'] for r in rows]
    info['diagnostics'] = diagnostics.aggregate(counts) if all(counts) else None
    info['missing_tool'] = [r['attempt_id'] for r in rows if r['tool_score'] is None]
    for key in ('score', 'tool_score'):
        for t in sorted({r['task_id'] for r in rows}):
            info['tasks'].setdefault(t, {})[key] = average(r[key] for r in rows if r['task_id'] == t)
        tasks = info['tasks']
        for app in sorted({r['app'] for r in rows}):
            ids = sorted({r['task_id'] for r in rows if r['app'] == app})
            info['app'].setdefault(app, {})[key] = average(tasks[t][key] for t in ids)
        info['app_equal'][key] = average(v[key] for v in info['app'].values())
        info['task_equal'][key] = average(v[key] for v in tasks.values())
        for name, ids in policy['dimensions'].items():
            info['dimensions'].setdefault(name, {})[key] = average(tasks.get(t, {}).get(key) for t in ids)
        info[key] = None
        if complete:
            info[key] = (info['task_equal'][key] if policy['method'] == 'task_equal'
                         else average(v[key] for v in info['dimensions'].values()))
    return info
