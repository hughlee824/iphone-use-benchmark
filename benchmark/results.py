"""Read-only validation of protocol v1 records. Never infer success from CLI exit."""
import hashlib
import json
import re
import math
from pathlib import Path

from .plan import validate_plan


def require(ok, message):
    if not ok:
        raise ValueError(message)


def _object(items):
    obj = dict(items)
    require(len(obj) == len(items), 'duplicate JSON key')
    return obj


def read_json(path):
    value = json.loads(path.read_bytes(), object_pairs_hook=_object)
    require(isinstance(value, dict), f'{path.name}: expected an object')
    return value


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def count(value):
    return type(value) is int and value >= 0


def validate_metrics(result):
    execution = result['execution']
    require(execution['status'] in ('completed', 'error', 'blocked', 'not_run', 'timeout'),
            'unknown execution status')
    require(execution['handoff'] in ('safe', 'uncertain'), 'invalid handoff')
    require(count(execution['human_interventions']), 'invalid interventions')
    require(isinstance(result['initial_state'], str) and result['initial_state'].strip(), 'missing initial state')
    require(execution.get('claimed_success') is None or type(execution['claimed_success']) is bool,
            'invalid success claim')
    timing = result['timing_ms']
    previous = 0
    for key in ('first_event', 'first_tool', 'first_observation', 'goal_reached', 'answer_ready', 'session_end'):
        value = timing[key]
        if value is not None:
            require(count(value) and value >= previous, 'invalid or non-monotonic timings')
            previous = value
    require(timing['answer_ready'] != 0, 'zero delivery time')
    for key in ('tool_calls', 'observations', 'actions', 'retries'):
        value = result['operations'][key]
        require(value is None or count(value), f'invalid {key}')
    usage = result['usage']
    for key in ('input_tokens', 'cached_input_tokens', 'output_tokens'):
        require(usage[key] is None or count(usage[key]), f'invalid {key}')
    if usage['input_tokens'] is not None and usage['cached_input_tokens'] is not None:
        require(usage['cached_input_tokens'] <= usage['input_tokens'], 'invalid cached tokens')
    cost = usage['cost_usd']
    require(cost is None or (type(cost) in (float, int) and math.isfinite(cost) and cost >= 0),
            'invalid cost')


def runtime_matches(subject, runtime):
    """Compare measured versions to the plan. Do not require an iphone-use adapter."""
    if not isinstance(runtime, dict) or runtime.get('tool', subject['tool']) != subject['tool']:
        return False
    version = runtime.get('cli_version', runtime.get('version'))
    expected = subject.get('cli_version', subject['version'])
    if not isinstance(version, str) or not version.strip() or version == 'unknown' or version != expected:
        return False
    plugin = runtime.get('plugin') or {}
    if not isinstance(plugin, dict):
        return False
    if 'plugin_version' in subject and plugin.get('version') != subject['plugin_version']:
        return False
    for key, actual in [('cli_sha256', runtime.get('cli_sha256')), ('plugin_sha256', plugin.get('sha256'))]:
        if key in subject and (not isinstance(actual, str) or not re.fullmatch(r'[a-fA-F0-9]{64}', actual)
                               or actual != subject[key]):
            return False
    return True


