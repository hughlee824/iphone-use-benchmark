#!/usr/bin/env python3
"""One fixed prompt, one fresh codex exec process, one set of session metrics."""
import argparse
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time

if __package__:
    from . import home_evidence, isolation, managed, plan, runtime_identity
    from .capture import capture, check_environment_handoff, is_collaboration
    from .runtime_identity import RuntimeIdentity
    from .evidence import archive, live_lock, save
else:
    import home_evidence, isolation, managed, plan, runtime_identity
    from capture import capture, check_environment_handoff, is_collaboration
    from runtime_identity import RuntimeIdentity
    from evidence import archive, live_lock, save

SINGLE_SESSION_OVERRIDES = ('agents.enabled=false', 'features.multi_agent=false', 'features.multi_agent_v2=false')
TOOL_TYPES = {'command_execution', 'mcp_tool_call', 'web_search', 'file_change', 'image_view'}
TASKS = {name[:3]: name for name in """
T01-notes-english T02-notes-chinese T03-notes-multilingual T04-notes-multiline T05-notes-rewrite
T06-wechat-append-draft T07-whatsapp-edit-draft T08-wechat-clear-draft T09-contacts-create
T10-wechat-search-history T11-whatsapp-search-history T12-notes-pin T13-notes-move
T14-instagram-carousel T15-rednote-read-image T16-safari-tabs T17-safari-find-section
T18-settings-search T19-contacts-draft T20-rednote-refine-search T21-rednote-interact
T22-instagram-interact T23-alibaba-compare T24-amazon-compare T25-wechat-send T26-whatsapp-send
""".split()}
EXTERNAL = set(plan.EXTERNAL)
CONTINUOUS = """从当前页面开始。前台可能是上一题的 App。若能保留旧草稿和其他数据且无未决操作，可直接切换到本题 App。
进入目标后再核对账号、对象和任务初态。若切换会影响旧数据或目标初态不符，保留现场并停止。"""
REPORT = """只操作本题授权的测试对象，已确认的事项无需重复询问。只有本轮明确授权且核实归属后，才可处理已有测试数据。
不要更改工具配置或读取其他测试会话。观察、操作和断开时原样使用本次连接回执的完整 session（如有）。
标识无效时核对本次连接回执，不猜测或借用其他连接。确认归属后用正确标识只读核实当前状态，不重放输入。
切换页面后，若首图未稳或目标不明确，先用新的只读观察核对页面标题、控件位置和遮挡，再决定是否操作。
证据仍不足或审批拒绝时停止相关操作并说明原因，不绕过审批。
保留任务结果，将可核对的截图和回执放在当前工作目录的 evidence/ 下。只释放本次拥有的连接。
若输入结果不确定，停止后核对，绝不重发。未登录、连接失败或内容未加载不能当作查无结果。
简述结果、阻塞原因和证据路径。只根据本次可用的工具和回执填写以下各行，未知写 unknown。
不要为补齐指标额外操作手机。CLI 摘要指实际调用的二进制文件。
实际控制模式：standard / runner
CLI 版本：版本号
CLI SHA256：摘要
插件版本：版本号
最后单独写一行交接状态。只有确认没有未决操作、会话归属和清理均明确时写「交接状态：safe」，
其他情况写「交接状态：uncertain」。交接状态与任务是否成功分开判断。"""


def digest(prompt):
    return hashlib.sha256(prompt.encode()).hexdigest()


def utc():
    return datetime.now(timezone.utc).isoformat()


