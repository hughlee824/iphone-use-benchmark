"""Read a single reviewed Pilot batch. This never creates a fictitious A/B opponent."""
from collections import defaultdict
import csv
import re
from statistics import stdev

from . import capture, diagnostics, dual, timing
from .evidence import save
from .plan import SUITES, SCORING_VERSION, weighting, load_specs
from .results import read_json, require, sha


def _csv(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        yield from csv.DictReader(stream)


def _log(folder, session, scope, recorded):
    ready, ready_us, counts = capture.event_metrics(folder, session)
    require(ready is not None, 'No unique answer in event log')
    path = folder / 'telemetry.json'
    stored = scope == 'mcp_service' and path.is_file()
    if scope == 'host_core':
        # Bind the archived host sequence to this exact attempt's serial MCP stream.
        tools = list(capture.outer_calls(folder, session))
        require(tools and len(tools) == len(recorded), 'Incomplete historical trace')
        for (start, end, item), call in zip(tools, recorded):
            require(item['tool'].replace('_', '-') == call['tool']
                    and abs(end-start-float(call['outer_s'])*1e6) <= 1
                    and (call['match'] == 'rejected') == diagnostics.approval_rejected(item),
                    'Historical call does not match the runner')
            if call['match'] in ('request', 'observation'):
                require(item.get('result') is not None, 'Missing host receipt')
                require(end <= ready_us, 'Host call after delivery')
        connection = diagnostics._receipt(tools[0][2].get('result')).get('result') or {}
        borrowed = (connection.get('reused') is True
                    and (connection.get('lifecycle') or {}).get('ownership') == 'borrowed')
        trace = timing.historical(recorded, borrowed=borrowed)
    else:
        sample = read_json(path) if stored else capture.capture(folder, session)
        require(sample['answer_ready_ms'] == ready and sample['diagnostics'] == counts,
                'Telemetry disagrees with event log')
        precise = sample.get('answer_ready_us', ready_us)
        require(type(precise) is int and precise == ready_us, 'Delivery clock disagrees with event log')
        trace = sample['tool_timing']
        if stored:
            # Stored telemetry must belong to this session, not another task of equal length.
            require(sample.get('session_id') == session, 'Wrong telemetry session')
    record = dict(timing_ms={'answer_ready': ready}, answer_ready_us=ready_us, diagnostics=counts, tool_timing=trace)
    facts = dual.measurements(record, scope)
    if scope == 'mcp_service':
        # Rebuild from events even for old recordings. Never trust a stored summary.
        if stored and trace:
            facts['mcp_breakdown'] = capture.mcp_breakdown(folder, session, trace, ready_us)
        elif not stored:
            facts['mcp_breakdown'] = sample['mcp_breakdown']
        else:
            facts['mcp_breakdown'] = capture.outer_breakdown(folder, session, ready_us)
    return record['timing_ms'], facts


def load(root, reference):
    tasks = SUITES['pilot-6']
    dual.check_reference(reference, tasks)
    require(reference['scope'] in ('host_core', 'mcp_service'), 'Expected a Pilot log timing scope')
    catalog = load_specs()['tasks']
    calls = defaultdict(list)
    if reference['scope'] == 'host_core':
        for c in _csv(root / 'reports/tool-timing/calls.csv'):
            calls[c['round'], c['task']].append(c)
    seen, sessions, prompts, rows = set(), set(), {}, []
    identity = None
    for result in _csv(root / 'reports/results.csv'):
        r, t = result['round'], result['task']
        require(t in tasks and r.isascii() and r.isdecimal() and str(int(r)) == r and int(r) > 0
                and (r, t) not in seen and result['verified_success'] in ('0', '1'), 'Bad review key or verdict')
        seen.add((r, t))
        folder, = (root / ('R' + r)).glob(t + '-*')
        session = read_json(folder / 'session.json')
        sid = session['session_id']
        require(isinstance(sid, str) and sid and sid not in sessions and session['status'] == 'session_completed'
                and session['continue_batch'] is True and session['agent_report']['handoff'] == 'safe',
                'Reused or unsafe session')
        sessions.add(sid)
        fingerprint = sha(folder / 'prompt.txt')
        require(prompts.setdefault(t, fingerprint) == fingerprint == session['prompt_sha256'], 'Prompt drift')
        agent = session['agent_report']
        current = dict(model=session['model_requested'], effort=session['effort_requested'],
                       cli=agent.get('cli_version'), plugin=agent.get('plugin_version'), mode=agent['mode'],
                       cli_sha256=agent.get('cli_sha256'))
        if 'runtime_identity' in session:
            runtime = session['runtime_identity']
            plugin = runtime.get('plugin') or {}
            current.update(cli=runtime.get('cli_version'), cli_sha256=runtime.get('cli_sha256'),
                           plugin=plugin.get('version'), plugin_sha256=plugin.get('sha256'))
        require(current['mode'] in ('standard', 'runner'), 'Unknown control mode')
        for name in ('cli_sha256', 'plugin_sha256'):
            if name in current:
                require(isinstance(current[name], str) and re.fullmatch(r'[a-fA-F0-9]{64}', current[name]),
                        'Missing or mixed benchmark subjects: invalid digest')
        if identity is None:
            identity = current
        require(current == identity and all(isinstance(v, str) and v.strip() and v != 'unknown'
                                            for v in current.values()), 'Missing or mixed benchmark subjects')
        times, facts = _log(folder, sid, reference['scope'], calls.pop((r, t), []))
        require(times['answer_ready'] == round(float(result['answer_s']) * 1000), 'Delivery mismatch')
        row = dict(task_id=t, attempt_id=f'{t}-R{int(r):02d}', repetition=int(r),
                   app=catalog[t]['app'], success=result['verified_success'] == '1', timing_ms=times, **facts)
        row.update(dual.points(row, reference))
        rows.append(row)
    n = len(rows) // len(tasks)
    recorded = {p.name for p in root.glob('R[0-9]*') if p.is_dir() and p.name[1:].isdigit()}
    require(recorded == {f'R{i+1}' for i in range(n)}, 'Unreviewed or missing round directories')
    require(n and seen == {(str(i+1), t) for i in range(n) for t in tasks} and not calls,
            'Incomplete or extra Pilot rounds')
    return rows, identity


def render(s):
    meta = s['identity']
    info = s['summary']
    lines = ['# Pilot 6 · 真机日志回放', '',
             f"iphone-use {meta['cli']} · {meta['model']} · {meta['effort']} · {meta['mode']}",
             f"CLI SHA-256 `{meta['cli_sha256']}` · 插件 {meta['plugin']} "
             f"SHA-256 `{meta.get('plugin_sha256', '旧记录未采集')}`",
             '', f"评分 v{s['scoring_version']} · {s['reference']['scope']} · {s['reference']['id']}",
             '', '采用既有业务复核结果。每题分别按冻结参照计算体验分和工具分，六题等权。仅用于重复性分析。',
             '', '| 轮次 | 独立成功 | 体验分 | 工具分 | 交付合计（秒） | 工具合计（秒） |',
             '|---|---:|---:|---:|---:|---:|']
    def f(x):
        return '—' if x is None else f'{x:.3f}'
    for i, v in enumerate(s['rounds'], 1):
        lines.append(f"| {i} | {v['successes']}/6 | {f(v['score'])} | {f(v['tool_score'])} | "
                     f"{f(v['answer_s'])} | {f(v['tool_s'])} |")
    lines += [f"| 平均 | — | {f(info['score'])} | {f(info['tool_score'])} | — | — |",
              f"| 样本标准差 | — | {f(s['sd']['score'])} | {f(s['sd']['tool_score'])} | — | — |",
              '', '## 辅助诊断', ''] + ['- ' + x for x in dual.diagnostic_lines(info)]
    if s['reference']['scope'] == 'mcp_service':
        lines += ['', '| 轮次 | 已执行调用的服务外耗时（秒） | 被拒请求耗时（秒） |',
                  '|---|---:|---:|']
        for i, v in enumerate(s['rounds'], 1):
            lines.append(f"| {i} | {f(v['outside_service_s'])} | {f(v['rejected_outer_s'])} |")
        lines += ['', '服务外耗时包括审批、排队和传输等开销，无法单独确定审批耗时。被拒请求另计。']
    lines += ['', 'AX 文本相同只说明可比的结构化内容相同。不能推断截图相同或核验多余。',
              '', '## 逐题结果', '', '| 题号 | 体验分 | 工具分 | 交付参照（秒） | 工具参照（秒） |',
              '|---|---:|---:|---:|---:|']
    for task, v in info['tasks'].items():
        ref = s['reference']['tasks'][task]
        lines.append(f"| {task} | {f(v['score'])} | {f(v['tool_score'])} | "
                     f"{ref['answer_ms']/1000:.3f} | {ref['tool_us']/1e6:.3f} |")
    if info['missing_tool']:
        lines += ['', '缺工具计时 · ' + ', '.join(info['missing_tool'])]
    return '\n'.join(lines) + '\n'


def replay(root, ref_file, output):
    ref = read_json(ref_file)
    if output.resolve().is_relative_to(root.resolve()):
        raise ValueError('Keep replay output outside the source batch')
    rows, identity = load(root, ref)
    policy = weighting('pilot-6')
    batches = []
    for rep in sorted({r['repetition'] for r in rows}):
        batch = [r for r in rows if r['repetition'] == rep]
        stats = dual.summarize(batch, policy, True)
        tool = [r['tool_us'] for r in batch]
        batches.append(dict(score=stats['score'], tool_score=stats['tool_score'],
                            successes=sum(r['success'] for r in batch),
                            answer_s=sum(r['timing_ms']['answer_ready'] for r in batch)/1000,
                            tool_s=sum(tool)/1e6 if None not in tool else None))
        if ref['scope'] == 'mcp_service':
            for key in ('outside_service', 'rejected_outer'):
                values = [(r['mcp_breakdown'] or {}).get(key + '_us') for r in batch]
                batches[-1][key + '_s'] = sum(values)/1e6 if None not in values else None
    info = dual.summarize(rows, policy, True)
    sd = {k: stdev(r[k] for r in batches) if len(batches) > 1 and info[k] is not None else None
          for k in ('score', 'tool_score')}
    s = dict(reference=ref, reference_sha256=sha(ref_file), review_sha256=sha(root / 'reports/results.csv'),
             identity=identity, scoring_version=SCORING_VERSION, rounds=batches, summary=info, sd=sd,
             eligible=False, complete=not info['missing_tool'])
    output.mkdir(mode=0o700, parents=True)
    save(output / 'summary.json', s)
    save(output / 'attempts.json', rows)
    (output / 'report.md').write_text(render(s), encoding='utf-8')
    return s