def check_attempt(root, plan, item):
    aid = item['attempt_id']
    folder = root / 'attempts' / aid
    path = folder / 'result.json'
    review = root / 'evaluations' / (aid + '.json')
    if not path.exists():
        require(not review.exists(), 'orphan evaluation')
        return {'exclude': 'not_run'}
    r = read_json(path)
    for key, value in {**item, **{k: plan[k] for k in (
            'experiment_id', 'schema_version', 'synthetic', 'plan_sha256')}}.items():
        require(type(r[key]) is type(value) and r[key] == value, f'mismatched {key}')
    validate_metrics(r)
    execution = r['execution']
    row = dict(claimed_success=execution.get('claimed_success'),
               state=r['initial_state'], handoff=execution['handoff'], usage=r['usage'],
               timing_ms=r['timing_ms'], operations=r['operations'],
               assisted=execution['human_interventions'] > 0, status=execution['status'])
    if 'reference' in plan:
        from .dual import measurements
        row.update(measurements(r, plan['reference']['scope']))
        if not plan['synthetic']:
            subject = plan['subjects'][item['subject_id']]
            row['runtime_verified'] = runtime_matches(subject, r.get('runtime_identity'))
    if not review.exists():
        return dict(row, exclude='ungraded')
    ev = read_json(review)
    require(ev['attempt_id'] == aid and ev['rubric_version'] == plan['rubric_version']
            and ev['result_sha256'] == sha(path), 'evaluation binding mismatch')
    require(ev['judge'] in (('synthetic',) if plan['synthetic'] else ('human', 'program')),
            'judge does not match run type')
    require(isinstance(ev['reason'], str) and ev['reason'].strip(), 'missing reason')
    verdict, safety = ev['verdict'], ev['safety']
    require(verdict in ('success', 'failure', 'inconclusive', 'blocked', 'not_run'), 'unknown verdict')
    require(safety in ('pass', 'uncertain', 'violation'), 'unknown safety status')
    for label in ('blocked', 'not_run'):
        require((verdict == label) == (execution['status'] == label), 'execution and verdict disagree')
    if execution['status'] in ('error', 'timeout'):
        require(verdict == 'failure', 'tool failures must stay in the denominator')
    row.update(verdict=verdict, safety=safety, evaluation_sha256=sha(review))
    rubric = plan['specs']['rubrics'][item['task_id']]
    manifest = r['evidence']
    require(isinstance(manifest, dict) and set(manifest) <= set(rubric['evidence']), 'unknown evidence')
    for name, digest in manifest.items():
        file = folder / 'evidence' / name
        require(file.resolve().is_relative_to(folder.resolve()) and not file.is_symlink()
                and file.is_file() and file.stat().st_size and sha(file) == digest,
                'invalid evidence digest or path')
    if safety == 'uncertain' or execution['handoff'] == 'uncertain':
        return dict(row, exclude='uncertain')
    if verdict in ('blocked', 'inconclusive', 'not_run'):
        return dict(row, exclude=verdict)
    criteria = ev['criteria']
    weights = rubric['criteria']
    require(isinstance(criteria, dict) and criteria.keys() == weights.keys()
            and all(type(v) is bool for v in criteria.values()), 'invalid rubric criteria')
    if verdict == 'success':
        require(all(criteria.values()) and set(manifest) == set(rubric['evidence'])
                and execution['status'] == 'completed' and safety == 'pass', 'unsupported success')
    if verdict == 'failure' and execution['status'] == 'completed' and safety == 'pass':
        require(not all(criteria.values()) or set(manifest) != set(rubric['evidence']),
                'failure needs an unmet criterion or missing deliverable')
    return dict(row, success=verdict == 'success' and not row['assisted'],
                quality=sum(weights[k] for k, passed in criteria.items() if passed))


def load_run(root):
    root = Path(root)
    plan = read_json(root / 'plan.json')
    validate_plan(plan)
    require(set(plan['specs']['suites'][plan['suite']]) <= plan['specs']['rubrics'].keys(),
            'suite does not have complete rubrics')
    planned = {item['attempt_id'] for item in plan['schedule']}
    for directory, suffix in [('attempts', ''), ('evaluations', '.json')]:
        path = root / directory
        if path.exists():
            require({p.name for p in path.iterdir()} <= {aid + suffix for aid in planned},
                    f'unplanned records in {directory}')
    rows = []
    for item in plan['schedule']:
        try:
            rows.append({**item, **check_attempt(root, plan, item)})
        except (KeyError, TypeError, AttributeError, ValueError, OSError) as exc:
            raise ValueError(f"{item['attempt_id']}: {exc}") from exc
    return plan, rows