def agent_report(final, *, environment=False):
    """Self-report only. Neither a saved preference nor a warmup proves the actual source."""
    try:
        text = final.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return {}
    prefix = (r'(?m)^[^\S\r\n]*(?:(?:[-*+]|\d+\.)[^\S\r\n])?' if environment
              else r'(?m)^[ \t]*(?:[-*+] |\d+\. )?')
    text = re.sub(prefix, '', text)
    text = text.replace('**', '').replace('`', '')
    fields = {'实际控制模式': 'mode', 'CLI 版本': 'cli_version', 'CLI SHA256': 'cli_sha256',
              '插件版本': 'plugin_version', '预热请求': 'prewarm', '实际取帧来源': 'frame_source', '环境状态': 'environment', '初态证据': 'setup_frames',
              '预览回退': 'preview_fallback', '交接状态': 'handoff'}
    if environment:
        fields.update({'setup_frames': 'setup_frames', '初態證據': 'setup_frames',
                       'environment': 'environment', '環境狀態': 'environment',
                       'handoff': 'handoff', '交接狀態': 'handoff'})
    report = {}
    previous = last = None
    for line in text.strip().splitlines():
        if not line.strip():
            continue
        label, _, value = line.replace('：', ':', 1).partition(':')
        key, value = fields.get(label.strip()), value.strip()
        # Use the same normalized fields for duplicates and final-line checks.
        previous, last = last, (key, value)
        if key and (value or key in ('handoff', 'environment', 'setup_frames')):
            report[key] = report.get(key, '') + (' | ' if key in report else '') + value
    if report.get('environment') == 'ready' and previous != ('environment', 'ready'):
        report['environment'] = 'invalid'
    safe = (last == ('handoff', 'safe') if environment else
            re.search(r'(?m)^交接状态[ \t]*[:：][ \t]*safe\Z', text.strip()))
    if not safe:
        report['handoff'] = 'uncertain'
    return report


def phone_configuration():
    """Read only the preference file; never run config/setup or infer the active mode."""
    path = Path(os.environ.get('IPHONE_USE_CONFIG_DIR', str(Path.home() / '.iphone-use'))) / 'config.json'
    result = dict(path=str(path), state='unreadable', sha256=None, saved_mode=None)
    if not path.is_absolute():
        return result
    try:
        data = path.read_bytes()
        result.update(state='present', sha256=hashlib.sha256(data).hexdigest())
        value = json.loads(data)
        if isinstance(value, dict):
            result['saved_mode'] = value.get('mode')
    except FileNotFoundError:
        result['state'] = 'absent'
    except (OSError, ValueError, UnicodeError):
        pass
    return result


def configuration_changed(before, after):
    if before['state'] == 'unreadable' or after['state'] == 'unreadable':
        return None
    return (before['state'], before['sha256']) != (after['state'], after['sha256'])


class Metrics:
    def __init__(self):
        self.thread_id = None
        self.items = {}
        self.turns_completed = 0
        self.turns_started = 0
        self.turns_failed = 0
        self.usage = Counter()
        self.usage_reported = False
        self.usage_turns_reported = 0
        self.errors = []
        self.first_event_s = None
        self.first_tool_s = None
        self.invalid_lines = 0
        self.tool_started = {}
        self.tool_elapsed = {}
        self.completed_items = set()
        self.collaboration = False

    def add(self, event, elapsed):
        if self.first_event_s is None:
            self.first_event_s = elapsed
        kind = event.get('type')
        if kind == 'thread.started':
            self.thread_id = event.get('thread_id')
        if kind == 'turn.started':
            self.turns_started += 1
        if kind in ('item.started', 'item.updated', 'item.completed'):
            item = event.get('item', {})
            if not isinstance(item, dict):
                raise ValueError('Invalid event item')
            if not isinstance(item.get('id'), str) or not item['id']:
                raise ValueError('Missing event item ID')
            # A later update can replace the type stored under the same ID.
            self.collaboration |= is_collaboration(event)
            # Raw output (including images) is already in the private event log.
            item = {k: v for k, v in item.items() if k in ('id', 'type', 'status', 'exit_code', 'error')}
            item = {**self.items.get(item['id'], {}), **item}
            self.items[item['id']] = item
            if kind == 'item.completed':
                self.completed_items.add(item['id'])
            if item.get('type') in TOOL_TYPES and self.first_tool_s is None:
                self.first_tool_s = elapsed
            if item.get('type') in TOOL_TYPES:
                if kind == 'item.started':
                    self.tool_started.setdefault(item['id'], elapsed)
                if kind == 'item.completed' and item['id'] in self.tool_started:
                    self.tool_elapsed[item['id']] = elapsed - self.tool_started[item['id']]
        if kind == 'turn.completed':
            self.turns_completed += 1
            usage = event.get('usage')
            if isinstance(usage, dict):
                self.usage_reported = True
                self.usage_turns_reported += 1
                for key, value in usage.items():
                    if isinstance(value, int) and not isinstance(value, bool):
                        self.usage[key] += value
        if kind in ('turn.failed', 'error'):
            self.errors.append(event)
            self.turns_failed += int(kind == 'turn.failed')

    def result(self):
        counts = Counter(i.get('type', 'unknown') for i in self.items.values())
        failures = [i['id'] for i in self.items.values()
                    if i.get('type') in TOOL_TYPES and
                    (i.get('status') in ('failed', 'cancelled') or i.get('error') or
                     (i.get('type') == 'command_execution' and i.get('exit_code') not in (None, 0)))]
        unfinished = [i['id'] for i in self.items.values()
                      if i.get('type') in TOOL_TYPES and i['id'] not in self.completed_items]
        return dict(session_id=self.thread_id, turns_started=self.turns_started,
                    turns_completed=self.turns_completed,
                    turns_failed=self.turns_failed, usage=dict(self.usage) if self.usage_reported else None,
                    usage_turns_reported=self.usage_turns_reported,
                    items_by_type=dict(counts), tool_items=sum(counts[k] for k in TOOL_TYPES),
                    failed_tool_items=len(failures), failed_tool_item_ids=failures,
                    unfinished_tool_item_ids=unfinished,
                    tool_elapsed_s=self.tool_elapsed,
                    first_event_s=self.first_event_s, first_tool_s=self.first_tool_s,
                    errors=self.errors, invalid_event_lines=self.invalid_lines)


