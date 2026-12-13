"""Deterministic offline suites. All evidence, token counts and costs are fictitious."""
import hashlib
import json
from pathlib import Path

from benchmark.evidence import save
from benchmark.plan import make_plan


FIXTURE = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures' / 'pilot.json'
DEMO_SUITES = ('pilot-6', 'core-15', 'real-world-22')


def create_demo(directory: Path, suite='pilot-6', *, dual=False):
    """Materialize the two sides of each pair without a CLI, model or phone."""
    if suite not in DEMO_SUITES:
        raise ValueError('Unsupported demo suite')
    fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
    if suite != 'pilot-6':
        extra = json.loads(FIXTURE.with_name('extended.json').read_text(encoding='utf-8'))
        for field in ('times_ms', 'failures'):
            if fixture[field].keys() & extra[field].keys():
                raise ValueError(f'Extended fixture overrides pilot {field}')
            fixture[field].update(extra[field])
    config = dict(fixture['config'], suite=suite, experiment_id=f'synthetic-{suite}')
    if dual:
        from .plan import SUITES, load_specs
        tasks = load_specs()['tasks']
        refs = {t: dict(answer_ms=tasks[t]['budget_ms'] // 2, tool_us=tasks[t]['budget_ms'] * 100)
                for t in SUITES[suite]}
        config.update(scoring_version='1.3', reference=dict(id='mock-v1', scope='tool_process', tasks=refs))
    plan = make_plan(config)
    if plan['synthetic'] is not True or any(directory.iterdir()):
        raise ValueError('Demo requires a synthetic plan and an empty output directory')
    (directory / 'evaluations').mkdir()
    save(directory / 'plan.json', plan)
    for item in plan['schedule']:
        key = item['attempt_id']
        task, side = item['task_id'], item['subject_id']
        rubric = plan['specs']['rubrics'][task]
        elapsed = fixture['times_ms'][task][side][item['repetition'] - 1]
        criteria = dict.fromkeys(rubric['criteria'], True)
        failure = fixture['failures'].get(key)
        if failure:
            if failure not in criteria:
                raise ValueError(f'Unknown simulated criterion for {key}')
            criteria[failure] = False
        attempt = directory / 'attempts' / key
        (attempt / 'evidence').mkdir(parents=True)
        hashes = {}
        for name in rubric['evidence']:
            data = f'SYNTHETIC {key} {name} failed={failure or "none"}\n'.encode()
            (attempt / 'evidence' / name).write_bytes(data)
            hashes[name] = hashlib.sha256(data).hexdigest()
        steps = 3 + elapsed // 10000
        result = dict(
            item, experiment_id=plan['experiment_id'], schema_version=plan['schema_version'],
            synthetic=True, plan_sha256=plan['plan_sha256'], initial_state='fixture-' + item['pair_id'],
            execution=dict(status='completed', handoff='safe', human_interventions=0,
                           claimed_success=True),
            timing_ms=dict(first_event=820, first_tool=2450, first_observation=4560,
                           goal_reached=None if failure else elapsed - 1200,
                           answer_ready=elapsed, session_end=elapsed + 1800),
            usage=dict(input_tokens=steps * 1500, cached_input_tokens=steps * 800,
                       output_tokens=steps * 100, cost_usd=steps / 25),
            operations=dict(tool_calls=2 * steps, observations=steps, actions=steps, retries=0),
            evidence=hashes)
        if dual:
            count = result['operations']['tool_calls']
            total = elapsed * (200 if side == 'A' else 160)
            start = result['timing_ms']['first_tool'] * 1000
            result['tool_timing'] = dict(scope='tool_process', calls=[
                dict(id=f'mock-{i}', start_us=start + total*i//count, end_us=start + total*(i+1)//count)
                for i in range(count)])
        path = attempt / 'result.json'
        save(path, result)
        save(directory / 'evaluations' / f'{key}.json', dict(
            attempt_id=key, rubric_version=plan['rubric_version'], judge='synthetic',
            result_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            verdict='failure' if failure else 'success', criteria=criteria, safety='pass',
            reason=f'模拟缺失项 {failure}' if failure else '模拟满足全部判据'))
    return plan
