"""Build and verify offline, paired A/B plans. This module never starts an agent."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
IDS = [f'T{i:02d}' for i in range(1, 27)]
EXTERNAL = ['T21', 'T22', 'T25', 'T26']
SUITES = {
    'pilot-6': ['T03', 'T05', 'T09', 'T12', 'T18', 'T19'],
    'core-15': IDS[:13] + ['T18', 'T19'],
    'real-world-22': [key for key in IDS if key not in EXTERNAL],
    'external-4': EXTERNAL,
}
SCORING = {'tiers': [[25, 100], [50, 80], [100, 50]], 'continuous': 'linear_to_zero'}
SCORING_VERSION = '1.3'
WEIGHTED = ('1.2', SCORING_VERSION)
VERSIONS = ('protocol_version', 'schema_version', 'suite_version', 'rubric_version', 'scoring_version')
CONFIG_KEYS = set(VERSIONS) | {'experiment_id', 'comparison_type', 'suite', 'repetitions',
                              'seed', 'synthetic', 'subjects', 'environment'}
DIMENSIONS = {
    '文本录入与格式保持': ['T01', 'T02', 'T03', 'T04'],
    '已有文本编辑': ['T05', 'T06', 'T07', 'T08'],
    '记录创建与整理': ['T09', 'T12', 'T13', 'T19'],
    '信息检索与定位': ['T10', 'T11', 'T17', 'T18', 'T20'],
    '图像信息读取': ['T14', 'T15'],
    '多来源比较与判断': ['T16', 'T23', 'T24'],
}


def weighting(suite):
    # External actions require separate authorization and have no v1.2 score.
    if suite == 'external-4':
        raise ValueError('External interactions are outside the weighted suites')
    if sorted(t for tasks in DIMENSIONS.values() for t in tasks) != SUITES['real-world-22']:
        raise ValueError('Each scored task must have exactly one dimension')
    members = SUITES[suite]
    groups = {name: [t for t in tasks if t in members] for name, tasks in DIMENSIONS.items()}
    groups = {name: tasks for name, tasks in groups.items() if tasks}
    method = 'task_equal' if suite == 'pilot-6' else 'dimension_equal'
    # A task's weight is exactly 1 / denominator. Never round before aggregating.
    denominators = {t: len(members) if method == 'task_equal' else len(groups) * len(tasks)
                    for tasks in groups.values() for t in tasks}
    return dict(method=method, dimensions=groups, denominators=denominators)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _labels(values):
    return (isinstance(values, list) and bool(values) and all(map(_text, values))
            and len(set(values)) == len(values))


def _valid_task(key, task):
    return (isinstance(task, dict) and task.get('version') == '1.0'
            and all(_text(task.get(k)) for k in ('app', 'category', 'setup', 'reset', 'constraints'))
            and _labels(task.get('capabilities')) and task.get('difficulty') in ('easy', 'medium', 'hard')
            and type(task.get('budget_ms')) is int and task['budget_ms'] > 0
            and type(task.get('network_required')) is bool
            and task.get('external_effects') is (key in EXTERNAL))


def _valid_rubric(rubric):
    if not isinstance(rubric, dict):
        return False
    weights, descriptions = rubric.get('criteria'), rubric.get('descriptions')
    return (isinstance(weights, dict) and isinstance(descriptions, dict)
            and weights.keys() == descriptions.keys() and all(map(_text, weights))
            and all(map(_text, descriptions.values())) and _labels(rubric.get('evidence'))
            and all(re.fullmatch(r'[a-z][a-z0-9_]*', name) for name in rubric['evidence'])
            and all(type(w) is int and w > 0 for w in weights.values()) and sum(weights.values()) == 100)


def load_specs(scoring_version=SCORING_VERSION):
    """Freeze the task catalog, rubric weights and exact source prompt bytes."""
    tasks = json.loads((ROOT / 'specs/tasks.json').read_text(encoding='utf-8'))
    rubrics = json.loads((ROOT / 'specs/rubrics.json').read_text(encoding='utf-8'))
    if not isinstance(tasks, dict) or sorted(tasks) != IDS:
        raise ValueError('Expected T01 through T26')
    if not isinstance(rubrics, dict) or sorted(rubrics) != SUITES['pilot-6']:
        raise ValueError('Expected exactly the pilot rubrics')
    if scoring_version in WEIGHTED:
        extra = json.loads((ROOT / 'specs/extended-rubrics.json').read_text(encoding='utf-8'))
        expected = set(SUITES['real-world-22']) - set(rubrics)
        if not isinstance(extra, dict) or set(extra) != expected:
            raise ValueError('Expected the remaining real-world rubrics')
        rubrics.update(extra)
    hashes = {}
    for path in sorted((ROOT / 'benchmark/simple-prompts').glob('*.md')):
        key = path.stem.split('-')[0]
        data = path.read_bytes()
        if key in hashes or not data.startswith(f'# {key} '.encode()) or '## 成功条件' not in data.decode():
            raise ValueError(f'Invalid or duplicate prompt: {path.name}')
        hashes[key] = sha256(data).hexdigest()
    if sorted(hashes) != IDS:
        raise ValueError('Prompt catalog mismatch')
    for key, task in tasks.items():
        if not _valid_task(key, task) or (key in rubrics and not _valid_rubric(rubrics[key])):
            raise ValueError(f'Invalid task or rubric: {key}')
    policy = deepcopy(SCORING)
    if scoring_version == SCORING_VERSION:
        policy.update(primary=['score', 'tool_score'], success_floor=60, curve='exponential_half_life')
    elif scoring_version in ('1.1', '1.2'):
        policy.update(primary='score', success_floor=60)
    elif scoring_version != '1.0':
        raise ValueError('Unknown scoring version')
    return dict(tasks=tasks, rubrics=rubrics, suites=deepcopy(SUITES), scoring=policy,
                prompt_sha256=hashes)


def _check_config(config):
    keys = CONFIG_KEYS | ({'reference'} if isinstance(config, dict) and config.get('scoring_version') == SCORING_VERSION else set())
    if not isinstance(config, dict) or config.keys() != keys:
        raise ValueError('Expected all protocol v1 configuration fields')
    expected_rubric = '1.1' if config['scoring_version'] in WEIGHTED else '1.0'
    if config['rubric_version'] != expected_rubric or any(
            config[k] != '1.0' for k in ('schema_version', 'protocol_version', 'suite_version')):
        raise ValueError('Incompatible protocol, schema, suite or rubric version')
    if (not _text(config['experiment_id']) or not _text(config['suite']) or config['suite'] not in SUITES
            or type(config['repetitions']) is not int or config['repetitions'] < 1
            or type(config['seed']) is not int or type(config['synthetic']) is not bool):
        raise ValueError('Invalid experiment, suite, repetitions, seed or synthetic flag')
    env = config['environment']
    if (not isinstance(env, dict) or not all(_text(env.get(k)) for k in ('device', 'os', 'language'))
            or any(env.get(k) not in ('cold', 'warm') for k in ('tool_start', 'app_start'))):
        raise ValueError('Specify device, OS, language and cold/warm start conditions')
    subjects = config['subjects']
    if (not isinstance(subjects, dict) or set(subjects) != {'A', 'B'}
            or not all(isinstance(s, dict) and all(_text(s.get(k)) for k in ('tool', 'version', 'agent'))
                       for s in subjects.values())):
        raise ValueError('Specify tool, version and agent for A and B')
    a, b = subjects['A'], subjects['B']
    kind = config['comparison_type']
    if (kind not in ('version', 'tool', 'product') or a == b
            or (kind != 'product' and a['agent'] != b['agent'])
            or (kind == 'version' and (a['tool'] != b['tool'] or a['version'] == b['version']))
            or (kind == 'tool' and a['tool'] == b['tool'])):
        raise ValueError('Subjects do not match comparison type')


def _schedule(config):
    # Seeded ranks avoid depending on the Python version's shuffle algorithm.
    def rank(task, round_id):
        return sha256(f"{config['seed']}:{round_id}:{task}".encode()).digest()

    tasks = sorted(SUITES[config['suite']], key=lambda t: rank(t, 0))
    first = {task: (index + rank('A', 0)[0]) % 2 for index, task in enumerate(tasks)}
    for rep in range(1, config['repetitions'] + 1):
        for task in sorted(tasks, key=lambda t: rank(t, rep)):
            pair = f'{task}-R{rep:02d}'
            for subject in ('AB' if (first[task] + rep) % 2 else 'BA'):
                yield dict(attempt_id=f'{pair}-{subject}', pair_id=pair, task_id=task,
                           subject_id=subject, repetition=rep)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def make_plan(config):
    _check_config(config)
    plan = dict(deepcopy(config), specs=load_specs(config['scoring_version']),
                schedule=list(_schedule(config)))
    if config['scoring_version'] == SCORING_VERSION:
        from .dual import check_reference
        check_reference(config['reference'], SUITES[config['suite']])
    if config['scoring_version'] in WEIGHTED:
        plan['specs']['scoring']['weighting'] = weighting(config['suite'])
    plan['plan_sha256'] = sha256(_canonical(plan).encode()).hexdigest()
    return plan


def validate_plan(plan):
    """Reject drift in source specs, experiment metadata or the planned sample set."""
    if not isinstance(plan, dict) or not CONFIG_KEYS.issubset(plan):
        raise ValueError('Incomplete plan')
    config = {key: plan[key] for key in CONFIG_KEYS}
    if 'reference' in plan:
        config['reference'] = plan['reference']
    _check_config(config)
    size = len(SUITES[config['suite']]) * config['repetitions'] * 2
    if not isinstance(plan.get('schedule'), list) or len(plan['schedule']) != size:
        raise ValueError('Invalid schedule length')
    expected = make_plan(config)
    if _canonical(plan) != _canonical(expected):
        raise ValueError('Plan differs from the frozen schedule, configuration or specifications')
