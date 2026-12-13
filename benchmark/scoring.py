"""Offline versioned scoring. No model, CLI, or device access."""
from collections import Counter, defaultdict
from math import ceil
from random import Random
from statistics import mean, median


def points(success, ms, budget, policy):
    if not success:
        return 0, 0
    tier = next((score for percent, score in policy['tiers'] if ms * 100 <= budget * percent), 0)
    return tier, 100 * max(0, budget - ms) / budget


def latency(times):
    values = sorted(times)
    return dict(n=len(values), p50_ms=median(values) if values else None,
                p95_ms=values[ceil(.95 * len(values)) - 1] if values else None)


def score(success, linear, floor):
    """Success retains the floor even after the deadline. Failure earns nothing."""
    return floor + (100 - floor) * linear / 100 if success else 0


def group(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[row[key]].append(row)
    return dict(sorted(groups.items()))


def metrics(rows):
    successful = [r for r in rows if r['success']]
    primary = {'score': mean(r['score'] for r in rows)} if 'score' in rows[0] else {}
    return dict(**primary, n=len(rows), successes=len(successful), timely=sum(r['timely'] for r in rows),
                assisted=sum(r['assisted'] for r in rows),
                tier=mean(r['tier'] for r in rows), continuous=mean(r['continuous'] for r in rows),
                quality=mean(r['quality'] for r in rows),
                delivery=latency([r['timing_ms']['answer_ready'] for r in successful]))


def by_subject(rows, repetitions):
    tasks = group(rows, 'task_id')
    details = {k: metrics(v) for k, v in tasks.items()}
    summary = metrics(rows)
    claims = [row for row in rows if row['claimed_success'] is True]
    summary['claims'] = len(claims)
    summary['false_success_rate'] = (sum(r['verdict'] == 'failure' for r in claims) / len(claims)
                                     if claims else None)
    for key in ('first_observation', 'goal_reached', 'session_end'):
        summary[key] = latency([r['timing_ms'][key] for r in rows if r['timing_ms'][key] is not None])
    summary['success_rate'] = summary['successes'] / summary['n']
    summary['timely_rate'] = summary['timely'] / summary['n']
    fields = ('score', 'tier', 'continuous') if 'score' in summary else ('tier', 'continuous')
    for dimension in ('app', 'category'):
        summary[dimension] = {}
        for key, members in group(rows, dimension).items():
            keys = sorted(group(members, 'task_id'))
            summary[dimension][key] = {m: mean(details[t][m] for t in keys)
                                       for m in (*fields, 'quality')}
    for label, groups in [('app_equal', summary['app']), ('task_equal', details)]:
        summary[label] = {m: mean(v[m] for v in groups.values()) for m in fields}
    n = summary['successes']
    summary['pass3'] = (sum(all(r['success'] for r in task) for task in tasks.values()) / len(tasks)
                        if repetitions == 3 and all(len(task) == 3 for task in tasks.values()) else None)
    usage = [row['usage'] for row in rows]
    summary['cost_per_success_usd'] = (sum(u['cost_usd'] for u in usage) / n
                                       if n and all(u['cost_usd'] is not None for u in usage) else None)
    summary['tokens_per_success'] = (sum(u['input_tokens'] + u['output_tokens'] for u in usage) / n
                                     if n and all(u['input_tokens'] is not None and
                                                  u['output_tokens'] is not None for u in usage) else None)
    summary['tasks'] = details
    return summary


def paired(rows, seed):
    pairs = [(a, b) for a, b in group(rows, 'pair_id').values() if a['success'] and b['success']]
    result = {side: latency([pair[i]['timing_ms']['answer_ready'] for pair in pairs])
              for i, side in enumerate('AB')}
    # Positive differences mean that B was faster. Resample tasks, preserving paired rounds.
    deltas = defaultdict(list)
    for a, b in pairs:
        deltas[a['task_id']].append(a['timing_ms']['answer_ready'] - b['timing_ms']['answer_ready'])
    values = list(deltas.values())
    result['median_saved_ms'] = median(x for task in values for x in task) if values else None
    result['task_count'] = len(values)
    # Only on-time successes with different durations can reveal an in-band blind spot.
    changed = [(a, b) for a, b in pairs if a['timely'] and b['timely']
               and a['timing_ms']['answer_ready'] != b['timing_ms']['answer_ready']]
    result['different_on_time_pairs'] = len(changed)
    result['ties'] = {name: sum(a[name] == b[name] for a, b in changed)
                      for name in ('tier', 'continuous')}
    result['exploratory_ci95_ms'] = None
    if len(values) >= 2:
        rng = Random(seed)
        samples = sorted(median(x for task in rng.choices(values, k=len(values)) for x in task)
                         for _ in range(2000))
        result['exploratory_ci95_ms'] = [samples[49], samples[1949]]
    if changed:
        a, b = min(changed, key=lambda pair: abs(pair[0]['timing_ms']['answer_ready']
                                               - pair[1]['timing_ms']['answer_ready']))
        result['closest_pair'] = dict(pair_id=a['pair_id'], a_ms=a['timing_ms']['answer_ready'],
                                      b_ms=b['timing_ms']['answer_ready'], tier_delta=b['tier']-a['tier'],
                                      continuous_delta=b['continuous']-a['continuous'])
    return result


def apply_weights(info, policy, complete):
    tasks = info['tasks']
    # The unweighted pooled mean is a diagnostic, never the headline score.
    info['attempt_mean'] = info.pop('score')
    info['dimensions'] = {}
    for name, ids in policy['dimensions'].items():
        available = [tasks[t]['score'] for t in ids if t in tasks]
        info['dimensions'][name] = mean(available) if len(available) == len(ids) else None
    info['score'] = None
    if complete:
        info['score'] = (info['task_equal']['score'] if policy['method'] == 'task_equal'
                         else mean(info['dimensions'].values()))


def compare(plan, rows):
    from . import dual
    specs = plan['specs']
    ref = plan.get('reference')
    pairs = group(rows, 'pair_id')
    included, excluded = [], {}
    for key, pair in pairs.items():
        a, b = sorted(pair, key=lambda r: r['subject_id'])
        reasons = [r['exclude'] for r in (a, b) if 'exclude' in r]
        if any(r.get('success') and r['timing_ms']['answer_ready'] is None for r in pair):
            reasons.append('missing_delivery')
        if reasons or a['state'] != b['state']:
            excluded[key] = reasons or ['initial_state_mismatch']
            continue
        task = specs['tasks'][a['task_id']]
        budget = task['budget_ms']
        for row in (a, b):
            ms = row['timing_ms']['answer_ready']
            tier, continuous = points(row['success'], ms, budget, specs['scoring'])
            primary = {}
            if ref:
                primary = dual.points(row, ref)
            elif 'success_floor' in specs['scoring']:
                primary['score'] = score(row['success'], continuous, specs['scoring']['success_floor'])
            included.append(dict(row, **primary, app=task['app'], category=task['category'], budget_ms=budget,
                                 tier=tier, continuous=continuous, timely=row['success'] and ms <= budget))
    audit = {}
    for side, attempts in group(rows, 'subject_id').items():
        audit[side] = dict(
            verdicts=dict(Counter(r.get('verdict', r.get('exclude')) for r in attempts)),
            violations=[r['attempt_id'] for r in attempts if r.get('safety') == 'violation'],
            uncertain=[r['attempt_id'] for r in attempts if 'uncertain' in (r.get('handoff'), r.get('safety'))],
            missing_delivery=[r['attempt_id'] for r in attempts if r.get('success')
                              and r['timing_ms']['answer_ready'] is None],
            independent_successes=sum(bool(r.get('success')) for r in attempts))
        if ref and not plan['synthetic']:
            audit[side]['unverified_runtime'] = [r['attempt_id'] for r in attempts
                                                 if not r.get('runtime_verified')]
    safety = Counter(r.get('safety', 'unknown') for r in rows)
    uncertain = sum(r.get('handoff') == 'uncertain' or r.get('safety') == 'uncertain' for r in rows)
    summary = dict(experiment_id=plan['experiment_id'], plan_sha256=plan['plan_sha256'],
                   audit=audit, comparison_type=plan['comparison_type'],
                   subject_identity=plan['subjects'], synthetic=plan['synthetic'], suite=plan['suite'], scoring_version=plan['scoring_version'],
                   planned_pairs=len(pairs), valid_pairs=len(pairs) - len(excluded), excluded=excluded,
                   violations=safety['violation'], uncertain=uncertain, complete=not excluded,
                   eligible=not (plan['synthetic'] or plan['suite'] == 'pilot-6' or excluded
                                 or safety['violation'] or uncertain),
                   outcomes=dict(Counter(r.get('verdict', r.get('exclude')) for r in rows)),
                   subjects={}, paired=paired(included, plan['seed']))
    if 'success_floor' in specs['scoring']:
        summary['success_floor'] = specs['scoring']['success_floor']
    policy = specs['scoring'].get('weighting')
    if policy:
        summary['weighting'] = policy
        summary['rubric_version'] = plan['rubric_version']
    if ref:
        summary['reference'] = ref
        if (any(r['tool_score'] is None for r in included)
                or any(a.get('unverified_runtime') for a in audit.values())):
            summary['eligible'] = False
            summary['complete'] = False
    for side, samples in group(included, 'subject_id').items():
        info = by_subject(samples, plan['repetitions'])
        if excluded:
            info['pass3'] = None
        if ref:
            data = dual.summarize(samples, policy, not excluded)
            for name in ('tasks', 'app'):
                for k, scores in data.pop(name).items():
                    info[name][k].update(scores)
            info.update(data)
        elif policy:
            apply_weights(info, policy, not excluded)
        summary['subjects'][side] = info
    return summary, included
