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
    from .capture import capture
    from .runtime_identity import RuntimeIdentity
    from .evidence import archive, live_lock, save
else:
    from capture import capture
    from runtime_identity import RuntimeIdentity
    from evidence import archive, live_lock, save

TOOL_TYPES = {'command_execution', 'mcp_tool_call', 'web_search', 'file_change', 'image_view'}
TASKS = {name[:3]: name for name in """
T01-notes-english T02-notes-chinese T03-notes-multilingual T04-notes-multiline T05-notes-rewrite
T06-wechat-append-draft T07-whatsapp-edit-draft T08-wechat-clear-draft T09-contacts-create
T10-wechat-search-history T11-whatsapp-search-history T12-notes-pin T13-notes-move
T14-instagram-carousel T15-rednote-read-image T16-safari-tabs T17-safari-find-section
T18-settings-search T19-contacts-draft T20-rednote-refine-search T21-rednote-interact
T22-instagram-interact T23-alibaba-compare T24-amazon-compare T25-wechat-send T26-whatsapp-send
""".split()}
EXTERNAL = {'T21', 'T22', 'T25', 'T26'}
REPORT = """从当前页面开始，只操作任务指定的测试对象。不要更改工具配置或读取其他测试会话。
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


def agent_report(final):
    """Self-report only. Neither a saved preference nor a warmup proves the actual source."""
    try:
        text = final.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return {}
    text = re.sub(r'(?m)^[ \t]*(?:[-*+] |\d+\. )?', '', text)
    text = text.replace('**', '').replace('`', '')
    fields = {'实际控制模式': 'mode', 'CLI 版本': 'cli_version', 'CLI SHA256': 'cli_sha256',
              '插件版本': 'plugin_version', '预热请求': 'prewarm', '实际取帧来源': 'frame_source',
              '预览回退': 'preview_fallback', '交接状态': 'handoff'}
    report = {}
    for line in text.strip().splitlines():
        label, _, value = line.replace('：', ':', 1).partition(':')
        key = fields.get(label.strip())
        if key and (value.strip() or key == 'handoff'):
            report[key] = report.get(key, '') + (' | ' if key in report else '') + value.strip()
    if not re.search(r'(?m)^交接状态[ \t]*[:：][ \t]*safe\Z', text.strip()):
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
    argv = [args.codex, 'exec', '--json', '--skip-git-repo-check', '-C', str(workspace),
            '-m', args.model, '-c', f'model_reasoning_effort={json.dumps(args.effort)}',
            '--output-last-message', str(final)]
    if args.profile:
        argv += ['--profile', args.profile]
    if args.approve_for_me:
        argv += ['--approve-for-me']
    return argv + ['-']


def run_case(args, directory, prompt, lock_fd):
    workspace = Path(tempfile.mkdtemp(prefix='iphone-task-'))
    argv = command(args, workspace, directory / 'final.txt')
    record = dict(started_at=utc(), command=argv, workspace=str(workspace),
                  prompt_sha256=digest(prompt),
                  model_requested=args.model, effort_requested=args.effort,
                  iphone_use_config_before=phone_configuration(),
                  model_observed=None, task_verdict=None, status='running')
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
        clean = (code == 0 and metrics.turns_completed > 0 and metrics.turns_failed == 0
                 and metrics.turns_started in (0, metrics.turns_completed) and not metrics.errors
                 and not metrics.result()['unfinished_tool_item_ids']
                 and bool(metrics.thread_id) and metrics.invalid_lines == 0)
        report = agent_report(directory / 'final.txt')
        record.update(metrics.result(), ended_at=utc(), elapsed_s=time.monotonic() - started,
                      exit_code=code, stop_requested=stopped,
                      agent_report=report, tool_mode_reported=report.get('mode'),
                      status='session_completed' if clean else 'session_error')
        record['evidence'] = archive(workspace, directory)
        if clean and report.get('handoff') == 'safe':
            shutil.rmtree(workspace)
    except Exception as error:
        record.update(metrics.result(), ended_at=utc(), elapsed_s=time.monotonic() - started,
                      status='session_error', recorder_error=str(error), stop_requested=stopped)
    finally:
        # From here Ctrl-C exits normally, including during fsync or between cases.
        signal.signal(signal.SIGINT, previous)
        record['stop_requested'] = stopped
        record['runtime_identity'] = identity.result()
        record['workspace_retained'] = workspace.exists()
        record['iphone_use_config_after'] = phone_configuration()
        record['iphone_use_config_changed'] = configuration_changed(
            record['iphone_use_config_before'], record['iphone_use_config_after'])
        record['continue_batch'] = (record['status'] == 'session_completed' and not stopped
                                    and record['iphone_use_config_changed'] is not True
                                    and record['agent_report'].get('handoff') == 'safe')
        if record['status'] == 'session_completed':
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
    parser.add_argument('--cases', nargs='+', help='Task IDs in order, e.g. T01 T18. all is dry-run only')
    parser.add_argument('--allow-external', action='store_true', help='Allow explicitly selected comments/messages')
    parser.add_argument('--tool-prompt', type=Path,
                        default=Path(__file__).with_name('simple-tool.txt'))
    parser.add_argument('--output', type=Path, required=True, help='New output directory; never resumes')
    parser.add_argument('--codex', default='codex')
    parser.add_argument('--model', default='gpt-6.1-sol')
    parser.add_argument('--effort', default='medium')
    parser.add_argument('--profile')
    parser.add_argument('--approve-for-me', action='store_true')
    parser.add_argument('--dry-run', action='store_true', help='Freeze prompts and commands without starting Codex')
    args = parser.parse_args()
    cases = args.cases or [key for key in TASKS if key not in EXTERNAL]
    if cases == ['all'] and args.dry_run:
        cases = list(TASKS)
    if len(set(cases)) != len(cases) or not set(cases) <= TASKS.keys():
        parser.error('Select distinct T01–T26 IDs. --cases all requires --dry-run')
    if EXTERNAL.intersection(cases) and not (args.dry_run or args.allow_external):
        parser.error('Public interactions and messages require explicit --cases and --allow-external')
    try:
        with nullcontext() if args.dry_run else live_lock() as lock_fd:
            return batch(args, cases, lock_fd)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'Batch stopped: {error}\n')


def batch(args, cases, lock_fd):
    tool = args.tool_prompt.read_text(encoding='utf-8').strip()
    if not tool:
        raise ValueError('Empty tool instructions')
    prompts = {}
    for case in cases:
        key = TASKS[case]
        task = (Path(__file__).with_name('simple-prompts') / (key + '.md')).read_text(encoding='utf-8').strip()
        if not task.startswith('# ' + case + ' ') or '## 成功条件' not in task:
            raise ValueError(f'Invalid task: {key}')
        prompts[key] = f'{tool}\n\n{REPORT}\n\n{task}\n'
    args.codex = shutil.which(args.codex) or args.codex
    args.output = args.output.resolve()
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    # Freeze the complete batch before dispatch. Send these same in-memory strings even
    # if another checkout or a later session changes the files on disk.
    for key, prompt in prompts.items():
        directory = args.output / key
        directory.mkdir(mode=0o700)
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
         prompt_sha256={k: digest(v) for k, v in prompts.items()}, dry_run=args.dry_run))
    if args.dry_run:
        print(f'Prompts prepared: {args.output}')
        return 0
    results = []
    for key, prompt in prompts.items():
        print(f'{key}: starting a fresh Codex CLI session', flush=True)
        result = run_case(args, args.output / key, prompt, lock_fd)
        result['case'] = key
        runtime = result['runtime_identity']
        plugin = runtime['plugin'] or {}
        print(f"CLI {runtime['cli_version'] or 'unknown'} {runtime['cli_sha256'] or 'unknown'} "
              f"plugin {plugin.get('version', 'unknown')} {plugin.get('sha256', 'unknown')}", flush=True)
        if result.get('mcp_breakdown'):
            print('MCP (µs)', json.dumps(result['mcp_breakdown']), flush=True)
        results.append(result)
        save(args.output / 'summary.json', dict(planned=len(prompts), sessions_recorded=len(results),
             sessions_completed=sum(r['status'] == 'session_completed' for r in results),
             task_verdicts='not graded', results=results))
        print(f"{key}: {result['status']}; {result['elapsed_s']:.1f}s; session={result['session_id']}", flush=True)
        if not result['continue_batch']:
            print('Stopped. Check the session and phone before another run. No automatic replay.')
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