def command(args, workspace, final):
    # Only the parent stream is timed. Keep overrides local to this invocation;
    # Model metadata can enable delegation despite the feature flags. Disable
    # agents explicitly as well as the v2 override and legacy feature.
    argv = [args.codex, 'exec', '--json', '--skip-git-repo-check', '-C', str(workspace),
            '-m', args.model, '-c', f'model_reasoning_effort={json.dumps(args.effort)}',
            *(arg for option in SINGLE_SESSION_OVERRIDES for arg in ('-c', option)),
            '--output-last-message', str(final)]
    if args.profile:
        argv += ['--profile', args.profile]
    if args.approve_for_me:
        argv += ['--approve-for-me']
    return argv + ['-']


def discover(expected=None, *, wired=False):
    # Run before starting an isolated agent, outside the measured task.
    cli = os.environ.get('IPHONE_USE_CLI') or shutil.which('iphone-use') or str(Path.home()/'.local/bin/iphone-use')
    response = subprocess.run([cli, 'devices'], capture_output=True, check=True, timeout=45)
    discovery = json.loads(response.stdout)
    if discovery.get('ok') is not True:
        raise ValueError('device_discovery_failed')
    return managed.select_device(discovery, expected, wired=wired)


def run_case(args, directory, prompt, lock_fd, *, boundary=None, manager=None, target=None, initial=None,
             environment=False):
    workspace = Path(tempfile.mkdtemp(prefix='iphone-task-')).resolve()
    if target:
        save(workspace / 'target.json', dict(device=target))
    if initial:
        baseline = workspace / 'initial_state'
        baseline.mkdir(mode=0o700)
        for n, (nodes, png) in enumerate(initial, 1):
            save(baseline / f'{n:02d}.json', dict(nodes=nodes))
            (baseline / f'{n:02d}.png').write_bytes(png)
    argv = command(args, workspace, directory / 'final.txt')
    record = dict(started_at=utc(), command=argv, workspace=str(workspace),
                  prompt_sha256=digest(prompt),
                  model_requested=args.model, effort_requested=args.effort,
                  iphone_use_config_before=phone_configuration(),
                  model_observed=None, task_verdict=None, agent_report={}, status='running')
    if boundary is not None:
        record['isolation'] = boundary
    save(directory / 'session.json', record)
    metrics = Metrics()
    identity = RuntimeIdentity()
    messages = queue.Queue()
    stopped = False

    def stop_after_case(_signum, _frame):
        nonlocal stopped
        stopped = True
        print('\nStop requested: waiting for this CLI session; no next task will start.', flush=True)

    previous = signal.signal(signal.SIGINT, stop_after_case)
    started = time.monotonic()
    try:
        if manager:
            manager.begin(workspace, record, stopping=lambda: stopped)
            manager.trace['setup_s'] = time.monotonic() - started
            identity.versions.add((manager.trace['cli_version'], str(manager.cli)))
            save(directory / 'session.json', record)
            if stopped:
                raise ValueError('interrupted_setup')
        with (directory / 'stderr.log').open('w') as stderr, (directory / 'events.jsonl').open('wb') as raw, \
                (directory / 'event-times.jsonl').open('w') as timestamps:
            # A separate process group keeps Ctrl-C from blindly interrupting phone input.
            # No rewritten CODEX_HOME, authentication, skill or iPhone-use configuration.
            with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=stderr, start_new_session=True, pass_fds=(lock_fd,)) as child:
                record['pid'] = child.pid
                save(directory / 'session.json', record)

                def read_events():
                    try:
                        for line in child.stdout:
                            messages.put((time.monotonic(), line))
                    except OSError as error:
                        messages.put((time.monotonic(), error))
                    finally:
                        messages.put(None)

                reader = threading.Thread(target=read_events, daemon=True)
                reader.start()
                child.stdin.write(prompt.encode('utf-8'))
                child.stdin.close()
                heartbeat = started
                number = 0
                while True:
                    try:
                        message = messages.get(timeout=1)
                    except queue.Empty:
                        message = False
                    if message is None:
                        break
                    if message:
                        observed, line = message
                        if isinstance(line, Exception):
                            record['event_reader_error'] = str(line)
                            metrics.invalid_lines += 1
                            continue
                        number += 1
                        raw.write(line)
                        raw.flush()
                        timestamps.write(json.dumps({'line': number, 'elapsed_s': observed - started}) + '\n')
                        timestamps.flush()
                        try:
                            event = json.loads(line.decode('utf-8'))
                            if not isinstance(event, dict):
                                raise ValueError('Not a JSON object')
                            metrics.add(event, observed - started)
                            identity.observe(event, child.pid)
                        except (ValueError, TypeError):
                            metrics.invalid_lines += 1
                    if time.monotonic() - heartbeat >= 30:
                        print(f'{directory.name}: session active ({time.monotonic() - started:.0f}s)', flush=True)
                        heartbeat = time.monotonic()
                code = child.wait()
                reader.join()
        stats = metrics.result()
        # Some clients report only a wait for a child. Its phone calls are not
        # attributable to this session, even if the parent reports a safe handoff.
        if metrics.collaboration:
            record['transport_error'] = 'Agent collaboration outside the measured session'
        clean = (code == 0 and metrics.turns_completed > 0 and metrics.turns_failed == 0
                 and metrics.turns_started in (0, metrics.turns_completed) and not metrics.errors
                 and not stats['unfinished_tool_item_ids'] and 'transport_error' not in record
                 and bool(metrics.thread_id) and metrics.invalid_lines == 0)
        report = agent_report(directory / 'final.txt', environment=environment)
        record.update(stats, exit_code=code, agent_report=report, tool_mode_reported=report.get('mode'),
                      status='session_completed' if clean else 'session_error')
        if manager:
            manager.trace['agent_s'] = time.monotonic() - started - manager.trace['setup_s']
        if (environment and clean and not stopped and report.get('environment') == 'ready'
                and report.get('handoff') == 'safe'):
            check_environment_handoff(directory, metrics.thread_id, single_session=True)
            if manager:
                if configuration_changed(record['iphone_use_config_before'], phone_configuration()) is not False:
                    raise ValueError('configuration_changed')
                manager.finish(directory, record, stopping=lambda: stopped)
    except Exception as error:
        record.update(metrics.result(), status='session_error', recorder_error=str(error))
    finally:
        if manager:
            try:
                manager.release()
            except Exception as error:
                record.update(status='session_error', release_error=str(error))
        record.update(ended_at=utc(), elapsed_s=time.monotonic() - started)
        if manager and 'agent_s' in manager.trace:
            manager.trace['finish_s'] = record['elapsed_s'] - manager.trace['agent_s'] - manager.trace['setup_s']
        # Persist release even if an interrupt arrives during the bounded archive copy.
        # Never advertise a usable handoff until all checks have finished.
        try:
            record.update(continue_batch=False, stop_requested=stopped)
            save(directory / 'session.json', record)
        finally:
            signal.signal(signal.SIGINT, previous)
        try:
            record['evidence'] = archive(workspace, directory)
            if record['status'] == 'session_completed' and record['agent_report'].get('handoff') == 'safe':
                shutil.rmtree(workspace)
        except Exception as error:
            record.update(status='session_error', recorder_error=str(error))
        record['stop_requested'] = stopped
        record['runtime_identity'] = identity.result()
        record['workspace_retained'] = workspace.exists()
        record['iphone_use_config_after'] = phone_configuration()
        record['iphone_use_config_changed'] = configuration_changed(
            record['iphone_use_config_before'], record['iphone_use_config_after'])
        record['continue_batch'] = (record['status'] == 'session_completed' and not stopped
                                    and record['iphone_use_config_changed'] is not True
                                    and record['agent_report'].get('handoff') == 'safe'
                                    and (not environment or record['agent_report'].get('environment') == 'ready'))
        if boundary is not None and record['status'] == 'session_completed':
            try:
                home_evidence.check_scored_transport(directory, record)
            except ValueError as error:
                record.update(continue_batch=False, transport_error=str(error))
        if record['status'] == 'session_completed' and 'transport_error' not in record:
            try:
                sample = capture(directory, record['session_id'])
                save(directory / 'telemetry.json', dict(sample, session_id=record['session_id']))
                record['mcp_breakdown'] = sample['mcp_breakdown']
            except Exception as error:
                # A local measurement failure must not change the phone handoff.
                record['telemetry_error'] = type(error).__name__
        save(directory / 'session.json', record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--cases', nargs='+', help='Task IDs in order, e.g. T01 T18. all is dry-run only')
    selection.add_argument('--suite', choices=[k for k, ids in plan.SUITES.items() if EXTERNAL.isdisjoint(ids)],
                           help='Run the selected suite in catalog order')
    parser.add_argument('--allow-external', action='store_true', help='Allow explicitly selected comments/messages')
    parser.add_argument('--tool-prompt', type=Path,
                        default=Path(__file__).with_name('simple-tool.txt'))
    parser.add_argument('--isolation-prompt', type=Path, metavar='FILE',
                        help='Use unscored iphone-use setup and reset sessions under this private scope')
    parser.add_argument('--environment-device', metavar='UDID',
                        help='Let the executor own unscored wired Standard sessions using IPHONE_USE_CLI')
    parser.add_argument('--output', type=Path, required=True, help='New output directory; never resumes')
    parser.add_argument('--codex', default='codex')
    parser.add_argument('--model', default='gpt-6.1-sol')
    parser.add_argument('--effort', default='medium')
    parser.add_argument('--profile')
    parser.add_argument('--approve-for-me', action='store_true')
    parser.add_argument('--dry-run', action='store_true', help='Freeze prompts and commands without starting Codex')
    args = parser.parse_args()
    cases = args.cases or plan.SUITES[args.suite or 'real-world-22']
    if cases == ['all'] and args.dry_run:
        cases = list(TASKS)
    if len(set(cases)) != len(cases) or not set(cases) <= TASKS.keys():
        parser.error('Select distinct T01–T26 IDs. --cases all requires --dry-run')
    if EXTERNAL.intersection(cases) and not (args.dry_run or args.allow_external):
        parser.error('Public interactions and messages require explicit --cases and --allow-external')
    if args.isolation_prompt and EXTERNAL.intersection(cases):
        parser.error('Isolated batches exclude external actions')
    if args.environment_device is not None and (not args.isolation_prompt or not re.fullmatch(
            r'[A-Za-z0-9-]+', args.environment_device) or args.environment_device.startswith('-')):
        parser.error('--environment-device requires a device ID and --isolation-prompt')
    try:
        with nullcontext() if args.dry_run else live_lock() as lock_fd:
            return batch(args, cases, lock_fd)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Batch stopped: {error}\n')


def batch(args, cases, lock_fd):
    tool = args.tool_prompt.read_text(encoding='utf-8').strip()
    if not tool:
        raise ValueError('Empty tool instructions')
    policy = args.isolation_prompt.read_text(encoding='utf-8').rstrip() if args.isolation_prompt else None
    specs = isolation.load_specs()['tasks'] if policy is not None else {}
    if policy and isolation.task_scope(policy):
        tool += '\n' + isolation.task_scope(policy)
    device_id = args.environment_device
    prepared_drafts = isolation.WECHAT_DRAFTS.intersection(cases) if device_id else set()
    prompts, tasks = {}, {}
    for case in cases:
        key = TASKS[case]
        task = (Path(__file__).with_name('simple-prompts') / (key + '.md')).read_text(encoding='utf-8').strip()
        if not task.startswith('# ' + case + ' ') or '## 成功条件' not in task:
            raise ValueError(f'Invalid task: {key}')
        tasks[key] = task
        start = (isolation.start(specs[case], prepared_wechat_account=case in prepared_drafts)
                 if specs else CONTINUOUS)
        prompts[key] = f'{tool}\n\n{start}\n{REPORT}\n\n{task}\n'
    args.codex = shutil.which(args.codex) or args.codex
    args.output = args.output.resolve()
    protocol = managed.PROTOCOL if device_id else isolation.PROTOCOL
    operator = managed.INTRO if device_id else isolation.OPERATOR
    phases = isolation.prepare(policy, tasks, args.output, specs, operator=operator) if policy is not None else {}
    options = {}
    if phases:
        policy_sha = isolation.policy_hash(policy, specs, protocol, operator,
                                           prepared_wechat_account=bool(prepared_drafts))
        options['isolation'] = dict(protocol=protocol, policy_sha256=policy_sha,
                                    prompt_sha256={k: digest(v) for k, v in phases.items()})
    if device_id and not args.dry_run:
        cli = Path(os.environ.get('IPHONE_USE_CLI', ''))
        if not cli.is_absolute() or not cli.is_file() or not os.access(cli, os.X_OK):
            raise ValueError('Set IPHONE_USE_CLI to an absolute executable for the environment')
        cli = cli.resolve()
        cli_sha = runtime_identity._sha(cli)
        options['isolation'].update(device=device_id, cli_sha256=cli_sha)
    device = device_id
    if phases and not args.dry_run and not device_id:
        device = discover()
        options['isolation']['device'] = device
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    # Freeze the complete batch before dispatch. Send these same in-memory strings even
    # if another checkout or a later session changes the files on disk.
    for key, prompt in {**prompts, **phases}.items():
        directory = args.output / key
        directory.mkdir(mode=0o700, parents=True)
        (directory / 'prompt.txt').write_text(prompt, encoding='utf-8')
        if args.dry_run:
            save(directory / 'command.example.json', command(args, Path('/NEW/WORKSPACE'), directory / 'final.txt'))
    version = None
    if not args.dry_run:
        version = subprocess.run([args.codex, '--version'], capture_output=True, text=True, check=True).stdout.strip()
    save(args.output / 'batch.json', dict(suite='real-app-tasks-v1', created_at=utc(), codex_version=version,
         model_requested=args.model, effort_requested=args.effort, profile=args.profile,
         approve_for_me=args.approve_for_me, allow_external=args.allow_external, tasks=list(prompts),
         iphone_use_config=None if args.dry_run else phone_configuration(), iphone_use_mode_override=None,
         prompt_sha256={k: digest(v) for k, v in prompts.items()}, dry_run=args.dry_run, **options))
    if args.dry_run:
        print(f'Prompts prepared: {args.output}')
        return 0
    results, environment = [], []
    used = set()
    initial = None
    last_app = None
    app_cache = {}

    def summary():
        extra = {'environment': environment} if phases else {}
        save(args.output / 'summary.json', dict(planned=len(prompts), sessions_recorded=len(results),
             sessions_completed=sum(r['status'] == 'session_completed' for r in results),
             task_verdicts='not graded', results=results, **extra))

    def validate(directory, result, *, first):
        nonlocal device, last_app
        try:
            device, last_app = isolation.ready(directory, result, first=first, device=device,
                                               used=used, previous_app=last_app)
        except (ValueError, OSError) as error:
            print(f'Isolation stopped at {directory.name}: {error}', flush=True)
            return False
        return True

    def prepare(index):
        nonlocal initial
        path = f'environment/{index:02d}'
        print(f'{path}: checking environment (unscored)', flush=True)
        folder = args.output / path
        extra = dict(initial=initial, environment=True)
        if device_id:
            names = [specs[case]['app'] for case in cases[max(0, index-1):index+1]]
            prior = (args.output / results[-1]['case'], results[-1]) if results else None
            extra['manager'] = managed.Environment(device_id, cli, cli_sha, names, last_app, app_cache, prior=prior)
        else:
            extra['target'] = discover(device) if index else device
        record = run_case(args, folder, phases[path], lock_fd, **extra)
        if record.get('transport_error'):
            print(f'{path}: {record["transport_error"]}', flush=True)
        if record.get('recorder_error') or record.get('release_error'):
            print(f'{path}: check session.json for setup, verification or release error', flush=True)
        if device_id and 'executor' not in record:
            record['continue_batch'] = False
        ok = validate(folder, record, first=False)
        initial = None
        if ok and index < len(cases):
            case = cases[index]
            try:
                initial = isolation.setup_evidence(folder, record, case, specs[case]['app'])
            except (ValueError, KeyError, OSError, TypeError, AttributeError) as error:
                ok = False
                record.update(continue_batch=False, setup_error=str(error))
                save(folder / 'session.json', record)
                print(f'{path}: invalid initial evidence, stopping before {case}', flush=True)
        environment.append(dict(path=path, session_id=record['session_id'], ready=ok,
                                reported=record['agent_report'].get('environment'),
                                elapsed_s=record.get('elapsed_s')))
        summary()
        return ok

    if phases and not prepare(0):
        return 1
    for i, (key, prompt) in enumerate(prompts.items()):
        print(f'{key}: starting a fresh Codex CLI session', flush=True)
        directory = args.output / key
        boundary = None
        if phases:
            discover(device, wired=bool(device_id))
            boundary = dict(protocol=protocol, device=device, policy_sha256=options['isolation']['policy_sha256'],
                            before=environment[-1]['session_id'], after=None, status='pending')
        result = run_case(args, directory, prompt, lock_fd, boundary=boundary, target=device)
        if result.get('transport_error'):
            print(f'{key}: {result["transport_error"]}. No tool score.', flush=True)
        result['case'] = key
        runtime = result['runtime_identity']
        plugin = runtime['plugin'] or {}
        print(f"CLI {runtime['cli_version'] or 'unknown'} {runtime['cli_sha256'] or 'unknown'} "
              f"plugin {plugin.get('version', 'unknown')} {plugin.get('sha256', 'unknown')}", flush=True)
        if result.get('mcp_breakdown'):
            print('MCP (µs)', json.dumps(result['mcp_breakdown']), flush=True)
        results.append(result)
        print(f"{key}: {result['status']}; {result['elapsed_s']:.1f}s; session={result['session_id']}", flush=True)
        if phases:
            valid = validate(directory, result, first=True)
            result['continue_batch'] = False
            save(directory / 'session.json', result)
            summary()
            if not valid:
                boundary['status'] = 'task_blocked'
            else:
                restored = prepare(i+1)
                boundary.update(after=environment[-1]['session_id'],
                                status='complete' if restored else 'environment_blocked')
                result['continue_batch'] = restored
            save(directory / 'session.json', result)
        summary()
        if not result['continue_batch']:
            print('Stopped. Check the session and phone before another run. No automatic replay.')
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
