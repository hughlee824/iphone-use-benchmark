"""Render derived files in a fresh directory. Never edit raw records."""
from .evidence import save
from .results import load_run
from .scoring import compare


def fmt(value, digits=2):
    return '—' if value is None else f'{value:.{digits}f}'


def times(t):
    return '—' if not t['n'] else f"{t['p50_ms']/1000:g} / {t['p95_ms']/1000:g}"


def render(summary):
    s = summary
    label = '模拟数据 · 不代表真实产品性能' if s['synthetic'] else '离线复核'
    lines = [f"# {s['suite']} 评测对照 · {label}", '',
             f"计划摘要 `{s['plan_sha256']}` · 评分 v{s['scoring_version']}", '',
             f"有效 {s['valid_pairs']}/{s['planned_pairs']} 对，违规 {s['violations']} 次，"
             f"未确认 {s['uncertain']} 次。"]
    if not s['eligible']:
        lines += ['', '**仅供分析，不参与正式排名。**']
    for side, audit in s['audit'].items():
        subject = s['subject_identity'][side]
        lines += ['', f"{side}（{subject['tool']} · {subject['version']}）全部记录中确认独立成功 "
                  f"{audit['independent_successes']} 次。"]
        for key, label in [('violations', '违规'), ('uncertain', '未确认'), ('missing_delivery', '缺交付时间'),
                           ('unverified_runtime', '运行版本缺失或与计划不符')]:
            if audit.get(key):
                lines.append(f"- {label} · {', '.join(audit[key])}")
    if s['excluded']:
        lines += ['', '已排除的配对（双方同时移出统计）', '']
        lines += [f"- {k} · {', '.join(v)}" for k, v in s['excluded'].items()]
    if not s['subjects']:
        return '\n'.join(lines) + '\n'
    a, b = s['subjects']['A'], s['subjects']['B']
    lines += ['', '## 总览', '', '| 指标 | A | B | B − A |', '|---|---:|---:|---:|']

    def line(title, x, y, digits=2):
        delta = '—' if x is None or y is None else f'{y-x:+.{digits}f}'
        lines.append(f'| {title} | {fmt(x, digits)} | {fmt(y, digits)} | {delta} |')

    policy = s.get('weighting')
    ref = s.get('reference')
    if ref:
        line('**端到端体验分**', a['score'], b['score'], 3)
        line('**工具执行分**', a['tool_score'], b['tool_score'], 3)
        for metric, name in [('task_equal', '任务等权'), ('app_equal', 'App 等权')]:
            if metric == 'task_equal' and policy['method'] == 'task_equal' and not s['excluded']:
                continue
            for key, label in [('score', '体验'), ('tool_score', '工具')]:
                line(f'{name} · {label}', a[metric][key], b[metric][key], 3)
    elif policy:
        method = '任务等权' if policy['method'] == 'task_equal' else '能力等权'
        line('**主分 · ' + method + '**', a['score'], b['score'])
        if policy['method'] != 'task_equal':
            line('辅助 · 任务等权', a['task_equal']['score'], b['task_equal']['score'])
        line('辅助 · App 等权', a['app_equal']['score'], b['app_equal']['score'])
    else:
        if 'success_floor' in s:
            for field, title in [('app_equal', 'App 等权'), ('task_equal', '任务等权')]:
                line('60+40 · ' + title, a[field]['score'], b[field]['score'])
        for field, title in [('app_equal', 'App 等权'), ('task_equal', '任务等权')]:
            for metric, name in [('tier', '三档'), ('continuous', '连续')]:
                line(name + ' · ' + title, a[field][metric], b[field][metric])
    for field, title in [('successes', '独立成功'), ('timely', '限时成功'), ('assisted', '人工介入')]:
        line(f"{title}（共 {a['n']} 次）", a[field], b[field], 0)
    line('独立成功率 (%)', 100 * a['success_rate'], 100 * b['success_rate'])
    line('限时成功率 (%)', 100 * a['timely_rate'], 100 * b['timely_rate'])
    line('宣称成功中错误的比例 (%)', *[100 * r['false_success_rate'] if r['claims'] else None
                                      for r in (a, b)])
    line('三次全成功的任务比例 (%)', *[100 * r['pass3'] if r['pass3'] is not None else None for r in (a, b)])
    for key, title in [('quality', '质量均分'), ('tokens_per_success', '每成功任务 token'),
                       ('cost_per_success_usd', '每成功任务 USD')]:
        line(title, a[key], b[key], 4 if 'usd' in key else 2)
    p = s['paired']
    lines += ['', '## 双方均成功的配对', '',
              f"共 {p['A']['n']} 对，覆盖 {p['task_count']} 题。P50 / P95（秒）为 A {times(p['A'])}，B {times(p['B'])}。",
              '', f"逐对节省时间的中位数为 {fmt(p['median_saved_ms'], 1)} ms（正值表示 B 更快）。"]
    if p['exploratory_ci95_ms']:
        low, high = p['exploratory_ci95_ms']
        lines += [f'按任务重采样的探索性 95% 区间为 [{low:g}, {high:g}] ms。']
    if ref:
        from .dual import diagnostic_lines
        method = '任务等权' if policy['method'] == 'task_equal' else '能力等权'
        lines += ['', f"两项主分均按{method}汇总，参照 {ref['id']}，工具边界 {ref['scope']}。",
                  '成功按 60 + 40 × 2^(−耗时 / 该题参照) 计算，失败计零。限时成功另按原预算统计。']
        for name, subject in [('A', a), ('B', b)]:
            if subject['missing_tool']:
                lines.append(f"- {name} 缺工具计时，工具主分留空 · " + ', '.join(subject['missing_tool']))
            lines += ['', f'## {name} 辅助诊断', ''] + ['- ' + x for x in diagnostic_lines(subject)]
        if s['excluded']:
            lines += ['', '有缺样，主分留空。分项仅覆盖有效配对。']
        for field, title in [('dimensions', '能力'), ('app', 'App'), ('tasks', '任务')]:
            lines += ['', f'## {title}分项', '', f'| {title} | 指标 | A | B | B − A |',
                      '|---|---|---:|---:|---:|']
            for tag, x in a[field].items():
                y = b[field][tag]
                for key, label in [('score', '体验'), ('tool_score', '工具')]:
                    line(f'{tag} | {label}', x[key], y[key], 3)
        return '\n'.join(lines) + '\n'
    if policy:
        lines += ['', '## 能力分项', '',
                  '每题先平均各轮的 60+40 分。独立成功保留 60 分，按剩余预算比例加 0–40 分。失败为零。']
        if not s['complete']:
            lines += ['', '**样本不完整，主分留空。以下辅助统计仅覆盖有效配对，未重新分配主分权重。**']
        lines += ['', '| 能力 | 题数 | 主分权重 | A | B | B − A |', '|---|---:|---:|---:|---:|---:|']
        for name, ids in policy['dimensions'].items():
            weight = sum(1 / policy['denominators'][t] for t in ids)
            line(f'{name} | {len(ids)} | {weight:.2%}', a['dimensions'][name], b['dimensions'][name])
        if policy['method'] == 'task_equal':
            lines += ['', 'Pilot 6 的主分就是任务等权分，各能力分项只用于诊断。']
        lines += ['', '## App 分项', '', '同一 App 内各题等权。App 分项不参与主分的二次加权。', '',
                  '| App | A | B | B − A |', '|---|---:|---:|---:|']
        for app, x in a['app'].items():
            line(app, x['score'], b['app'][app]['score'])
        lines += ['', '## 逐题结果', '', '时间只统计各自独立成功的样本，得分包含失败。', '',
                  '| 题目 | 权重 | 成功次数 A → B | P50 / P95 秒 A → B | A | B | B − A |',
                  '|---|---:|---:|---:|---:|---:|---:|']
        for task, denominator in sorted(policy['denominators'].items()):
            if task not in a['tasks']:
                lines.append(f'| {task} | 1/{denominator} | 缺样 | — | — | — | — |')
                continue
            x, y = a['tasks'][task], b['tasks'][task]
            label = (f"{task} | 1/{denominator} | {x['successes']}/{x['n']} → {y['successes']}/{y['n']} | "
                     f"{times(x['delivery'])} → {times(y['delivery'])}")
            line(label, x['score'], y['score'])
        lines += ['', '各任务集单独比较。小样本 P95 接近最大值，不能据此判断真实长尾。']
        return '\n'.join(lines) + '\n'
    # Reproduce the original reports for archived v1.0 and v1.1 plans.
    lines += ['', f"在双方均按时成功且耗时不同的 {p['different_on_time_pairs']} 对中，"
              f"三档同分 {p['ties']['tier']} 对，连续同分 {p['ties']['continuous']} 对。"]
    if 'closest_pair' in p:
        example = p['closest_pair']
        lines += ['', f"其中耗时最接近的 {example['pair_id']} 从 {example['a_ms']} ms 变为 "
                  f"{example['b_ms']} ms。三档变化 {example['tier_delta']:+.2f} 分，"
                  f"连续变化 {example['continuous_delta']:+.6f} 分。"]
    if 'success_floor' in s:
        lines += ['', '## 60+40 逐题分数', '',
                  '独立成功得 60 分，再按剩余预算比例加 0–40 分。迟到成功保留 60 分，失败为零。'
                  '以下逐题均分包含所有有效尝试。汇总权重尚未定案。', '',
                  '| 任务 | A | B | B − A |', '|---|---:|---:|---:|']
        for task, x in a['tasks'].items():
            line(task, x['score'], b['tasks'][task]['score'])
    lines += ['', '## 逐题结果', '', '各列均为 A → B。时长仅统计各自成功样本，评分含失败。', '',
              '| 任务 | 成功次数 | P50 / P95（秒） | 三档 | 连续 |',
              '|---|---:|---:|---:|---:|']
    for task, x in a['tasks'].items():
        y = b['tasks'][task]
        lines.append(f"| {task} | {x['successes']}/{x['n']} → {y['successes']}/{y['n']} | "
                     f"{times(x['delivery'])} → {times(y['delivery'])} | "
                     f"{x['tier']:.2f} → {y['tier']:.2f} | {x['continuous']:.4f} → {y['continuous']:.4f} |")
    if 'success_floor' in s:
        lines += ['', '## 60+40 各 App 得分', '', '| App | A | B | B − A |', '|---|---:|---:|---:|']
        for app, x in a['app'].items():
            line(app, x['score'], b['app'][app]['score'])
    lines += ['', '## App 得分与权重', '', '| App | 三档 A → B | 连续 A → B |',
              '|---|---:|---:|']
    for app, x in a['app'].items():
        y = b['app'][app]
        lines.append(f"| {app} | {x['tier']:.2f} → {y['tier']:.2f} | "
                     f"{x['continuous']:.2f} → {y['continuous']:.2f} |")
    lines += ['', 'App 等权先计算每题均分，再计算各 App 均分。任务等权直接平均每题得分。',
              '', '三档按预算的 25%、50%、100% 给 100、80、50 分。连续分按剩余预算比例计算。',
              '两种规则对失败或超预算均给零分。小样本的 P95 接近最大值，不能据此判断真实长尾。']
    if 'success_floor' in s:
        lines[-1] = '三档和原连续分仅供历史对照，对失败或超预算均给零分。小样本 P95 接近最大值。'
    return '\n'.join(lines) + '\n'


def write_report(root, output):
    if any(output.resolve().is_relative_to((root / d).resolve()) for d in ('attempts', 'evaluations')):
        raise ValueError('Choose a report directory outside the source records')
    plan, rows = load_run(root)
    summary, included = compare(plan, rows)
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    save(output / 'summary.json', summary)
    comparison = dict(plan_sha256=plan['plan_sha256'], synthetic=plan['synthetic'],
                      attempts=included, excluded=summary['excluded'])
    if 'weighting' in summary:
        comparison.update(weighting=summary['weighting'], scoring_version=plan['scoring_version'])
    save(output / 'comparison.json', comparison)
    (output / 'report.md').write_text(render(summary), encoding='utf-8')
    return summary
